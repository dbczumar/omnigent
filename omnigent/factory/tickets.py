"""Factory's ticket rules over the ticket store: who may do what, and what it records.

Routes and tools both call these functions with a :class:`FactoryCaller` and get
plain data back. Reading needs Viewer; filing a ticket, commenting, editing, moving,
labeling, linking sessions and posting a final update need Editor. Levels compare as
ints: READ, EDIT and MANAGE, which the owner holds. Access is
checked before anything else, so a call that would change nothing still answers
only those allowed to make it.

A write that sets a stage, or posts a final update, locks the project row before
the ticket, the order a stage edit locks in, and checks the stage against the
project's stages under that lock, so a ticket never lands in a stage the edit
removes.

Text an agent's session writes on a ticket (its title, description, label values
and comments) is stored with any secret redacted. The activity entry that records
the write lists each field and rule that matched under ``redacted``, never the
secret. People's own writes are stored as written.
"""

from __future__ import annotations

import base64
import functools
import hashlib
import json
import logging
import re
import unicodedata
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from typing import Any, Literal, TypeVar
from urllib.parse import unquote

from sqlalchemy.orm import Session

from omnigent.db.db_models import SqlProjectIdentity, current_workspace_id
from omnigent.db.envelope import (
    FACTORY_ENVELOPE_DOMAIN,
    EnvelopeDecodeError,
    get_envelope_cipher,
)
from omnigent.db.envelope_rows import record_unreadable_row
from omnigent.entities import Project
from omnigent.errors import ErrorCode, OmnigentError
from omnigent.factory import redaction
from omnigent.factory.access import (
    LEVEL_NAMES,
    FactoryCaller,
    agent_caller,
    gated_project,
    project_access,
)
from omnigent.factory.asks import (
    ASK_EVENT,
    ASK_MEMBERS_MAX,
    ASK_OPTION_MAX_CHARS,
    ASK_OPTIONS_MAX,
    QUESTION,
    Ask,
    answers,
    needs_human,
    normalize_question,
    open_ask,
    raises_ask,
    route_ask,
    without_needs_human,
)
from omnigent.factory.assignees import (
    ASSIGNEE_LABEL,
    Roles,
    names_a_role,
    project_roles,
    shown_labels,
    stored_assignee,
)
from omnigent.factory.board_scan import SYSTEM_ACTOR
from omnigent.factory.decisions import (
    DECISIONS_CHECKED_LABEL,
    RULE_CONFLICT_LABEL,
    is_open_rule_conflict,
    is_standing_answer,
    open_rule_conflicts,
    project_decisions,
    record_rule_conflict_decision,
    repeat_conflict_refusal,
    settled_question_refusal,
)
from omnigent.factory.identity_store import (
    IDENTITY_PAGE_MAX,
    effective_router,
    retired_identities,
    reviewer_identities,
)
from omnigent.factory.mentions import (
    outside_markdown_code,
    person_mention_resolver,
    resolved_person_mentions,
)
from omnigent.factory.priority import (
    PRIORITY_URGENT,
    priority_level,
    priority_name,
    priority_title,
)
from omnigent.factory.project_settings import factory_enabled, factory_settings
from omnigent.factory.runtime import FactoryRuntime
from omnigent.factory.signoffs import (
    APPROVED_LABEL,
    GATE_LABELS,
    KIND_LABEL,
    NEEDS_HUMAN_LABEL,
    RISK_LABEL,
    SIGN_OFFS,
    given_sign_offs,
    label_values,
    pending_sign_offs,
)
from omnigent.factory.stages import (
    CANCELLED,
    DONE,
    Stage,
    Stages,
    project_stages,
    stage_settings_fingerprint,
)
from omnigent.factory.stall import (
    WAITING_LABEL,
    check_wait_value,
    closing_labels,
    wait_ticket_number,
)
from omnigent.factory.system_actors import SYSTEM_WRITER_AGENT_IDS
from omnigent.factory.ticket_outputs import (
    OUTPUT_EVENT,
    OUTPUT_URL_MAX_CHARS,
    PULL_REQUEST_OUTPUT,
    linked_pull_requests,
    output_events,
    pull_request_url,
)
from omnigent.factory.ticket_store import (
    EVENT_PAGE_MAX,
    FILTER_COUNT_LANES_MAX,
    FILTER_FIELDS,
    FILTER_NULL,
    RELATED_IDS_MAX,
    TICKET_EVENT_CAP,
    TICKET_PAGE_MAX,
    OwnerSelection,
    Ticket,
    TicketChange,
    TicketEvent,
    TicketEventCapError,
    TicketFamily,
    TicketFilter,
    TicketNumberConflictError,
    TicketNumberCorruptionError,
    TicketNumberExhaustedError,
    TicketParentNotFoundError,
    TicketProjectNotFoundError,
    TicketRef,
    TicketSession,
    TicketStoreError,
    parse_id,
    public_event_payload,
    ticket_cursor,
    ticket_filter,
)
from omnigent.factory.waits import release_waits_on_ticket
from omnigent.factory.work_rules import InvalidWorkRules, WorkRules, project_work_rules
from omnigent.omni_agents import escalation, is_agent_config
from omnigent.omni_agents.task_source import task_source
from omnigent.server.auth import LEVEL_EDIT, LEVEL_MANAGE, LEVEL_READ

logger = logging.getLogger(__name__)

TITLE_MAX_CHARS = 160
DESCRIPTION_MAX_CHARS = 3_000
COMMENT_MAX_CHARS = 2_000
#: Maximum activity entries inspected for a pinned result, plus one truncation sentinel.
FINAL_RESULT_EVENT_LIMIT = 100
LABELS_MAX = 20
LABEL_KEY_MAX_CHARS = 64
LABEL_VALUE_MAX_CHARS = 256
INVOLVEMENT_MAX_CHARS = 500
#: Longest ticket summary a comment for the human leaves on the card.
LATEST_UPDATE_MAX_CHARS = 300
AUDIENCES = ("human", "agents")
#: A final update must read as plain sentences for a person.
FINAL_UPDATE_MIN_CHARS = 160
FINAL_UPDATE_MIN_PROSE_WORDS = 25
#: Most tickets the board summary counts in one stage; it says "more" past that.
SUMMARY_STAGE_COUNT_MAX = 500
#: Most tickets one filtered board cell counts; it says "more" past that ("100+").
FILTER_COUNT_MAX = 100
#: Marks a cursor bound to one filter; the store's own cursor follows its fingerprint.
_FILTER_CURSOR_PREFIX = "f1."
#: Marks a lanes cursor; its group and the page's last value, encoded, follow.
_LANE_CURSOR_PREFIX = "l1."
#: Most tickets one search or ``completed_since`` call reads, newest first; its cursor
#: resumes the scan.
SCAN_MAX = 500
SEARCH_PAGE_DEFAULT = 20
SEARCH_TERMS_MAX = 8
SEARCH_SNIPPET_CHARS = 160
#: Stage moves a completion-date read takes at a time, newest first: a few, then pages.
COMPLETION_FIRST_PAGE = 10
COMPLETION_PAGE = EVENT_PAGE_MAX
#: Activity reads one ``completed_since`` listing makes before it stops at a ticket:
#: each history read counts one, plus one per entry it returns.
COMPLETED_SINCE_EVENT_BUDGET = 1_000
#: Most of a ticket's latest pull requests its listing returns, from one bounded read.
PULL_REQUESTS_MAX = 20

_Hit = TypeVar("_Hit")

_CODE_OR_LINK = re.compile(r"`[^`]*`|https?://\S+|\S*/\S+")
_IDENTIFIER = re.compile(r"\b(?=[0-9a-f]*\d)[0-9a-f]{7,}\b", re.IGNORECASE)
_PROSE_WORD = re.compile(r"[A-Za-z][A-Za-z'’-]+")
#: A session named by its id, which a person can neither open nor act on. Hex ids hold a
#: letter and numeric ones are long, so a count in prose isn't taken for one.
_SESSION_ID_REFERENCE = re.compile(
    r"\b(?:session|chat|conversation|thread)s?(?:\s+id)?\s*[:=#]?\s*[`'\"(]?"
    r"(?:(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{6,}|\d{10,})\b",
    re.IGNORECASE,
)
_MENTION_AT = re.compile(r"(?<![\w@])@(?=[^\s@])")
#: What an agent's text becomes when the secret scan fails, and the rule its audit names.
_REDACTED_ALL = redaction.REDACTED_TEXT
SCAN_FAILED_RULE = redaction.SCAN_FAILED_RULE


def _invalid(message: str) -> OmnigentError:
    return OmnigentError(message, code=ErrorCode.INVALID_INPUT)


def _ticket_not_found() -> OmnigentError:
    return OmnigentError("Ticket not found", code=ErrorCode.NOT_FOUND)


def require_level(caller: FactoryCaller, min_level: int) -> None:
    """Refuse *caller* unless they hold *min_level*; nobody is anonymous but a
    single-user server's owner.

    :raises OmnigentError: ``FORBIDDEN``.
    """
    if caller.principal_id is None and caller.project.user_id is not None:
        raise OmnigentError("Sign in to work on this board", code=ErrorCode.FORBIDDEN)
    if caller.level < min_level:
        raise OmnigentError(
            f"This needs {LEVEL_NAMES[min_level]} access to the project",
            code=ErrorCode.FORBIDDEN,
        )


@contextmanager
def _store_errors(cap_hint: str = "") -> Iterator[None]:
    try:
        yield
    except TicketEventCapError as exc:
        raise OmnigentError(f"{exc}{cap_hint}", code=ErrorCode.CONFLICT) from exc
    except (TicketNumberConflictError, TicketNumberExhaustedError) as exc:
        raise OmnigentError(str(exc), code=ErrorCode.CONFLICT) from exc
    except TicketNumberCorruptionError as exc:
        raise OmnigentError(
            "Ticket numbering is unavailable", code=ErrorCode.INTERNAL_ERROR
        ) from exc
    except TicketProjectNotFoundError as exc:
        raise OmnigentError("Project not found", code=ErrorCode.NOT_FOUND) from exc
    except TicketParentNotFoundError as exc:
        raise _ticket_not_found() from exc
    except TicketStoreError as exc:
        raise _invalid(str(exc)) from exc


# ── Checks ──────────────────────────────────────────────────────────────────


def _text(value: str, name: str, max_chars: int) -> str:
    trimmed = value.strip()
    if not trimmed:
        raise _invalid(f"The {name} must not be empty")
    if len(trimmed) > max_chars:
        raise _invalid(f"The {name} can be at most {max_chars} characters")
    return trimmed


def _priority(value: object) -> int:
    try:
        return priority_level(value)
    except ValueError as exc:
        raise _invalid(str(exc)) from exc


def _require_priority_change(caller: FactoryCaller, level: int) -> None:
    """Changing a ticket's priority is a Manager's call; anyone who edits may raise it to
    Urgent."""
    if level != PRIORITY_URGENT:
        require_level(caller, LEVEL_MANAGE)


def _description(value: str) -> str:
    if len(value) > DESCRIPTION_MAX_CHARS:
        raise _invalid(f"The description can be at most {DESCRIPTION_MAX_CHARS} characters")
    return value


def _label(label: Mapping[str, Any]) -> dict[str, str]:
    key, value = label.get("key"), label.get("value") or ""
    if not isinstance(key, str) or not key.strip() or len(key.strip()) > LABEL_KEY_MAX_CHARS:
        raise _invalid(f"A label key must be 1-{LABEL_KEY_MAX_CHARS} characters")
    if not isinstance(value, str) or len(value) > LABEL_VALUE_MAX_CHARS:
        raise _invalid(f"A label value must be text of at most {LABEL_VALUE_MAX_CHARS} characters")
    return {"key": key.strip(), "value": value}


def _wait_value(factory: FactoryRuntime, project: Project, value: str, own_id: str | None) -> str:
    """A ``waiting`` value in its stored form, refused unless it names a wait a watch can end."""
    try:
        stored = check_wait_value(value)
    except ValueError as exc:
        raise _invalid(str(exc)) from exc
    number = wait_ticket_number(stored)
    if number is None:
        return stored
    if not factory.tickets.ticket_numbers_ready():
        raise _invalid(
            f"T-{number} can't be looked up yet, while ticket numbers are being set up. "
            "Try again shortly."
        )
    found = factory.tickets.get_ticket_by_number(project.id, number)
    if found is None:
        raise _invalid(
            f"T-{number} isn't a ticket in this project, so there is nothing to wait on"
        )
    if own_id is not None and found.id == own_id:
        raise _invalid("A ticket can't wait on itself")
    stage = _stages(project).get(found.stage_id)
    if stage is not None and stage.is_complete:
        outcome = "was cancelled" if stage.outcome == CANCELLED else "is already done"
        raise _invalid(f"T-{number} {outcome}, so there is nothing to wait on")
    return stored


def _labels(
    factory: FactoryRuntime,
    project: Project,
    labels: Sequence[Mapping[str, Any]],
    *,
    ticket_id: str | None = None,
) -> list[dict[str, str]]:
    """*labels* checked, with an assignee in its stored form."""
    checked = [_label(label) for label in labels]
    if len({label["key"] for label in checked}) != len(checked):
        raise _invalid("Label keys must be unique")
    if len(checked) > LABELS_MAX:
        raise _invalid(f"A ticket can have at most {LABELS_MAX} labels")
    for label in checked:
        if label["key"] == WAITING_LABEL:
            label["value"] = _wait_value(factory, project, label["value"], ticket_id)
    factory.validate_ticket_labels(project, checked)
    if any(label["key"] == ASSIGNEE_LABEL for label in checked):
        roles = project_roles(factory.identities, project)
        checked = [
            {**label, "value": stored_assignee(label["value"], roles)}
            if label["key"] == ASSIGNEE_LABEL
            else label
            for label in checked
        ]
    if escalation.applies(project):
        checked = escalation.check_stored_labels(factory, project, checked)
    return checked


def labels_after(
    current: Sequence[Mapping[str, str]],
    add: Sequence[Mapping[str, str]],
    remove: Sequence[str],
) -> list[dict[str, str]]:
    """The labels left after adding *add* (replacing same-key labels in place) and
    removing the keys *remove* from *current*."""
    added = {label["key"]: dict(label) for label in add}
    result = [
        added.pop(label["key"], dict(label)) for label in current if label["key"] not in remove
    ]
    result += added.values()
    if len(result) > LABELS_MAX:
        raise _invalid(f"A ticket can have at most {LABELS_MAX} labels")
    return result


def _related(ticket_id: str | None, related_ids: Sequence[str]) -> list[str]:
    if len(related_ids) > RELATED_IDS_MAX:
        raise _invalid(f"A ticket can list at most {RELATED_IDS_MAX} related tickets")
    parsed = [parse_id(value) for value in related_ids]
    if any(value is None for value in parsed):
        raise _invalid("A related ticket must be a ticket id")
    if ticket_id is not None and ticket_id in parsed:
        raise _invalid("A ticket can't be related to itself")
    return list(dict.fromkeys(value for value in parsed if value is not None))


def _scanned(
    caller: FactoryCaller,
    field: str,
    text: str,
    max_chars: int | None,
    found: list[dict[str, Any]],
) -> str:
    """Leave human text unchanged; fail closed for agents and bound the redacted text."""
    session_id = caller.actor.session_id
    if session_id is None or not text:
        return text
    count = len(found)
    stored = redaction.scan_text(text, field, found)
    if len(found) == count:
        return text
    rules = found[-1]["rules"]
    logger.info(
        "Secret scan matched the %s field for a ticket write in project %s, session %s: %s",
        field,
        caller.project.id,
        session_id,
        ", ".join(rules),
    )
    return stored[:max_chars]


# Control, format (bidi, zero-width), surrogate, private-use, unassigned and line or
# paragraph separator characters.
_HIDDEN_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"})


def _ask_options(options: Sequence[str] | None) -> tuple[str, ...]:
    """Validate choices before and after scanning, counting Unicode code points."""
    if options is None or options == [] or options == ():
        return ()
    if isinstance(options, str) or not 2 <= len(options) <= ASK_OPTIONS_MAX:
        raise _invalid("ask_options needs 2–6 unique choices")
    if any(not isinstance(option, str) for option in options):
        raise _invalid("Each ask_options choice must be text")
    trimmed = tuple(option.strip() for option in options)
    if any(not 1 <= len(option) <= ASK_OPTION_MAX_CHARS for option in trimmed):
        raise _invalid("Each ask_options choice needs 1–120 Unicode code points after trimming")
    # A click posts the choice as the person's own comment, so it must read exactly as shown.
    if any(
        unicodedata.category(char) in _HIDDEN_CATEGORIES for option in trimmed for char in option
    ):
        raise _invalid(
            "ask_options choices must be one line with no control or invisible characters"
        )
    # A mention hidden in a link would route the posted answer to someone it doesn't show.
    if any("@" in option for option in trimmed):
        raise _invalid("ask_options choices can't contain @")
    if len({unicodedata.normalize("NFKC", option).casefold() for option in trimmed}) != len(
        trimmed
    ):
        raise _invalid("ask_options choices must be unique after trimming and secret scanning")
    return trimmed


def _outputs(
    caller: FactoryCaller, outputs: Sequence[Mapping[str, Any]]
) -> list[tuple[str, dict[str, Any]]]:
    """The output events for *outputs*. An agent's link must pass the secret scan whole,
    since a redacted link wouldn't open."""
    events = output_events(outputs)
    # Canonical links may lower-case the path, which hides a mixed-case secret: scan both.
    written = [str(output.get("url", "")) for output in outputs]
    stored = [payload["url"] for _, payload in events]
    for index, url in [*enumerate(written), *enumerate(stored)]:
        if _scanned(caller, f"output:{index}", url, OUTPUT_URL_MAX_CHARS, []) != url:
            raise _invalid(
                "A pull request link cannot be stored because it matched the secret scan"
            )
    return events


def _scanned_labels(
    caller: FactoryCaller, labels: list[dict[str, str]], found: list[dict[str, Any]]
) -> list[dict[str, str]]:
    stored = []
    for index, label in enumerate(labels):
        value = _scanned(caller, f"label:{index}", label["value"], LABEL_VALUE_MAX_CHARS, found)
        if label["key"] == ASSIGNEE_LABEL and value != label["value"]:
            raise _invalid("The assignee cannot be stored because it matched the secret scan")
        stored.append({**label, "value": value})
    return stored


def _redacted_writes(
    found: list[dict[str, Any]], changes: Mapping[str, Any]
) -> list[dict[str, Any]]:
    """The hits in *found* on fields that *changes* writes."""
    return [
        entry
        for entry in found
        if ("labels" if entry["field"].startswith("label:") else entry["field"]) in changes
    ]


def _audience(caller: FactoryCaller, requested: str | None, *, final: bool) -> str:
    """People write for the human by default and agent sessions for agents; a final
    update is always for the human."""
    if requested is not None and requested not in AUDIENCES:
        raise _invalid(f"audience must be one of {', '.join(AUDIENCES)}")
    if final:
        if requested == "agents":
            raise _invalid("A final update is for the human; omit audience or set it to human")
        return "human"
    if requested is not None:
        return requested
    return "agents" if caller.source_session_id is not None else "human"


def names_a_session(text: str) -> bool:
    """Whether *text* names a session by its id."""
    return _SESSION_ID_REFERENCE.search(text) is not None


def final_update_problem(text: str) -> str | None:
    """Why *text* doesn't read as a final update written for a person, or ``None``."""
    if names_a_session(text):
        return "naming a session by its id, which they can't open or act on"
    if len(text.strip()) < FINAL_UPDATE_MIN_CHARS:
        return "too short to cover what was delivered, what it means, caveats and evidence"
    prose = _IDENTIFIER.sub(" ", _CODE_OR_LINK.sub(" ", text))
    if len(_PROSE_WORD.findall(prose)) < FINAL_UPDATE_MIN_PROSE_WORDS:
        return "mostly ids, hashes, paths or code rather than plain-language sentences"
    return None


def _require_final_prose(text: str) -> None:
    problem = final_update_problem(text)
    if problem is not None:
        raise _invalid(
            f"A final update is for the human, so it wasn't posted: it reads as {problem}. "
            "Say in a few plain sentences what was delivered or decided, what it means "
            "for them, any caveats or follow-ups, and where the evidence is. Put a delivery "
            "problem only engineers can fix in a comment for agents instead."
        )


def _stages(project: Project | None) -> Stages:
    """The stages of *project*, as locked by the write; it's gone when ``None``."""
    if project is None:
        raise OmnigentError("Project not found", code=ErrorCode.NOT_FOUND)
    return project_stages(factory_settings(project.config))


def _stage(stages: Stages, stage_id: str) -> Stage:
    stage = stages.get(stage_id)
    if stage is None:
        raise _invalid(f"{stage_id!r} isn't one of this project's stages")
    return stage


def _require_complete(stage: Stage | None) -> None:
    if stage is None or not stage.is_complete:
        raise _invalid(
            "A final update is only for a ticket in an end stage; "
            "move it to one in the same edit, or post an ordinary comment"
        )


def _answers_person(factory: FactoryRuntime, caller: FactoryCaller, ticket_id: str) -> bool:
    """Whether an agent's comment answers a person's comment handed to a worker."""
    return caller.source_session_id is not None and factory.tickets.awaiting_worker(
        caller.project.id, ticket_id, session_id=caller.source_session_id
    )


def _agent_default(
    factory: FactoryRuntime,
    caller: FactoryCaller,
    requested: str | None,
    *,
    final: bool,
    answering: bool,
) -> str | None:
    """``human`` for an agent's comment that names no audience, when it answers a
    person's comment or comes from the project's router session; else ``None``."""
    if requested is not None or final or caller.source_session_id is None:
        return None
    if answering:
        return "human"
    identity = factory.session_identity(caller.source_session_id, caller.project.id)
    if identity is None:
        return None
    page = factory.identities.list_identities(caller.project.id, limit=IDENTITY_PAGE_MAX)
    router = effective_router(
        factory_settings(caller.project.config), [item.id for item in page.items]
    )
    return "human" if identity == router else None


def _comment(
    caller: FactoryCaller, text: str, audience: str | None, final: bool
) -> dict[str, Any]:
    shown_to = _audience(caller, audience, final=final)
    found: list[dict[str, Any]] = []
    field = "final_update" if final else "comment"
    stored = _scanned(caller, field, text, COMMENT_MAX_CHARS, found)
    payload: dict[str, Any] = {"text": stored, "audience": shown_to}
    if final:
        _require_final_prose(stored)
        payload["final"] = True
    if found:
        payload["redacted"] = found
    return payload


def _only_the_wait(
    after: Sequence[Mapping[str, Any]] | None, before: Sequence[Mapping[str, Any]]
) -> bool:
    """Whether *after* differs from *before* only in the ``waiting`` label.

    A wait shows on its own line, so setting or ending one leaves the summary as it was;
    a task held off Done would otherwise lose where it stands to "Updated the ticket".
    """
    if after is None:
        return False

    def others(labels: Sequence[Mapping[str, Any]]) -> list[tuple[Any, Any]]:
        return [
            (label.get("key"), label.get("value"))
            for label in labels
            if label.get("key") != WAITING_LABEL
        ]

    return others(after) == others(before)


def _summary(comment: dict[str, Any] | None, original: str | None) -> str | None:
    if comment is None or comment["audience"] != "human":
        return None
    summary = comment["text"][:LATEST_UPDATE_MAX_CHARS]
    found = comment.get("redacted", [])
    if found and original is not None and summary != original[:LATEST_UPDATE_MAX_CHARS]:
        if SCAN_FAILED_RULE in found[0]["rules"]:
            rules = (SCAN_FAILED_RULE,)
        else:
            try:
                _, rules = redaction.redact_log_text_with_hits(
                    original, hit_prefix_chars=LATEST_UPDATE_MAX_CHARS
                )
            except Exception:  # noqa: BLE001 — the stored comment is already sanitized
                rules = (SCAN_FAILED_RULE,)
        comment["redacted"] = [entry for entry in found if entry["field"] != "latest_update"] + [
            {"field": "latest_update", "rules": list(rules)}
        ]
    return summary


#: The lines an edit with no comment and no move writes, in :func:`update_ticket` or a sign-off.
_GENERIC_EDIT_SUMMARY = re.compile(
    r"^(Updated the ticket|Priority: \S+|Linked (a pull request|pull requests)"
    r"|(Gave|Withdrew) \S+ sign-off)$"
)


def _is_real_update(latest_update: str) -> bool:
    """Whether *latest_update* says something about the work, so a generic edit keeps it.

    A label or field edit says nothing about the work, so the update people read stays the
    newest meaningful one, such as a task's sub-task progress.
    """
    text = latest_update.strip()
    return (
        bool(text) and not _GENERIC_EDIT_SUMMARY.match(text) and not text.startswith("Moved to ")
    )


# ── Views ───────────────────────────────────────────────────────────────────


def _roles_for(
    factory: FactoryRuntime, project: Project, label_lists: Sequence[Sequence[Mapping[str, Any]]]
) -> Roles:
    """The project's roles, read only when some label assigns one."""
    if any(names_a_role(labels) for labels in label_lists):
        return project_roles(factory.identities, project)
    return Roles()


def ticket_view(ticket: Ticket, roles: Roles) -> dict[str, Any]:
    """A ticket as plain data, its assignee shown by the role's current name."""
    return {
        "id": ticket.id,
        "project_id": ticket.project_id,
        "number": ticket.number,
        "title": ticket.title,
        "description": ticket.description,
        "stage_id": ticket.stage_id,
        "priority": ticket.priority,
        "labels": shown_labels(ticket.labels, roles),
        "source": task_source(ticket.labels),
        "related_ids": list(ticket.related_ids),
        "latest_update": ticket.latest_update,
        "requested_by": ticket.requested_by,
        "owner_id": ticket.owner_id,
        "comment_count": ticket.comment_count,
        "last_position": ticket.next_event_position - 1,
        "created_at": ticket.created_at,
        "updated_at": ticket.updated_at,
    }


def _event_labels(event: TicketEvent) -> list[Mapping[str, Any]]:
    changes = event.payload.get("changes")
    labels = changes.get("labels") if isinstance(changes, dict) else event.payload.get("labels")
    return labels if isinstance(labels, list) else []


def _event_body(event: TicketEvent) -> str | None:
    """The text the activity feed presents for an event."""
    field = "question" if event.kind == ASK_EVENT else "text"
    body = event.payload.get(field)
    return (
        body
        if event.kind in ("comment", "execution", ASK_EVENT) and isinstance(body, str)
        else None
    )


def event_view(
    event: TicketEvent,
    roles: Roles,
    *,
    people: Iterable[str] = (),
    mention_roles: Iterable[str] = (),
    visible_people: Iterable[str] | None = None,
    resolve_person_mentions: Callable[[str], list[dict[str, str]]] | None = None,
) -> dict[str, Any]:
    """An activity entry as plain data; labels it records show roles by current name."""
    payload = public_event_payload(event)
    payload.pop("person_mentions", None)
    changes = payload.get("changes")
    if isinstance(changes, dict) and isinstance(changes.get("labels"), list):
        payload["changes"] = {**changes, "labels": shown_labels(changes["labels"], roles)}
    elif isinstance(payload.get("labels"), list):
        payload["labels"] = shown_labels(payload["labels"], roles)
    body = _event_body(event)
    if body is not None:
        person_mentions = (
            resolve_person_mentions(body)
            if resolve_person_mentions is not None
            else resolved_person_mentions(
                body, people, roles=mention_roles, visible=visible_people
            )
        )
        if person_mentions:
            payload["person_mentions"] = person_mentions
    view = {
        "id": event.id,
        "ticket_id": event.ticket_id,
        "position": event.position,
        "kind": event.kind,
        "user_id": event.actor.user_id,
        "session_id": event.actor.session_id,
        "payload": payload,
        "created_at": event.created_at,
    }
    # The reserved system writers' user id is the owner's; only the display uses this.
    if event.actor.agent_id == SYSTEM_ACTOR or event.actor.agent_id in SYSTEM_WRITER_AGENT_IDS:
        view["system"] = True
    return view


def _event_views(
    factory: FactoryRuntime,
    caller: FactoryCaller,
    ticket: Ticket,
    events: Sequence[TicketEvent],
) -> list[dict[str, Any]]:
    """Public event views, naming each child they change when the caller can read it."""
    views = _event_views_unnamed(factory, caller, ticket, events)
    _name_children(factory, caller, views)
    return views


def _child_change(view: dict[str, Any]) -> dict[str, Any] | None:
    changes = view["payload"].get("changes")
    child = changes.get("children") if isinstance(changes, dict) else None
    if (
        isinstance(child, dict)
        and isinstance(child.get("project_id"), str)
        and isinstance(child.get("ticket_id"), str)
    ):
        return child
    return None


def _name_children(
    factory: FactoryRuntime, caller: FactoryCaller, views: list[dict[str, Any]]
) -> None:
    """Add each child change's ticket number and title, as the family view shows them.

    The event records only the child's reference. A child the caller can't read stays
    unnamed, and an agent reading another project's child gets its number alone.
    """
    changed = [(view, child) for view in views if (child := _child_change(view)) is not None]
    if not changed:
        return
    refs = list({TicketRef(child["project_id"], child["ticket_id"]) for _, child in changed})
    found = _resolve_links(factory, caller, refs)
    for view, child in changed:
        linked = found.get(TicketRef(child["project_id"], child["ticket_id"]))
        if linked is None:
            continue
        named = {key: linked[key] for key in ("number", "title") if key in linked}
        view["payload"] = {
            **view["payload"],
            "changes": {**view["payload"]["changes"], "children": {**child, "ticket": named}},
        }


def _event_views_unnamed(
    factory: FactoryRuntime,
    caller: FactoryCaller,
    ticket: Ticket,
    events: Sequence[TicketEvent],
) -> list[dict[str, Any]]:
    """Public event views, enriching only pages that contain a possible person mention."""
    bodies = [_event_body(event) for event in events]
    roles = _roles_for(factory, caller.project, [_event_labels(event) for event in events])
    resolve_people = any(
        body is not None and _MENTION_AT.search(outside_markdown_code(body)) for body in bodies
    )
    if not resolve_people:
        return [event_view(event, roles) for event in events]
    try:
        mention_roles = roles if roles.names else project_roles(factory.identities, caller.project)
        people, complete = factory.project_members_with_completeness(
            caller.project, limit=ASK_MEMBERS_MAX
        )
    except Exception:
        logger.warning("Could not resolve ticket person mentions", exc_info=True)
        return [event_view(event, roles) for event in events]
    if not complete:
        return [event_view(event, roles) for event in events]
    visible_people = None
    if caller.level < LEVEL_MANAGE:
        visible_people = {
            person
            for person in (
                caller.user_id,
                ticket.owner_id,
                ticket.requested_by,
                *(event.actor.user_id for event in events),
            )
            if person is not None
        }
    resolve_person_mentions = person_mention_resolver(
        people,
        roles=mention_roles.names.values(),
        visible=visible_people,
    )
    return [
        event_view(
            event,
            roles,
            people=people,
            mention_roles=mention_roles.names.values(),
            visible_people=visible_people,
            resolve_person_mentions=resolve_person_mentions,
        )
        for event in events
    ]


def _session_view(link: TicketSession) -> dict[str, Any]:
    return {
        "ticket_id": link.ticket_id,
        "session_id": link.session_id,
        "involvement": link.involvement,
        "created_at": link.created_at,
    }


def _escalated(
    factory: FactoryRuntime, project: Project, views: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """*views* with who each escalates to, on an agent's board."""
    escalation.with_escalations(factory, project, views)
    return views


def _shown(factory: FactoryRuntime, project: Project, ticket: Ticket) -> dict[str, Any]:
    return ticket_view(ticket, _roles_for(factory, project, [ticket.labels]))


def _with_ask(
    factory: FactoryRuntime,
    caller: FactoryCaller,
    ticket: Ticket,
    raised: TicketEvent | None = None,
    *,
    previous_stage_id: str | None = None,
    receiving: bool = False,
) -> dict[str, Any]:
    """*ticket* with its open ask, why, who it's routed to and its question, when it
    finished (see :func:`completed_at`), and its parent and ordered children.

    Reads the latest ``ask`` event, by index, only while ``needs-human`` is set, and its
    stage moves only while it's in an end stage. *receiving* also reads the receiving ticket
    of a hand-off, which only a read of the ticket needs.
    """
    ask = None
    if needs_human(ticket.labels) is not None:
        latest = raised or factory.tickets.latest_event(ticket.project_id, ticket.id, ASK_EVENT)
        ask = open_ask(
            ticket.labels,
            latest,
            requested_by=ticket.requested_by,
            stage_id=ticket.stage_id,
            previous_stage_id=previous_stage_id,
            owner=caller.project.user_id,
            settings=factory_settings(caller.project.config),
        )
    view = {
        **_shown(factory, caller.project, ticket),
        "ask": ask.view(owner=caller.project.user_id) if ask is not None else None,
        "completed_at": completed_at(factory, ticket, _stages(caller.project)),
    }
    escalation.with_escalations(factory, caller.project, [view])
    return _with_family(factory, caller, view, ticket, receiving=receiving)


# ── Sign-offs and asks ──────────────────────────────────────────────────────


@dataclass(frozen=True)
class _Reads:
    """What a write reads before its transaction: who an ask it raises can be routed
    to, and whether the caller's session is one of the project's reviewers or its router."""

    members: Mapping[str, int] = field(default_factory=dict)
    role_names: tuple[str, ...] = ()
    from_reviewer: bool = False
    from_router: bool = False


def _reads(
    factory: FactoryRuntime,
    caller: FactoryCaller,
    labels: Sequence[Mapping[str, Any]],
    removed: Collection[str] = (),
    *,
    session: Session | None = None,
    ticket_id: str | None = None,
) -> _Reads:
    keys = {label["key"] for label in labels} | set(removed)
    members: Mapping[str, int] = {}
    role_names: tuple[str, ...] = ()
    if NEEDS_HUMAN_LABEL in keys:
        members = factory.project_members(caller.project, limit=ASK_MEMBERS_MAX)
        role_names = tuple(project_roles(factory.identities, caller.project).names.values())
    acting_as = None
    if keys & {APPROVED_LABEL, RISK_LABEL, KIND_LABEL} and caller.source_session_id is not None:
        acting_as = factory.session_identity(
            caller.source_session_id,
            caller.project.id,
            session=session,
            lock=session is not None and APPROVED_LABEL in keys,
        )
    if acting_as is None and ticket_id is not None and caller.source_session_id is not None:
        from omnigent.factory.ticket_workers import ticket_reviewer_role

        # On an agent's board a reviewer reviews from the ticket's own review session,
        # which acts as its role on that ticket only.
        acting_as = ticket_reviewer_role(
            factory, caller.project, ticket_id, caller.source_session_id
        )
    if acting_as is None:
        return _Reads(members, role_names)
    settings = factory_settings(caller.project.config)
    from_router = False
    if KIND_LABEL in keys:
        identities = factory.identities.list_identities(caller.project.id, limit=IDENTITY_PAGE_MAX)
        from_router = acting_as == effective_router(
            settings, [item.id for item in identities.items]
        )
    return _Reads(
        members,
        role_names,
        from_reviewer=acting_as in reviewer_identities(settings),
        from_router=from_router,
    )


def _approval_context(
    factory: FactoryRuntime,
    caller: FactoryCaller,
    project: Project,
    session: Session,
    labels: Sequence[Mapping[str, Any]],
    removed: Collection[str] = (),
    *,
    ticket_id: str | None = None,
) -> tuple[FactoryCaller, _Reads]:
    """Recheck approval authority under the project's lock, retaining the turn cap."""
    if not factory.project_active(project):
        raise _ticket_not_found()
    if caller.source_session_id is not None:
        from omnigent.factory.access import agent_caller

        current = agent_caller(
            factory,
            project,
            caller.source_session_id,
            caller.user_id,
            caller.level_cap,
            session=session,
        )
    else:
        level = factory.project_level(project, caller.user_id, session=session) or 0
        if caller.level_cap is not None:
            level = min(level, caller.level_cap)
        current = replace(caller, project=project, level=level)
    require_level(current, LEVEL_EDIT)
    return current, _reads(factory, current, labels, removed, session=session, ticket_id=ticket_id)


@dataclass(frozen=True)
class _Settled:
    """The labels a write leaves, the ask it raises, and what answered an open ask.

    :param previous: The ask that was open before the write.
    :param acted: Someone who may answer *previous* made this write.
    """

    labels: list[dict[str, str]]
    raised: Ask | None = None
    cleared_by: str | None = None
    previous: Ask | None = None
    acted: bool = False
    #: The question a person settled with a comment, to keep as a decision: a rule-conflict
    #: one, or any one answered with a standing "don't ask again".
    decided: Ask | None = None


def _settle(
    caller: FactoryCaller,
    reads: _Reads,
    *,
    before: Sequence[Mapping[str, Any]],
    after: list[dict[str, str]],
    requested_by: str | None,
    stage_id: str,
    previous_stage_id: str | None = None,
    latest_ask: TicketEvent | None,
    comment: str | None,
    explicit: bool,
    choice_question: bool = False,
    original_comment: str | None = None,
    original_labels: Sequence[Mapping[str, Any]] | None = None,
    filing: bool = False,
) -> _Settled:
    """Check the sign-offs a write gives, and raise or answer an ask, from locked labels.

    :param explicit: The write itself adds or removes ``needs-human``, so it never
        answers an ask on its own.
    """
    owner = caller.project.user_id
    given = given_sign_offs(
        caller,
        before,
        after,
        from_reviewer=reads.from_reviewer,
        from_router=reads.from_router,
        filing=filing,
    )
    settings = factory_settings(caller.project.config)
    current = open_ask(
        before,
        latest_ask,
        requested_by=requested_by,
        owner=owner,
        stage_id=stage_id,
        previous_stage_id=previous_stage_id,
        settings=settings,
    )
    routing_labels = original_labels if original_labels is not None else after
    # Raw secret equality is not stored, so resubmitting a redacted question refreshes routing.
    if raises_ask(before, routing_labels):
        routing_question = original_comment if original_comment is not None else comment
        ask = route_ask(
            routing_labels,
            requested_by=requested_by,
            owner=owner,
            members=reads.members,
            asker=caller.user_id if caller.source_session_id is None else None,
            question=routing_question
            if routing_question is not None
            else needs_human(routing_labels),
            choice_question=choice_question,
            roles=reads.role_names,
            stage_id=stage_id,
            previous_stage_id=previous_stage_id,
            settings=settings,
        )
        stored_question = comment if comment is not None else needs_human(after)
        ask = replace(
            ask,
            question=normalize_question(stored_question),
            rule_conflict=RULE_CONFLICT_LABEL in label_values(routing_labels),
        )
        if (
            caller.source_session_id is not None
            and ask.reason == QUESTION
            and ask.question is None
        ):
            raise _invalid(
                "A needs-human ask needs the exact question: "
                "put it in the `needs-human` label value, "
                "or create the ticket first and ask with ticket_update and `comment`."
                if filing
                else "A needs-human ask needs the exact question: put it in `comment`, "
                "with an @mention of the person who decides."
            )
        return _Settled(after, raised=ask, previous=current)
    acted = current is not None and answers(caller, current)
    if explicit or not acted:
        return _Settled(after, previous=current, acted=acted)
    signed = [
        key
        for key in given
        if key in GATE_LABELS or (key == APPROVED_LABEL and current.reason == APPROVED_LABEL)
    ]
    if comment is not None:
        cleared_by = "comment"
    elif signed:
        owed = set(
            pending_sign_offs(
                after,
                requested_by=requested_by,
                owner=owner,
                stage_id=stage_id,
                previous_stage_id=previous_stage_id,
                agent_ask=current.asker is None,
                settings=settings,
            )
        )
        if current.reason != APPROVED_LABEL:
            owed.discard(APPROVED_LABEL)
        if current.reason in SIGN_OFFS and current.reason not in label_values(after):
            owed.add(current.reason)
        if owed:
            return _Settled(after, previous=current, acted=True)
        cleared_by = signed[-1]
    else:
        return _Settled(after, previous=current, acted=True)
    decided = (
        current
        if cleared_by == "comment"
        and (current.rule_conflict or is_standing_answer(comment))
        and current.reason == QUESTION
        and caller.source_session_id is None
        and caller.user_id is not None
        and caller.level >= LEVEL_MANAGE
        else None
    )
    return _Settled(
        without_needs_human(after),
        cleared_by=cleared_by,
        previous=current,
        acted=True,
        decided=decided,
    )


def _marked(
    comment: dict[str, Any] | None,
    settled: _Settled,
    audience: str | None,
    caller: FactoryCaller,
) -> Any:
    """*comment* as an ask or an answer records it. An agent writing on the ask it
    raised, which is still open, writes for the human unless it says otherwise."""
    if comment is None:
        return None
    if settled.raised is not None:
        return {**comment, "audience": audience or "human", "ask": True}
    if settled.cleared_by == "comment":
        return {**comment, "cleared_needs_human": True}
    asked = settled.previous
    own_ask = asked is not None and asked.raised_by_session_id == caller.source_session_id
    if audience is None and caller.source_session_id is not None and own_ask:
        return {**comment, "audience": "human"}
    return comment


def _keep_decision(
    factory: FactoryRuntime,
    caller: FactoryCaller,
    ticket: Ticket,
    ask: Ask,
    events: Sequence[TicketEvent],
) -> None:
    """Keep the stored answer that settled a rule-conflict ask as a project decision."""
    answer = next((event for event in events if event.kind == "comment"), None)
    text = answer.payload.get("text") if answer is not None else None
    if answer is None or not isinstance(text, str) or caller.user_id is None:
        return
    record_rule_conflict_decision(
        factory.beta,
        caller.project,
        ticket.id,
        ask,
        answer=text,
        answered_by=caller.user_id,
        answered_at=answer.created_at,
        rule_conflict=ask.rule_conflict,
    )


def _refuse_settled_question(
    factory: FactoryRuntime,
    caller: FactoryCaller,
    raised: Ask | None,
    added: Sequence[Mapping[str, Any]],
) -> None:
    """Refuse an agent's new question while the project holds answers a person settled.

    A session that started before an answer doesn't have it in its startup text, so the
    refusal shows the answers; the agent decides whether one covers its question.
    """
    if (
        raised is None
        or raised.reason != QUESTION
        or caller.source_session_id is None
        or DECISIONS_CHECKED_LABEL in label_values(added)
    ):
        return
    try:
        decisions = project_decisions(factory.beta, caller.project)
    except Exception:
        logger.warning("Couldn't read the decisions of %s", caller.project.id, exc_info=True)
        return
    if decisions:
        raise _invalid(settled_question_refusal(decisions))


def _without_decisions_checked(labels: list[dict[str, str]]) -> list[dict[str, str]]:
    """*labels* without the one-write `decisions-checked` flag, which is never stored."""
    return [label for label in labels if label.get("key") != DECISIONS_CHECKED_LABEL]


def _refuse_wait_on_no_question(
    caller: FactoryCaller,
    added: Sequence[Mapping[str, Any]],
    after: Sequence[Mapping[str, Any]],
) -> None:
    """Refuse an agent's ``waiting: question`` on a ticket with no open question of its own.

    Nothing can end that wait, so a worker that means another ticket's question is told to
    name it.
    """
    if caller.source_session_id is None or NEEDS_HUMAN_LABEL in label_values(after):
        return
    if any(
        label.get("key") == WAITING_LABEL and str(label.get("value", "")).strip() == "question"
        for label in added
    ):
        raise _invalid(
            "`waiting: question` waits on this ticket's own open question, and it has none. "
            "To wait on another ticket's question, set `waiting` to `on T-<number>` for that "
            "ticket; its answer releases you."
        )


def _end_conflict_waits(
    factory: FactoryRuntime,
    caller: FactoryCaller,
    ticket: Ticket,
    *,
    answered: bool,
    conflict: bool = True,
) -> None:
    """Release the workers waiting on a settled question that just closed: a rule-conflict
    one, or one a person answered for good.

    The write that closed it is already committed, so a failure here is logged, not raised.
    """
    outcome = "answered" if answered else "closed"
    if ticket.number is None:
        return
    try:
        release_waits_on_ticket(
            factory,
            caller.project,
            _stages(caller.project),
            ticket.number,
            f"the {'rule-conflict ' if conflict else ''}question on T-{ticket.number} "
            f"was {outcome}",
        )
    except Exception:
        logger.warning("Couldn't end the waits on T-%s's question", ticket.number, exc_info=True)


def _refuse_repeat_rule_conflict(
    factory: FactoryRuntime,
    caller: FactoryCaller,
    before: Sequence[Mapping[str, Any]],
    after: Sequence[Mapping[str, Any]],
    ticket_id: str | None,
) -> None:
    """Refuse an agent's write that opens a rule-conflict ask while another one stands.

    *before* and *after* are the ticket's labels around the write, so a rule-conflict
    marker added to an open ask, or an ask raised on a marked ticket, counts too. The
    refusal names the open asks; the agent decides whether its conflict is one of them.
    """
    if (
        caller.source_session_id is None
        or is_open_rule_conflict(before)
        or not is_open_rule_conflict(after)
    ):
        return
    open_asks = open_rule_conflicts(
        factory, caller.project, _stages(caller.project), except_ticket_id=ticket_id
    )
    if open_asks:
        raise _invalid(repeat_conflict_refusal(open_asks))


def _ask_events(
    settled: _Settled, *, redacted: Sequence[dict[str, Any]] = ()
) -> tuple[tuple[str, dict[str, Any]], ...]:
    if settled.raised is None:
        return ()
    payload = settled.raised.payload()
    if redacted:
        payload["redacted"] = list(redacted)
    return ((ASK_EVENT, payload),)


# ── Writes ──────────────────────────────────────────────────────────────────


def _with_parent_source(
    factory: FactoryRuntime,
    caller: FactoryCaller,
    labels: Sequence[Mapping[str, Any]],
    parent_ticket_id: str | None,
) -> Sequence[Mapping[str, Any]]:
    """*labels* with the source of the ticket a follow-up or child is filed for, when they
    name none and there's room."""
    from omnigent.omni_agents.task_source import has_source, inherited_source_labels

    parent_id = parse_id(parent_ticket_id) if parent_ticket_id is not None else None
    if parent_id is None or has_source(labels):
        return labels
    parent = factory.tickets.get_ticket(caller.project.id, parent_id)
    inherited = inherited_source_labels(parent.labels) if parent is not None else []
    if not inherited or len(labels) + len(inherited) > LABELS_MAX:
        return labels
    return [*labels, *inherited]


def create_ticket(
    factory: FactoryRuntime,
    caller: FactoryCaller,
    *,
    title: str,
    description: str = "",
    stage_id: str | None = None,
    labels: Sequence[Mapping[str, Any]] = (),
    related_ids: Sequence[str] = (),
    external_ref: str | None = None,
    source_ticket_id: str | None = None,
    follow_up_for: str | None = None,
    priority: str | int | None = None,
    parent_ticket_id: str | None = None,
) -> dict[str, Any]:
    """File a ticket, in the project's initial stage unless *stage_id* names another.

    Filing needs Editor, as do its labels, related tickets and another stage. Whoever
    files it may give it any *priority*. With *parent_ticket_id* it's filed as that
    ticket's last child on this board, in the same write, so it's never a top-level row
    while it waits to be placed.
    """
    require_level(caller, LEVEL_EDIT)
    level = _priority(priority) if priority is not None else 0
    factory.require_coordination(caller.source_session_id, "Filing tickets")
    linked: list[tuple[str, dict[str, Any]]] = []
    if external_ref is not None:
        # The file service imports ticket permissions, so load its validator after initialization.
        from omnigent.factory.files import validated_link_url

        url = validated_link_url(external_ref)
        for candidate in (external_ref, url, unquote(url)):
            if _scanned(caller, "external_ref", candidate, OUTPUT_URL_MAX_CHARS, []) != candidate:
                raise _invalid(
                    "The external link cannot be stored because it matched the secret scan"
                )
        linked.append((OUTPUT_EVENT, {"type": "link", "url": url}))
        try:
            pull_request_url(url)
        except OmnigentError:
            pass
        else:
            # A pull request also lists among the ticket's pull requests, as a linked output does.
            linked.extend(_outputs(caller, [{"type": PULL_REQUEST_OUTPUT, "url": url}]))
    found: list[dict[str, Any]] = []
    title = _scanned(
        caller, "title", _text(title, "title", TITLE_MAX_CHARS), TITLE_MAX_CHARS, found
    )
    description = _scanned(
        caller, "description", _description(description), DESCRIPTION_MAX_CHARS, found
    )
    if escalation.applies(caller.project):
        escalation.check_filing(factory, caller, labels)
        labels = escalation.with_defaults(caller.project, labels)
    labels = _with_parent_source(factory, caller, labels, source_ticket_id or parent_ticket_id)
    validated_labels = _labels(factory, caller.project, labels)
    filed = _scanned_labels(caller, validated_labels, found)
    stored = _without_decisions_checked(filed)
    from omnigent.omni_agents import task_projects

    task_projects.check_label_edit(factory, caller.project.id, None, stored)
    _refuse_repeat_rule_conflict(factory, caller, [], stored, None)
    created: dict[str, Any] = {"title": title, "description": description, "labels": stored}
    if level:
        created["priority"] = level
    if found:
        created["redacted"] = found
    related = _related(None, related_ids)
    parent_id = None
    if parent_ticket_id is not None:
        parent_id = parse_id(parent_ticket_id)
        if parent_id is None:
            raise _ticket_not_found()
        from omnigent.omni_agents.task_projects import refuse_agent_board_sub_task

        refuse_agent_board_sub_task(factory, caller.project, parent_id)
    if follow_up_for not in (None, "source_owner", "caller"):
        raise _invalid("Choose source_owner or caller for follow-up attribution")
    if follow_up_for is not None and source_ticket_id is None:
        raise _invalid("Follow-up attribution requires a source ticket")
    if follow_up_for == "source_owner" and caller.source_session_id is None:
        raise _invalid("Direct human follow-ups use the caller as requester and owner")
    attribution = follow_up_for or ("source_owner" if caller.source_session_id else "caller")
    source_id = parse_id(source_ticket_id) if source_ticket_id is not None else None
    if source_ticket_id is not None:
        if source_id is None:
            raise _ticket_not_found()
        related = _related(None, list(dict.fromkeys([*related, source_id])))
        created["source_ticket_id"] = source_id
    current = caller
    current_reads: _Reads | None = None

    def settle_creation(requester: str | None, reads: _Reads) -> list[tuple[str, dict[str, Any]]]:
        settled = _settle(
            current,
            reads,
            before=[],
            after=stored,
            filing=True,
            requested_by=requester,
            stage_id=stage_id or _stages(current.project).initial.id,
            latest_ask=None,
            comment=None,
            explicit=True,
            original_labels=validated_labels,
        )
        _refuse_settled_question(factory, current, settled.raised, filed)
        _refuse_wait_on_no_question(current, stored, stored)
        return [*_ask_events(settled), *linked]

    events = (
        settle_creation(caller.user_id, _reads(factory, caller, stored))
        if source_id is None
        else []
    )

    def check_project(session: Session, project: Project) -> None:
        nonlocal current, current_reads
        current, current_reads = _approval_context(factory, caller, project, session, stored)
        given_sign_offs(
            current,
            (),
            stored,
            from_reviewer=current_reads.from_reviewer,
            from_router=current_reads.from_router,
            filing=True,
        )

    def choose_requester(
        session: Session,
    ) -> tuple[str | None, Sequence[tuple[str, dict[str, Any]]], dict[str, Any]]:
        assert source_id is not None and current_reads is not None
        source = factory.tickets.get_ticket(caller.project.id, source_id, session=session)
        if source is None:
            raise _ticket_not_found()
        audit = {"follow_up_for": attribution}
        requester = source.owner_id if attribution == "source_owner" else caller.user_id
        return requester, settle_creation(requester, current_reads), audit

    def choose(project: Project | None) -> tuple[str, dict[str, Any]]:
        stages = _stages(project)
        # Validate against the registry under the existing creation lock.
        kind = next((label["value"] for label in stored if label["key"] == KIND_LABEL), None)
        if kind is not None and project is not None:
            rules = project_work_rules(factory_settings(project.config))
            if not any(item.id == kind for item in rules.kinds):
                raise _invalid("Choose an existing ticket kind or file without one")
        stage = stages.initial if stage_id is None else _stage(stages, stage_id)
        if stage.id != stages.initial.id:
            require_level(caller, LEVEL_EDIT)
        return stage.id, {"stage": stage.snapshot()}

    with _store_errors():
        ticket, recorded, family = factory.tickets.create_ticket_recording(
            caller.project.id,
            title=title,
            description=description,
            priority=level,
            choose_stage=choose,
            check_project=check_project
            if source_id is not None or any(label["key"] in SIGN_OFFS for label in stored)
            else None,
            actor=caller.actor,
            labels=stored,
            related_ids=related,
            requested_by=caller.user_id,
            choose_requester=choose_requester if source_id is not None else None,
            payload=created,
            events=events,
            parent=None if parent_id is None else TicketRef(caller.project.id, parent_id),
        )
    # Published as soon as the commit returns, before any read that could still fail.
    if family is None:
        factory.ticket_events_written(ticket, recorded)
    else:
        factory.ticket_events_written(ticket, [*recorded, *family.child_events])
        factory.ticket_events_written(family.parent, family.parent_events)
    factory.queue_usage(
        "ticket.filed",
        project_id=caller.project.id,
        user_id=None if caller.source_session_id else caller.user_id,
        session_id=caller.source_session_id,
        author=caller.author_kind,
        subject_id=ticket.id,
    )
    for event in recorded:
        if event.kind == ASK_EVENT:
            name, properties = "ticket.asked", {"reason": event.payload["reason"]}
        elif event.kind == "comment":
            name, properties = "ticket.commented", {"audience": event.payload["audience"]}
        else:
            continue
        factory.queue_usage(
            name,
            project_id=caller.project.id,
            user_id=None if caller.source_session_id else caller.user_id,
            session_id=caller.source_session_id,
            author=caller.author_kind,
            subject_id=ticket.id,
            props=properties,
        )
    return _with_ask(factory, current, ticket)


def _outcome_change(events: Sequence[TicketEvent]) -> str | None:
    """The outcome a stage move gave the ticket, ``reopened`` if it left its end stage, or
    ``None`` if its outcome didn't change, as when it moves between two done stages."""
    move = next((e.payload for e in events if e.kind == "updated" and "stage" in e.payload), None)
    if move is None:
        return None
    before = move.get("previous_stage", {}).get("outcome")
    after = move["stage"].get("outcome")
    return None if after == before else after or "reopened"


def _check_position(ticket: Ticket, expected: int | None) -> None:
    if expected is not None and ticket.next_event_position - 1 != expected:
        raise OmnigentError("Ticket changed; reload before writing", code=ErrorCode.CONFLICT)


def update_ticket(
    factory: FactoryRuntime,
    caller: FactoryCaller,
    ticket_id: str,
    *,
    title: str | None = None,
    description: str | None = None,
    stage_id: str | None = None,
    priority: str | int | None = None,
    expected_last_position: int | None = None,
    add_labels: Sequence[Mapping[str, Any]] = (),
    remove_labels: Sequence[str] = (),
    related_ids: Sequence[str] | None = None,
    comment: str | None = None,
    ask_options: Sequence[str] | None = None,
    audience: str | None = None,
    final: bool = False,
    outputs: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """Edit a ticket's fields, move it, change its labels, post a comment and add its
    outputs (the pull requests its work opened), at once.

    Changing its *priority* needs Manager, except raising it to Urgent.

    Label adds and removes apply to the labels as they are when the write commits,
    so concurrent label edits all survive. A final update is valid only when the
    ticket is in, or this edit moves it into, an end stage, done or cancelled. A stage
    move on its own may use the activity entries kept for moves; one batched with other
    edits can't, except a final update posted with a lone move into an end stage, which
    counts as part of the move.
    """
    require_level(caller, LEVEL_EDIT)
    factory.require_coordination(caller.source_session_id, "Editing tickets")
    ticket_key = parse_id(ticket_id)
    if ticket_key is None:
        raise _ticket_not_found()
    if final and comment is None:
        raise _invalid("A final update needs its comment")
    found: list[dict[str, Any]] = []
    options = _ask_options(ask_options)
    options = _ask_options(
        [
            _scanned(caller, f"ask_options:{index}", option, None, found)
            for index, option in enumerate(options)
        ]
    )
    new_title = (
        _scanned(caller, "title", _text(title, "title", TITLE_MAX_CHARS), TITLE_MAX_CHARS, found)
        if title is not None
        else None
    )
    new_description = (
        _scanned(caller, "description", _description(description), DESCRIPTION_MAX_CHARS, found)
        if description is not None
        else None
    )
    if escalation.applies(caller.project):
        escalation.check_edit(factory, caller, add_labels, {key.strip() for key in remove_labels})
    validated_labels = _labels(factory, caller.project, add_labels, ticket_id=ticket_key)
    added = _scanned_labels(caller, validated_labels, found)
    removed = {key.strip() for key in remove_labels}
    if removed & {label["key"] for label in added}:
        raise _invalid("A label key can't be both added and removed")
    from omnigent.omni_agents import task_projects

    linking = task_projects.check_label_edit(factory, caller.project.id, ticket_key, added)
    related = _related(ticket_key, related_ids) if related_ids is not None else None
    new_priority = _priority(priority) if priority is not None else None
    linked = _outputs(caller, outputs)
    answering = comment is not None and _answers_person(factory, caller, ticket_key)
    default = (
        _agent_default(factory, caller, audience, final=final, answering=answering)
        if comment is not None
        else None
    )
    comment = _text(comment, "comment", COMMENT_MAX_CHARS) if comment is not None else None
    posted = _comment(caller, comment, audience or default, final) if comment is not None else None
    requested = (new_title, new_description, stage_id, new_priority, related, posted)
    no_changes = all(value is None for value in requested) and not (
        added or removed or linked or options
    )
    if no_changes and expected_last_position is None:
        return get_ticket(factory, caller, ticket_key)
    reads = _reads(factory, caller, added, removed, ticket_id=ticket_key)
    current, current_reads = caller, reads
    approving = any(label["key"] in SIGN_OFFS for label in added)

    def check_project(session: Session, project: Project) -> None:
        nonlocal current, current_reads
        current, current_reads = _approval_context(
            factory, caller, project, session, added, removed, ticket_id=ticket_key
        )

    explicit = NEEDS_HUMAN_LABEL in removed | {label["key"] for label in added}
    ask_field = next(
        (
            f"label:{index}"
            for index, label in enumerate(added)
            if label["key"] == NEEDS_HUMAN_LABEL
        ),
        None,
    )

    # The rule-conflict answer this write settles, set by the edit that runs once.
    decided: list[Ask] = []
    # Whether the ticket had an open rule-conflict ask before this write, set by that edit.
    conflict_was_open = [False]
    # Whether a person's comment answered an open question, set by that edit.
    question_answered = [False]

    def edit(project: Project | None, ticket: Ticket, latest: TicketEvent | None) -> TicketChange:
        _check_position(ticket, expected_last_position)
        if no_changes:
            return TicketChange()
        # A task realized through a project stays linked to it.
        task_projects.check_label_change(ticket.labels, added, removed, checked=linking)
        after_labels = labels_after(ticket.labels, added, sorted(removed))
        _refuse_repeat_rule_conflict(factory, caller, ticket.labels, after_labels, ticket_key)
        conflict_was_open[0] = is_open_rule_conflict(ticket.labels)
        stages = _stages(project) if project is not None else None
        previous = stages.get(ticket.stage_id) if stages is not None else None
        target = _stage(stages, stage_id) if stages is not None and stage_id is not None else None
        if final:
            _require_complete(target or previous)
        moved_to = target if target is not None and target.id != ticket.stage_id else None
        reprioritized = new_priority is not None and new_priority != ticket.priority
        if reprioritized:
            _require_priority_change(caller, new_priority or 0)
        settled = _settle(
            current,
            current_reads,
            before=ticket.labels,
            after=labels_after(ticket.labels, added, sorted(removed)),
            requested_by=ticket.requested_by,
            stage_id=moved_to.id if moved_to else ticket.stage_id,
            previous_stage_id=ticket.stage_id if moved_to else None,
            latest_ask=latest,
            comment=posted["text"] if posted is not None else None,
            explicit=explicit,
            choice_question=bool(options),
            original_comment=comment,
            original_labels=labels_after(ticket.labels, validated_labels, sorted(removed)),
        )
        if options:
            # _settle recognizes a refreshed question from the unsanitized labels, so its
            # result decides; the choices must come with the comment that asks them.
            if settled.raised is None or settled.raised.reason != QUESTION:
                raise _invalid(
                    "ask_options requires a new question ask: add or change needs-human"
                )
            if posted is None:
                raise _invalid("ask_options requires a comment with the question")
            settled = replace(settled, raised=replace(settled.raised, options=options))
        comment_payload = _marked(posted, settled, audience, caller)
        _refuse_settled_question(factory, caller, settled.raised, added)
        _refuse_wait_on_no_question(caller, added, settled.labels)
        settled = replace(settled, labels=_without_decisions_checked(settled.labels))
        decided[:] = [settled.decided] if settled.decided is not None else []
        question_answered[0] = (
            settled.cleared_by == "comment"
            and settled.previous is not None
            and settled.previous.reason == QUESTION
        )
        # A wait or question the closing edit sets itself is the one it means to keep.
        sets_wait = any(label["key"] == WAITING_LABEL for label in added)
        asks = any(label["key"] == NEEDS_HUMAN_LABEL for label in added)
        after = (
            closing_labels(settled.labels, asks=asks, keeps_wait=sets_wait)
            if moved_to is not None and moved_to.is_complete
            else settled.labels
        )
        labels = after if after != ticket.labels else None
        # A refreshed ask can be the only write when sanitized labels are unchanged.
        ask_redacted = [
            entry
            for entry in found
            if (labels is None and entry["field"] == ask_field)
            or entry["field"].startswith("ask_options:")
        ]
        changes: dict[str, Any] = {
            name: value
            for name, value, previous_value in (
                ("title", new_title, ticket.title),
                ("description", new_description, ticket.description),
                ("labels", labels, ticket.labels),
                ("related_ids", related, ticket.related_ids),
            )
            if value is not None and value != previous_value
        }
        if reprioritized:
            changes["priority"] = {"before": ticket.priority, "after": new_priority}
        payload: dict[str, Any] = {"changes": changes}
        if reprioritized:
            payload["previous_priority"] = priority_name(ticket.priority)
        if settled.cleared_by is not None:
            payload["cleared_by"] = settled.cleared_by
        if redacted := _redacted_writes(found, changes):
            payload["redacted"] = redacted
        if moved_to is not None:
            changes["stage_id"] = moved_to.id
            payload["stage"] = moved_to.snapshot()
            if previous is not None:
                payload["previous_stage"] = previous.snapshot()
        summary = _summary(comment_payload, comment)
        generic: str | None = None
        if summary is None and changes:
            if moved_to is not None:
                summary = f"Moved to {moved_to.name}"
            elif set(changes) == {"priority"}:
                generic = f"Priority: {priority_title(new_priority or 0) or 'none'}"
            elif not (set(changes) == {"labels"} and _only_the_wait(labels, ticket.labels)):
                generic = "Updated the ticket"
        if summary is None and generic is None and linked:
            generic = "Linked a pull request" if len(linked) == 1 else "Linked pull requests"
        if generic is not None and not _is_real_update(ticket.latest_update):
            summary = generic
        return TicketChange(
            title=new_title,
            description=new_description,
            stage_id=changes.get("stage_id"),
            labels=labels,
            related_ids=related,
            priority=new_priority if "priority" in changes else None,
            latest_update=summary,
            payload=payload,
            comment=comment_payload,
            comment_with_move=final and moved_to is not None,
            settles_handoffs_for=_settles_handoffs(current, comment_payload, answering),
            events=(*_ask_events(settled, redacted=ask_redacted), *linked),
        )

    with _store_errors():
        written = factory.tickets.edit_ticket(
            caller.project.id,
            ticket_key,
            actor=caller.actor,
            edit=edit,
            lock_project=stage_id is not None or final or approving,
            check_project=check_project if approving else None,
            latest_kind=ASK_EVENT if explicit else _answerable(caller, posted, audience),
        )
    if written is None:
        raise _ticket_not_found()
    ticket, events = written
    if no_changes:
        return _with_ask(factory, caller, ticket)
    asked = next((event for event in events if event.kind == ASK_EVENT), None)
    cascade = _agent_task_cancel_change(caller, events)
    if cascade is not None:
        from omnigent.factory.sub_tasks import (
            cancel_open_sub_tasks,
            restore_cancelled_sub_tasks,
        )

        # Before the task's own events go out, so its chat line counts these. The task's
        # move is already written, so a failure here mustn't stop its events.
        try:
            if cascade == "cancelled":
                cancel_open_sub_tasks(factory, caller, ticket)
            else:
                restore_cancelled_sub_tasks(factory, caller, ticket)
        except Exception:
            logger.warning("Couldn't update the sub-tasks of %s", ticket.id, exc_info=True)
    factory.ticket_events_written(ticket, events)
    if decided:
        _keep_decision(factory, caller, ticket, decided[0], events)
    if (
        conflict_was_open[0] or decided or question_answered[0]
    ) and NEEDS_HUMAN_LABEL not in label_values(ticket.labels):
        _end_conflict_waits(
            factory,
            caller,
            ticket,
            answered=bool(decided) or (question_answered[0] and not conflict_was_open[0]),
            conflict=conflict_was_open[0],
        )
    if any(event.kind == "updated" for event in events):
        changes = {
            {"stage_id": "stage", "related_ids": "related"}.get(field, field)
            for event in events
            if event.kind == "updated"
            for field in event.payload.get("changes", {})
        }
        factory.queue_usage(
            "ticket.updated",
            project_id=caller.project.id,
            user_id=None if caller.source_session_id else caller.user_id,
            session_id=caller.source_session_id,
            author=caller.author_kind,
            subject_id=ticket.id,
            props={"changes": sorted(changes), "outcome": _outcome_change(events)},
        )
    commented = next((event for event in events if event.kind == "comment"), None)
    if commented is not None:
        factory.queue_usage(
            "ticket.commented",
            project_id=caller.project.id,
            user_id=None if caller.source_session_id else caller.user_id,
            session_id=caller.source_session_id,
            author=caller.author_kind,
            subject_id=ticket.id,
            props={"audience": commented.payload["audience"]},
        )
    if asked is not None:
        factory.queue_usage(
            "ticket.asked",
            project_id=caller.project.id,
            user_id=None if caller.source_session_id else caller.user_id,
            session_id=caller.source_session_id,
            author=caller.author_kind,
            subject_id=ticket.id,
            props={"reason": asked.payload["reason"]},
        )
    previous_stage_id = next(
        (
            event.payload["previous_stage"]["id"]
            for event in events
            if event.kind == "updated" and "previous_stage" in event.payload
        ),
        None,
    )
    return _with_ask(factory, current, ticket, asked, previous_stage_id=previous_stage_id)


def _agent_task_cancel_change(
    caller: FactoryCaller, events: Sequence[TicketEvent]
) -> Literal["cancelled", "reopened"] | None:
    """Whether *events* moved a ticket on an agent's board into its cancelled stage or out."""
    if not escalation.applies(caller.project):
        return None
    for event in events:
        if event.kind != "updated" or "previous_stage" not in event.payload:
            continue
        now = event.payload.get("stage", {}).get("outcome") == CANCELLED
        before = event.payload["previous_stage"].get("outcome") == CANCELLED
        if now and not before:
            return "cancelled"
        # Only back to an open stage: a task moved on to Done keeps its sub-tasks closed.
        if before and event.payload.get("stage", {}).get("outcome") is None:
            return "reopened"
    return None


def comment_on_ticket(
    factory: FactoryRuntime,
    caller: FactoryCaller,
    ticket_id: str,
    *,
    text: str,
    audience: str | None = None,
    final: bool = False,
    outputs: Sequence[Mapping[str, Any]] = (),
    expected_last_position: int | None = None,
) -> dict[str, Any]:
    """Comment on a ticket (Editor), adding any *outputs* it reports; *final* posts its
    final update for the human.

    :returns: The ticket and the comment.
    """
    require_level(caller, LEVEL_EDIT)
    linked = _outputs(caller, outputs)
    answering = _answers_person(factory, caller, ticket_id)
    default = _agent_default(factory, caller, audience, final=final, answering=answering)
    text = _text(text, "comment", COMMENT_MAX_CHARS)
    posted = _comment(caller, text, audience or default, final)
    if final and caller.source_session_id is not None:
        from omnigent.omni_agents.task_outcomes import REPLACES_KEY, final_copy_to_replace

        # An agent's own words take the place of the server's copy of its task's result.
        found = _found(factory, caller, ticket_id)
        if (copy_id := final_copy_to_replace(factory, caller.project.id, found.id)) is not None:
            posted[REPLACES_KEY] = copy_id

    # The rule-conflict answer this comment settles, set by the edit that runs once.
    decided: list[Ask] = []
    conflict_was_open = [False]
    # Whether a person's comment answered an open question, set by that edit.
    question_answered = [False]

    def edit(project: Project | None, ticket: Ticket, latest: TicketEvent | None) -> TicketChange:
        _check_position(ticket, expected_last_position)
        if final:
            _require_complete(_stages(project).get(ticket.stage_id))
        conflict_was_open[0] = is_open_rule_conflict(ticket.labels)
        settled = _settle(
            caller,
            _Reads(),
            before=ticket.labels,
            after=[dict(label) for label in ticket.labels],
            requested_by=ticket.requested_by,
            stage_id=ticket.stage_id,
            latest_ask=latest,
            comment=posted["text"],
            explicit=False,
        )
        decided[:] = [settled.decided] if settled.decided is not None else []
        question_answered[0] = (
            settled.cleared_by == "comment"
            and settled.previous is not None
            and settled.previous.reason == QUESTION
        )
        comment_payload = _marked(posted, settled, audience, caller)
        settles = _settles_handoffs(caller, comment_payload, answering)
        # An agent's task reads its agent's latest update; a person's comment or answer is
        # in its activity, and the agent's reply brings the update up to date. A final
        # update a person writes is the task's update, though.
        person_on_agent_task = (
            not final
            and caller.source_session_id is None
            and is_agent_config(caller.project.config)
        )
        latest_update = None if person_on_agent_task else _summary(comment_payload, text)
        if settled.cleared_by is None:
            return TicketChange(
                latest_update=latest_update,
                comment=comment_payload,
                settles_handoffs_for=settles,
                events=linked,
            )
        return TicketChange(
            labels=settled.labels,
            payload={"changes": {"labels": settled.labels}, "cleared_by": settled.cleared_by},
            latest_update=latest_update,
            comment=comment_payload,
            settles_handoffs_for=settles,
            events=linked,
        )

    hint = "; post the final update with the move into an end stage" if final else ""
    with _store_errors(hint):
        written = factory.tickets.edit_ticket(
            caller.project.id,
            ticket_id,
            actor=caller.actor,
            edit=edit,
            lock_project=final,
            latest_kind=_answerable(caller, posted, audience),
        )
    if written is None:
        raise _ticket_not_found()
    ticket, events = written
    [event] = [event for event in events if event.kind == "comment"]
    factory.ticket_events_written(ticket, events)
    if decided:
        _keep_decision(factory, caller, ticket, decided[0], events)
    if (
        conflict_was_open[0] or decided or question_answered[0]
    ) and NEEDS_HUMAN_LABEL not in label_values(ticket.labels):
        _end_conflict_waits(
            factory,
            caller,
            ticket,
            answered=bool(decided) or (question_answered[0] and not conflict_was_open[0]),
            conflict=conflict_was_open[0],
        )
    factory.queue_usage(
        "ticket.commented",
        project_id=caller.project.id,
        user_id=None if caller.source_session_id else caller.user_id,
        session_id=caller.source_session_id,
        author=caller.author_kind,
        subject_id=ticket.id,
        props={"audience": event.payload["audience"]},
    )
    return {
        "ticket": _with_ask(factory, caller, ticket),
        "comment": _event_views(factory, caller, ticket, [event])[0],
    }


def _settles_handoffs(
    caller: FactoryCaller, comment: dict[str, Any] | None, answering: bool
) -> str | None:
    """The session whose earlier handoffs *comment* settles, in the same write as the
    comment: a worker's reply for the human to a person's comment handed to it."""
    if answering and comment is not None and comment.get("audience") == "human":
        return caller.source_session_id
    return None


def _answerable(
    caller: FactoryCaller, posted: dict[str, Any] | None, audience: str | None
) -> str | None:
    """The event kind a write reads under the lock: a person's may answer an open ask,
    and an agent's comment that names no audience may follow up on its own."""
    if caller.source_session_id is None or (posted is not None and audience is None):
        return ASK_EVENT
    return None


def link_session(
    factory: FactoryRuntime,
    caller: FactoryCaller,
    ticket_id: str,
    session_id: str,
    *,
    involvement: str | None = None,
) -> dict[str, Any]:
    """Link a session to a ticket, or change what it did there."""
    require_level(caller, LEVEL_EDIT)
    factory.require_coordination(caller.source_session_id, "Linking sessions to tickets")
    if involvement is not None and len(involvement) > INVOLVEMENT_MAX_CHARS:
        raise _invalid(f"involvement can be at most {INVOLVEMENT_MAX_CHARS} characters")
    found: list[dict[str, Any]] = []
    if involvement is not None:
        involvement = _scanned(caller, "involvement", involvement, INVOLVEMENT_MAX_CHARS, found)
    with _store_errors():
        link = factory.tickets.link_session(
            caller.project.id, ticket_id, session_id, involvement=involvement
        )
    if link is None:
        raise _ticket_not_found()
    if found:
        logger.info(
            "Stored redacted ticket involvement in project %s, session %s: %s",
            caller.project.id,
            session_id,
            ", ".join(found[0]["rules"]),
        )
    return _session_view(link)


def unlink_session(
    factory: FactoryRuntime, caller: FactoryCaller, ticket_id: str, session_id: str
) -> bool:
    """Remove a session's link; returns whether there was one."""
    require_level(caller, LEVEL_EDIT)
    factory.require_coordination(caller.source_session_id, "Unlinking sessions from tickets")
    return factory.tickets.unlink_session(caller.project.id, ticket_id, session_id)


def reassign_owner(
    factory: FactoryRuntime,
    caller: FactoryCaller,
    ticket_id: str,
    *,
    owner_id: str,
    expected_owner_id: str | None,
) -> dict[str, Any]:
    """A human Manager hands responsibility to an existing project member, atomically."""
    require_level(caller, LEVEL_MANAGE)
    if caller.source_session_id is not None:
        raise OmnigentError("Ticket ownership needs a person", code=ErrorCode.FORBIDDEN)
    if not factory.owner_handoffs_enabled():
        raise OmnigentError("Ticket ownership handoffs are unavailable", code=ErrorCode.NOT_FOUND)
    if not isinstance(owner_id, str) or not owner_id or len(owner_id) > 256:
        raise _invalid("Choose an existing project member")

    def check_project(session: Session, project: Project) -> None:
        if (factory.project_level(project, caller.user_id, session=session) or 0) < LEVEL_MANAGE:
            raise OmnigentError("Manager access is required", code=ErrorCode.FORBIDDEN)
        if factory.project_level(project, owner_id, session=session) is None:
            raise _invalid("That person no longer has access to this project")

    def edit(
        _project: Project | None, ticket: Ticket, _latest: TicketEvent | None
    ) -> TicketChange:
        if ticket.owner_id != expected_owner_id:
            raise OmnigentError(
                "Ticket owner changed; reload before reassigning", code=ErrorCode.CONFLICT
            )
        return TicketChange(
            owner_id=owner_id,
            payload={
                "changes": {"owner_id": owner_id},
                "owner": {"before": ticket.owner_id, "after": owner_id},
            },
        )

    with _store_errors():
        result = factory.tickets.edit_ticket(
            caller.project.id,
            ticket_id,
            actor=caller.actor,
            edit=edit,
            lock_project=True,
            check_project=check_project,
        )
    if result is None:
        raise _ticket_not_found()
    if result[1]:
        factory.ticket_events_written(result[0], result[1])
    return _escalated(
        factory,
        caller.project,
        [ticket_view(result[0], _roles_for(factory, caller.project, [result[0].labels]))],
    )[0]


def owner_candidates(
    factory: FactoryRuntime, caller: FactoryCaller, *, after: str | None, limit: int
) -> dict[str, Any]:
    """Page existing project users, without offering a grant or an agent identity."""
    require_level(caller, LEVEL_MANAGE)
    if caller.source_session_id is not None:
        raise OmnigentError("Ticket ownership needs a person", code=ErrorCode.FORBIDDEN)
    if not factory.owner_handoffs_enabled():
        raise OmnigentError("Ticket ownership handoffs are unavailable", code=ErrorCode.NOT_FOUND)
    page = factory.project_grants(caller.project, after=after, limit=limit)
    people = [grant.user_id for grant in page.items if grant.level >= LEVEL_READ]
    if after is None and caller.project.user_id is not None:
        people = [caller.project.user_id] + [
            user for user in people if user != caller.project.user_id
        ]
    return {"data": [{"user_id": user} for user in people], "next_cursor": page.next_cursor}


# ── Reads ───────────────────────────────────────────────────────────────────


def _page(limit: int) -> int:
    if limit < 1:
        raise _invalid("limit must be positive")
    return min(limit, TICKET_PAGE_MAX)


def _found(factory: FactoryRuntime, caller: FactoryCaller, ticket_id: str) -> Ticket:
    ticket = factory.tickets.get_ticket(caller.project.id, ticket_id)
    if ticket is None:
        raise _ticket_not_found()
    return ticket


def completed_at(factory: FactoryRuntime, ticket: Ticket, stages: Stages) -> int | None:
    """When *ticket* entered the end stages it's in now, or ``None`` outside them.

    That's the first move of its latest run of moves into end stages, so moving between
    end stages keeps the date and reopening starts a new one. A move counts by its
    stage as the project defines it now, or as the move recorded it for a stage since
    removed, so a stage made an end stage later dates its tickets from when they moved
    there, not from the edit. The moves are read newest first, a page at a time, back to the move
    before that run. A ticket created in an end stage and never moved into one has no
    date. A stage edit moves a ticket at its activity limit without an entry, so such
    a ticket may show no date, or the date it last entered the end stages on record.
    """
    return _completion(factory, ticket, stages)


@dataclass
class _EventBudget:
    """Activity reads a listing may still make, counting each read and its entries."""

    left: int


def _ends_tickets(stages: Stages, moved_to: Mapping[str, Any]) -> bool:
    stage = stages.get(str(moved_to.get("id")))
    return stage.is_complete if stage is not None else moved_to.get("is_complete") is True


def _completion(
    factory: FactoryRuntime,
    ticket: Ticket,
    stages: Stages,
    *,
    since: int | None = None,
    budget: _EventBudget | None = None,
) -> int | None:
    """:func:`completed_at`, or with *since*, ``None`` as soon as the date is known to be
    earlier than it. The entries it reads count against *budget*."""
    stage = stages.get(ticket.stage_id)
    if stage is None or not stage.is_complete:
        return None
    first: int | None = None
    before, page = ticket.next_event_position, COMPLETION_FIRST_PAGE
    while True:
        events = factory.tickets.recent_events(
            ticket.project_id, ticket.id, "updated", before=before, limit=page
        )
        if budget is not None:
            budget.left -= 1 + len(events)
        for event in events:
            older = since is not None and event.created_at < since
            moved_to = event.payload.get("stage")
            if not isinstance(moved_to, Mapping):
                # Its move into its stage is older still, so it finished before *since*.
                if older and first is None:
                    return None
                continue
            if first is None and moved_to.get("id") != ticket.stage_id:
                return None
            if not _ends_tickets(stages, moved_to):
                return first
            if older:
                return None
            first = event.created_at
        if len(events) < page:
            return first
        before, page = events[-1].position, COMPLETION_PAGE


def _view_roles(
    project: Project,
    names: dict[str, str | EnvelopeDecodeError],
    label_lists: Sequence[Sequence[Mapping[str, Any]]],
) -> Roles:
    if not any(names_a_role(labels) for labels in label_lists):
        return Roles()
    decoded: dict[str, str] = {}
    for identity_id, name in names.items():
        if isinstance(name, EnvelopeDecodeError):
            record_unreadable_row(
                SqlProjectIdentity, (current_workspace_id(), project.id, identity_id)
            )
            raise name
        decoded[identity_id] = name
    return Roles(decoded, frozenset(retired_identities(factory_settings(project.config))))


def final_result(factory: FactoryRuntime, caller: FactoryCaller, ticket_id: str) -> dict[str, Any]:
    """Read at most one activity page; never mistake incomplete history for absence.

    The watermark identifies result-relevant state, not a unique generation. Its
    settings fingerprint covers resolved stage ids and completion flags, the only
    current stage fields selection reads. Restoring identical settings restores
    the same result, so A to B to A safely reuses A's fingerprint. Clients compare
    it together with the ticket's stage id and activity position.
    """
    require_level(caller, LEVEL_READ)
    ticket = _found(factory, caller, ticket_id)
    stages = _stages(caller.project)
    response: dict[str, Any] = {
        "stage_id": ticket.stage_id,
        "last_position": ticket.next_event_position - 1,
        "stage_settings_fingerprint": stage_settings_fingerprint(stages),
        "state": "not_completed",
        "result": None,
    }
    stage = stages.get(ticket.stage_id)
    if stage is None or not stage.is_complete:
        return response
    # Stage removal can move a full ticket without recording an event. Its old
    # final and unchanged watermark cannot establish lifecycle continuity.
    if ticket.next_event_position >= TICKET_EVENT_CAP:
        return {**response, "state": "unavailable", "reason": "history_limit"}
    try:
        page = factory.tickets.list_events(
            caller.project.id,
            ticket.id,
            limit=FINAL_RESULT_EVENT_LIMIT,
            newest_first=True,
            before_position=ticket.next_event_position,
        )
    except EnvelopeDecodeError:
        return {**response, "state": "unavailable", "reason": "unreadable_history"}
    for event in page.items:
        payload = event.payload
        if event.kind == "comment" and payload.get("final") is True:
            text = payload.get("text")
            if not isinstance(text, str) or not text.strip():
                return {**response, "state": "unavailable", "reason": "unreadable_history"}
            return {
                **response,
                "state": "present",
                "result": {
                    "event_id": event.id,
                    "position": event.position,
                    "text": text,
                    "user_id": event.actor.user_id,
                    "session_id": event.actor.session_id,
                    "created_at": event.created_at,
                },
            }
        if event.kind == "updated" and "stage" in payload:
            moved_to = payload["stage"]
            previous = payload.get("previous_stage")
            if not isinstance(moved_to, Mapping) or (
                previous is not None and not isinstance(previous, Mapping)
            ):
                return {**response, "state": "unavailable", "reason": "unreadable_history"}
            # Current definitions may reclassify a historical active stage as an
            # end stage; only its recorded flag can prove that interval's boundary.
            if not isinstance(moved_to.get("is_complete"), bool) or (
                isinstance(previous, Mapping) and not isinstance(previous.get("is_complete"), bool)
            ):
                return {**response, "state": "unavailable", "reason": "unreadable_history"}
            if moved_to["is_complete"] is False or (
                isinstance(previous, Mapping) and previous["is_complete"] is False
            ):
                return {**response, "state": "absent"}
    if page.next_cursor is not None:
        return {**response, "state": "unavailable", "reason": "history_limit"}
    return {**response, "state": "absent"}


def get_ticket_url(
    factory: FactoryRuntime, caller: FactoryCaller, ticket_id: str
) -> dict[str, Any]:
    """Return authorized coordinates; only the connected client can supply a browser base."""
    require_level(caller, LEVEL_READ)
    ticket = _found(factory, caller, ticket_id)
    return {
        "ticket_url": None,
        "workspace_id": current_workspace_id(),
        "project_id": caller.project.id,
        "number": ticket.number,
    }


def get_ticket(factory: FactoryRuntime, caller: FactoryCaller, ticket_id: str) -> dict[str, Any]:
    """A ticket, with its open ask and when it finished (see :func:`completed_at`)."""
    require_level(caller, LEVEL_READ)
    if get_envelope_cipher(domain=FACTORY_ENVELOPE_DOMAIN) is None:
        return _with_ask(factory, caller, _found(factory, caller, ticket_id), receiving=True)
    ticket, names, latest = factory.tickets.get_ticket_with_context(caller.project.id, ticket_id)
    if ticket is None:
        raise _ticket_not_found()
    if isinstance(latest, EnvelopeDecodeError):
        if needs_human(ticket.labels) is not None:
            raise latest
        latest = None
    ask = (
        open_ask(
            ticket.labels,
            latest,
            requested_by=ticket.requested_by,
            stage_id=ticket.stage_id,
            owner=caller.project.user_id,
            settings=factory_settings(caller.project.config),
        )
        if needs_human(ticket.labels) is not None
        else None
    )
    view = {
        **ticket_view(ticket, _view_roles(caller.project, names, [ticket.labels])),
        "ask": ask.view(owner=caller.project.user_id) if ask is not None else None,
        "completed_at": completed_at(factory, ticket, _stages(caller.project)),
    }
    escalation.with_escalations(factory, caller.project, [view])
    return _with_family(factory, caller, view, ticket, receiving=True)


def _with_family(
    factory: FactoryRuntime,
    caller: FactoryCaller,
    view: dict[str, Any],
    ticket: Ticket,
    *,
    receiving: bool = False,
) -> dict[str, Any]:
    family = factory.tickets.get_family(caller.project.id, view["id"])
    shown = (
        {**view, "parent": None, "children": []}
        if family is None
        else {**view, **family_view(factory, caller, family)}
    )
    if not receiving:
        return shown
    # Imported here: the hand-off link reads this module's asks.
    from omnigent.omni_agents.hand_off_link import receiving_view

    receiving_ticket = receiving_view(factory, caller, ticket)
    return shown if receiving_ticket is None else {**shown, "receiving_ticket": receiving_ticket}


_TICKET_NUMBER_REFERENCE = re.compile(r"T-([1-9][0-9]{0,14})", re.IGNORECASE)


def get_ticket_by_number(
    factory: FactoryRuntime, caller: FactoryCaller, reference: str
) -> dict[str, Any]:
    """Resolve a project-qualified short reference without exposing other projects."""
    require_level(caller, LEVEL_READ)
    matched = _TICKET_NUMBER_REFERENCE.fullmatch(reference)
    if matched is None:
        raise _ticket_not_found()
    number = int(matched.group(1))
    ticket = factory.tickets.get_ticket_by_number(caller.project.id, number)
    if ticket is None:
        raise _ticket_not_found()
    return {"id": ticket.id, "project_id": ticket.project_id, "number": ticket.number}


def _require_exact(factory: FactoryRuntime, field: str) -> None:
    """Refuse a filter field this database can't compare exactly, such as owner ids
    on MySQL until the owner column compares them exactly.

    :raises OmnigentError: ``INVALID_INPUT`` for a field tickets don't filter on, before
        ``CONFLICT`` for one this database can't compare exactly.
    """
    if field not in FILTER_FIELDS:
        raise _invalid(f"{field} is not a ticket filter")
    if field not in factory.tickets.filter_groups():
        raise OmnigentError(
            f"Filtering by {field} isn't available on this database yet, because it "
            "doesn't compare those values exactly",
            code=ErrorCode.CONFLICT,
        )


def _filter_fingerprint(lane: TicketFilter, stage_id: str | None) -> str:
    """A short digest of one filtered listing, so its cursors resume only that listing."""
    listing = json.dumps(
        [lane.field, lane.values if lane.values is not None else lane.value, stage_id],
        separators=(",", ":"),
    )
    return hashlib.sha256(listing.encode()).hexdigest()[:16]


def _store_cursor(after: str | None, fingerprint: str | None) -> str | None:
    """The store cursor *after* carries, when it belongs to this listing's filter.

    :raises OmnigentError: ``INVALID_INPUT`` for a cursor from a different filter.
    """
    if after is None:
        return None
    filtered = after.startswith(_FILTER_CURSOR_PREFIX)
    if fingerprint is None and not filtered:
        return after
    if fingerprint is not None and filtered:
        mark, _, cursor = after.removeprefix(_FILTER_CURSOR_PREFIX).partition(".")
        if mark == fingerprint:
            return cursor
    raise _invalid("This cursor belongs to a different filter; start again from the first page")


def _number_mark(mark: str, number: int) -> str:
    """A number search's cursor fingerprint. Servers that predate number search refuse it."""
    return hashlib.sha256(f"{mark}:number:{number}".encode()).hexdigest()[:16]


def _pending_mark(mark: str) -> str:
    """The fingerprint of a number search that hasn't shown its named ticket yet."""
    return hashlib.sha256(f"{mark}:pending".encode()).hexdigest()[:16]


def _number_cursor(after: str | None, mark: str, legacy: str | None) -> tuple[str | None, bool]:
    """The store cursor a number search's *after* carries, and whether the named ticket
    was already shown. A cursor marked *legacy*, or an unmarked one when *legacy* is
    ``None``, comes from an older server that never showed it.

    :raises OmnigentError: ``INVALID_INPUT`` for a cursor from a different filter.
    """
    if after is None:
        return None, True
    if after.startswith(_FILTER_CURSOR_PREFIX):
        found, _, cursor = after.removeprefix(_FILTER_CURSOR_PREFIX).partition(".")
        if found in (mark, _pending_mark(mark), legacy):
            return cursor, found == mark
    elif legacy is None:
        return after, False
    raise _invalid("This cursor belongs to a different filter; start again from the first page")


def _number_next(
    cursor: str | None,
    mark: str,
    shown: bool,
    found: list[tuple[Ticket, dict[str, str]]],
    number: int,
) -> str | None:
    """The next cursor of a number search: marked pending until the named ticket shows."""
    if cursor is None:
        return None
    if not (shown or any(ticket.number == number for ticket, _ in found)):
        mark = _pending_mark(mark)
    return f"{_FILTER_CURSOR_PREFIX}{mark}.{cursor}"


@dataclass(frozen=True)
class _BoardFilter:
    needs: str | None = None
    terms: tuple[str, ...] = ()
    number: int | None = None

    @property
    def active(self) -> bool:
        return self.needs is not None or bool(self.terms)


def _board_filter(
    caller: FactoryCaller, needs: str | None, query: str | None = None
) -> _BoardFilter:
    if needs not in (None, "you", "input"):
        raise _invalid("needs must be you or input")
    if needs == "you" and caller.user_id is None:
        raise _invalid("This filter requires an authenticated caller identity")
    terms = tuple(search_terms(query)) if query is not None else ()
    if query is not None and not terms:
        raise _invalid("Search for at least one word")
    return _BoardFilter(needs, terms, _number_query(query) if query is not None else None)


def _board_mark(
    caller: FactoryCaller,
    selected: _BoardFilter,
    mode: str,
    stage_id: str | None,
    owner: OwnerSelection,
    kind: str | None = None,
) -> str:
    scope = [
        current_workspace_id(),
        caller.project.id,
        caller.user_id,
        mode,
        selected.needs,
        selected.terms,
        stage_id,
        owner,
    ]
    if kind is not None:
        scope.extend(["kind", kind])
    return hashlib.sha256(json.dumps(scope, separators=(",", ":")).encode()).hexdigest()[:16]


def _owner_contains(owner: OwnerSelection, value: str | None) -> bool:
    return (
        owner is None
        or owner == ()
        or (value or "") in ((owner,) if isinstance(owner, str) else owner)
    )


def _board_hit(
    ticket: Ticket,
    caller: FactoryCaller,
    selected: _BoardFilter,
    asks: dict[str, TicketEvent],
    settings: Mapping[str, Any],
    rules: WorkRules | InvalidWorkRules | None = None,
) -> dict[str, str] | None:
    if selected.needs is not None:
        ask = open_ask(
            ticket.labels,
            asks.get(ticket.id),
            requested_by=ticket.requested_by,
            stage_id=ticket.stage_id,
            owner=caller.project.user_id,
            settings=settings,
            rules=rules,
        )
        if ask is None:
            return None
        if selected.needs == "you" and (
            not answers(caller, ask)
            if ask.reason == APPROVED_LABEL
            else caller.user_id not in ask.responders or caller.user_id == ask.asker
        ):
            return None
    return _query_match(ticket, list(selected.terms), selected.number) if selected.terms else {}


def _board_scan(
    factory: FactoryRuntime,
    caller: FactoryCaller,
    selected: _BoardFilter,
    *,
    stage_id: str | None,
    owner: OwnerSelection,
    after: str | None,
    limit: int,
    budget: list[int],
    kind: str | None = None,
    skip_number: int | None = None,
) -> tuple[list[tuple[Ticket, dict[str, str]]], str | None]:
    """Filter bounded source pages, resuming at the last candidate actually examined.

    Charge prefetched rows and the store's lookahead against the shared budget,
    including rows after a match cap. Sparse pages can be empty with a cursor.
    """
    settings = factory_settings(caller.project.config) if selected.needs is not None else {}
    rules: WorkRules | InvalidWorkRules | None = None
    found: list[tuple[Ticket, dict[str, str]]] = []
    cursor, more = after, True
    while budget[0] > 1 and more:
        source_limit = min(TICKET_PAGE_MAX, budget[0] - 1)
        with _store_errors():
            page = factory.tickets.list_tickets(
                caller.project.id,
                stage_id=stage_id,
                owner=owner if kind is None else None,
                kind=kind,
                stage_ids=[stage.id for stage in _stages(caller.project).stages]
                if owner is not None or kind is not None
                else (),
                after=cursor,
                limit=source_limit,
            )
            # Owner rows can leave between selecting their keys and loading them.
            # A continuation proves a full key window even when some rows disappeared.
            budget[0] -= source_limit + 1 if page.next_cursor is not None else len(page.items)
            asks = (
                factory.tickets.board_asks(caller.project.id, page.items)
                if selected.needs == "you"
                else {}
            )
        more = page.next_cursor is not None
        for index, ticket in enumerate(page.items):
            cursor = ticket_cursor(ticket)
            if kind is not None and not _owner_contains(owner, ticket.owner_id):
                continue
            if skip_number is not None and ticket.number == skip_number:
                continue
            if (
                rules is None
                and selected.needs is not None
                and ticket.id not in asks
                and needs_human(ticket.labels) is not None
            ):
                rules = project_work_rules(settings)
            hit = _board_hit(ticket, caller, selected, asks, settings, rules)
            if hit is not None:
                found.append((ticket, hit))
                if len(found) == limit:
                    return found, cursor if more or index + 1 < len(page.items) else None
        cursor = page.next_cursor
    return found, cursor if more else None


def _named_board_hit(
    factory: FactoryRuntime,
    caller: FactoryCaller,
    selected: _BoardFilter,
    number: int,
    *,
    stage_id: str | None,
    owner: OwnerSelection,
) -> tuple[Ticket, dict[str, str]] | None:
    """The ticket a number search names, read directly, when it passes the board filter."""
    with _store_errors():
        ticket = factory.tickets.get_ticket_by_number(caller.project.id, number)
        if (
            ticket is None
            or (stage_id is not None and ticket.stage_id != stage_id)
            or not _owner_contains(owner, ticket.owner_id)
        ):
            return None
        asks = (
            factory.tickets.board_asks(caller.project.id, [ticket])
            if selected.needs == "you"
            else {}
        )
    settings = factory_settings(caller.project.config) if selected.needs is not None else {}
    hit = _board_hit(ticket, caller, selected, asks, settings)
    return (ticket, hit) if hit is not None else None


def _board_listing(
    factory: FactoryRuntime,
    caller: FactoryCaller,
    selected: _BoardFilter,
    *,
    stage_id: str | None,
    owner: OwnerSelection,
    after: str | None,
    limit: int,
    mode: str,
    kind: str | None = None,
) -> dict[str, Any]:
    if kind is not None:
        with _store_errors():
            ticket_filter(kind=kind)
            ticket_filter(owner=owner)
        _require_exact(factory, "kind")
    if owner is not None:
        _require_exact(factory, "owner")
    mark = _board_mark(caller, selected, mode, stage_id, owner, kind)
    number = selected.number if mode == "search" and kind is None else None
    if number is None:
        store_after, shown = _store_cursor(after, mark), False
    else:
        legacy, mark = mark, _number_mark(mark, number)
        store_after, shown = _number_cursor(after, mark, legacy)
    named = (
        _named_board_hit(factory, caller, selected, number, stage_id=stage_id, owner=owner)
        if number is not None and after is None
        else None
    )
    budget = [SCAN_MAX]
    found, cursor = _named_first(
        named,
        lambda size: _board_scan(
            factory,
            caller,
            selected,
            stage_id=stage_id,
            owner=owner,
            after=store_after,
            limit=size,
            budget=budget,
            kind=kind,
            skip_number=number if shown else None,
        ),
        _page(limit),
    )
    roles = _roles_for(factory, caller.project, [ticket.labels for ticket, _ in found])
    next_cursor = (
        _number_next(cursor, mark, shown, found, number)
        if number is not None
        else f"{_FILTER_CURSOR_PREFIX}{mark}.{cursor}"
        if cursor
        else None
    )
    return {
        "data": _escalated(
            factory,
            caller.project,
            [
                {**ticket_view(ticket, roles), **({"match": hit} if mode == "search" else {})}
                for ticket, hit in found
            ],
        ),
        "next_cursor": next_cursor,
    }


def _board_counts(
    factory: FactoryRuntime,
    caller: FactoryCaller,
    selected: _BoardFilter,
    owners: Sequence[OwnerSelection],
    *,
    owner_filter: OwnerSelection = None,
    field: str = "owner",
) -> dict[tuple[OwnerSelection, str], dict[str, Any]]:
    """Count cells with one shared candidate budget; unknown is never zero or a guess."""
    budget = [SCAN_MAX]
    result: dict[tuple[OwnerSelection, str], dict[str, Any]] = {}
    for owner in owners:
        for stage in _stages(caller.project).stages:
            if field == "owner" and not _owner_contains(
                owner_filter, owner if isinstance(owner, str) else None
            ):
                n, exhausted = 0, True
            elif budget[0] > 1:
                found, cursor = _board_scan(
                    factory,
                    caller,
                    selected,
                    stage_id=stage.id,
                    owner=owner if field == "owner" else owner_filter,
                    kind=owner if field == "kind" and isinstance(owner, str) else None,
                    after=None,
                    limit=FILTER_COUNT_MAX + 1,
                    budget=budget,
                )
                n, exhausted = len(found), cursor is None
            else:
                n, exhausted = 0, False
            capped = n > FILTER_COUNT_MAX
            result[owner, stage.id] = {
                "count": min(n, FILTER_COUNT_MAX) if exhausted or capped else None,
                "more": capped,
                "complete": exhausted and not capped,
            }
    return result


def list_tickets(
    factory: FactoryRuntime,
    caller: FactoryCaller,
    *,
    stage_id: str | None = None,
    order: Literal["newest", "priority"] = "newest",
    owner: OwnerSelection = None,
    kind: str | None = None,
    after: str | None = None,
    limit: int = 50,
    completed_since: int | None = None,
    needs: str | None = None,
) -> dict[str, Any]:
    """One page of the project's tickets, newest first, optionally in one stage and
    either finished since *completed_since* or narrowed by owner or kind.

    With ``order="priority"``, a stage is required and other filters are refused.
    Levels 1 through 4 precede 0, newest first within each level. Its cursor cannot
    resume a newest-first listing, or vice versa.

    With *completed_since*, only tickets that finished at or after it (see
    :func:`completed_at`), each with its ``completed_at``, still newest filed first. A
    call reads at most :data:`SCAN_MAX` tickets and about
    :data:`COMPLETED_SINCE_EVENT_BUDGET` activity reads, so a page can hold few or none
    while ``next_cursor`` continues. A ticket with only comments since then still costs
    one indexed read of up to :data:`COMPLETION_FIRST_PAGE` entries, so a call may make
    one per ticket it reads.

    Otherwise *owner* (the canonical user id of whoever filed the ticket, matched exactly)
    narrows it, an empty value selecting tickets without an owner; it doesn't combine
    with *completed_since*. A filtered page's ``next_cursor`` resumes only the same owner
    and stage. *kind* selects an indexed kind ID, with an empty value selecting the
    No kind lane. Kind combines with owner and action filters through the same bounded scan.

    :raises OmnigentError: ``INVALID_INPUT`` for an indexed filter with *completed_since*, or
        ``CONFLICT`` where this database can't compare owner ids exactly.
    """
    require_level(caller, LEVEL_READ)
    if order not in ("newest", "priority"):
        raise _invalid("Choose newest or priority order")
    if order == "priority" and (
        stage_id is None
        or owner is not None
        or kind is not None
        or needs is not None
        or completed_since is not None
    ):
        raise _invalid("priority order requires stage_id and cannot combine with other filters")
    selected = _board_filter(caller, needs)
    if completed_since is not None:
        if selected.active:
            raise _invalid("completed_since doesn't combine with board action filters")
        if owner is not None:
            raise _invalid("completed_since doesn't combine with an owner filter")
        if kind is not None:
            raise _invalid("completed_since doesn't combine with a kind filter")
        return _finished_since(
            factory, caller, completed_since, stage_id=stage_id, after=after, limit=limit
        )
    if selected.active or (kind is not None and owner is not None):
        return _board_listing(
            factory,
            caller,
            selected,
            stage_id=stage_id,
            owner=owner,
            after=after,
            limit=limit,
            mode="list",
            kind=kind,
        )
    with _store_errors():
        lane = ticket_filter(owner=owner, kind=kind)
    fingerprint, stage_ids = None, []
    if lane is not None:
        _require_exact(factory, lane.field)
        fingerprint = _filter_fingerprint(lane, stage_id)
        if stage_id is None:
            stage_ids = [stage.id for stage in _stages(caller.project).stages]
    with _store_errors():
        query: dict[str, Any] = {
            "stage_id": stage_id,
            "order": order,
            "owner": owner,
            "kind": kind,
            "stage_ids": stage_ids,
            "after": _store_cursor(after, fingerprint),
            "limit": _page(limit),
        }
        if get_envelope_cipher(domain=FACTORY_ENVELOPE_DOMAIN) is None:
            page = factory.tickets.list_tickets(caller.project.id, **query)
            roles = _roles_for(factory, caller.project, [ticket.labels for ticket in page.items])
        else:
            page, names = factory.tickets.list_tickets_with_roles(caller.project.id, **query)
            roles = _view_roles(caller.project, names, [ticket.labels for ticket in page.items])
    next_cursor = page.next_cursor
    if next_cursor is not None and fingerprint is not None:
        next_cursor = f"{_FILTER_CURSOR_PREFIX}{fingerprint}.{next_cursor}"
    views = [ticket_view(ticket, roles) for ticket in page.items]
    escalation.with_escalations(factory, caller.project, views)
    return {"data": views, "next_cursor": next_cursor}


def list_events(
    factory: FactoryRuntime,
    caller: FactoryCaller,
    ticket_id: str,
    *,
    after: str | None = None,
    since_position: int | None = None,
    before_position: int | None = None,
    limit: int = 50,
    newest_first: bool = False,
) -> dict[str, Any]:
    """One page of activity; the cursor continues in the requested direction."""
    require_level(caller, LEVEL_READ)
    ticket = _found(factory, caller, ticket_id)
    with _store_errors():
        page = factory.tickets.list_events(
            caller.project.id,
            ticket.id,
            after=after,
            since_position=since_position,
            before_position=before_position,
            limit=_page(limit),
            newest_first=newest_first,
        )
    from omnigent.omni_agents.task_outcomes import replaced_copies

    # A copy of the result that the agent's own final update replaced isn't shown at all.
    hidden = replaced_copies(factory, caller.project.id, page.items)
    shown = [event for event in page.items if event.id not in hidden]
    return {
        "data": _event_views(factory, caller, ticket, shown),
        "next_cursor": page.next_cursor,
    }


def pull_requests(
    factory: FactoryRuntime, caller: FactoryCaller, ticket_id: str, *, after: str | None = None
) -> dict[str, Any]:
    """One page of the ticket's linked pull requests, newest first.

    A page is one indexed read of up to :data:`EVENT_PAGE_MAX` outputs before *after*,
    keeping up to :data:`PULL_REQUESTS_MAX` distinct links. ``next_cursor`` continues
    before the last output the page read; a link can recur on a later page.
    """
    require_level(caller, LEVEL_READ)
    ticket = _found(factory, caller, ticket_id)
    before = _output_position(after)
    with _store_errors():
        outputs = factory.tickets.recent_events(
            caller.project.id, ticket.id, OUTPUT_EVENT, before=before, limit=EVENT_PAGE_MAX
        )
    # One link past the limit, from the same read, says whether a later page has any.
    found = linked_pull_requests(
        ((event.position, event.payload) for event in outputs), PULL_REQUESTS_MAX + 1
    )
    links = found[:PULL_REQUESTS_MAX]
    stopped: int | None = None
    if len(found) > PULL_REQUESTS_MAX:
        stopped = links[-1][1]
    elif len(outputs) == EVENT_PAGE_MAX:
        stopped = outputs[-1].position
    return {
        "data": [{"url": url} for url, _ in links],
        "next_cursor": str(stopped) if stopped is not None else None,
    }


def _output_position(cursor: str | None) -> int:
    """The event position a pull request page reads before; the newest without a cursor."""
    if cursor is None:
        return TICKET_EVENT_CAP
    if not (cursor.isascii() and cursor.isdigit()) or int(cursor) > TICKET_EVENT_CAP:
        raise _invalid("Bad pull request cursor")
    return int(cursor)


def list_sessions(
    factory: FactoryRuntime,
    caller: FactoryCaller,
    ticket_id: str,
    *,
    after: str | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    """One page of a ticket's linked sessions."""
    require_level(caller, LEVEL_READ)
    ticket = _found(factory, caller, ticket_id)
    with _store_errors():
        page = factory.tickets.ticket_sessions(
            caller.project.id, ticket.id, after=after, limit=_page(limit)
        )
    return {"data": [_session_view(link) for link in page.items], "next_cursor": page.next_cursor}


def related_tickets(
    factory: FactoryRuntime,
    caller: FactoryCaller,
    ticket_id: str,
    *,
    after: str | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    """One ID-ordered page of related tickets, skipping missing rows.

    A related ticket on another board the caller can read is listed too, as a link to
    that board (an agent sees only its state); one the caller can't read is left out.
    """
    require_level(caller, LEVEL_READ)
    ticket = _found(factory, caller, ticket_id)
    if after is not None:
        after = parse_id(after)
        if after is None:
            raise _invalid("malformed cursor")
    limit = _page(limit)
    candidates = sorted(value for value in ticket.related_ids if after is None or value > after)
    page_ids = candidates[:limit]
    with _store_errors():
        here = factory.tickets.get_tickets(caller.project.id, page_ids)
    roles = _roles_for(factory, caller.project, [item.labels for item in here.values()])
    views = dict(
        zip(
            here,
            _escalated(
                factory, caller.project, [ticket_view(item, roles) for item in here.values()]
            ),
            strict=True,
        )
    )
    views.update(
        _related_elsewhere(factory, caller, [value for value in page_ids if value not in here])
    )
    return {
        "data": [views[value] for value in page_ids if value in views],
        "next_cursor": page_ids[-1] if len(candidates) > limit else None,
    }


def _related_elsewhere(
    factory: FactoryRuntime, caller: FactoryCaller, ticket_ids: Sequence[str]
) -> dict[str, dict[str, Any]]:
    """The related tickets among *ticket_ids* on the caller's other boards, by id.

    A related id names no board, so the caller's own and shared boards are searched,
    each found ticket checked against the caller's access there.
    """
    if not ticket_ids:
        return {}
    boards = [
        project.id
        for project, _level in factory.task_projects(caller.user_id)
        if project.id != caller.project.id
    ]
    with _store_errors():
        found = factory.tickets.get_tickets_across(boards, ticket_ids)
    refs = [TicketRef(item.project_id, item.id) for item in found.values()]
    return {ref.ticket_id: view for ref, view in _resolve_links(factory, caller, refs).items()}


# ── Parent and child tickets ────────────────────────────────────────────────


def caller_on(
    factory: FactoryRuntime,
    caller: FactoryCaller,
    project_id: str,
    *,
    writing: bool = False,
    filing: bool = False,
) -> FactoryCaller:
    """The same caller's authority on another project, for a link that crosses projects.

    A person needs their own access there. An agent session works from its home project
    (the one it's filed in): reading needs that project among the target's board
    readers, and writing needs what filing there needs, the home project's live Lead.
    With *filing*, a link that completes a filing also admits whoever may file there.

    :raises OmnigentError: ``NOT_FOUND`` when the caller can't reach that project, or
        ``FORBIDDEN`` when an agent session other than the live Lead writes there.
    """
    if project_id == caller.project.id:
        return caller
    project, _active = gated_project(factory, project_id)
    if not factory_enabled(project.config):
        raise OmnigentError("Project not found", code=ErrorCode.NOT_FOUND)
    if caller.source_session_id is None:
        return project_access(factory, project.id, caller.user_id, project=project)
    from omnigent.factory import board_reads

    source = factory.session_conversation(caller.source_session_id)
    if source is None or source.project_id is None:
        raise OmnigentError("Project not found", code=ErrorCode.NOT_FOUND)
    if source.project_id != project.id:
        if writing:
            actor = {} if caller.level_cap is None else {"level_cap": str(caller.level_cap)}
            board_reads.authorize_lead(
                factory, source, actor, project.id, reading=False, filing=filing
            )
        else:
            home = factory.project(source.project_id, refresh_gate=False)
            if home is None:
                raise OmnigentError("Project not found", code=ErrorCode.NOT_FOUND)
            board_reads.require_reader(home, project)
    return agent_caller(
        factory,
        project,
        caller.source_session_id,
        caller.user_id,
        caller.level_cap,
        credential_owner=caller.principal_id,
    )


def _link_target(project_id: str | None, ticket_id: str, home: str) -> TicketRef:
    parsed_ticket = parse_id(ticket_id)
    parsed_project = home if project_id is None else parse_id(project_id)
    if parsed_ticket is None or parsed_project is None:
        raise _invalid("A child ticket needs a ticket id and, on another project, its project id")
    return TicketRef(parsed_project, parsed_ticket)


#: What an agent sees of a linked ticket on another project: its state, never its text,
#: which it reads, framed as untrusted, with project_board_read.
_FOREIGN_LINK_FIELDS = ("id", "project_id", "number", "stage_id", "is_complete", "outcome")


def _linked_view(ticket: Ticket, stages: Stages, *, foreign: bool = False) -> dict[str, Any]:
    stage = stages.get(ticket.stage_id)
    view = {
        "id": ticket.id,
        "project_id": ticket.project_id,
        "number": ticket.number,
        "title": ticket.title,
        "stage_id": ticket.stage_id,
        "stage_name": stage.name if stage is not None else None,
        "is_complete": bool(stage and stage.is_complete),
        "outcome": stage.outcome if stage is not None else None,
        "latest_update": ticket.latest_update,
        "requested_by": ticket.requested_by,
        "updated_at": ticket.updated_at,
    }
    return {key: view[key] for key in _FOREIGN_LINK_FIELDS} if foreign else view


def _resolve_links(
    factory: FactoryRuntime, caller: FactoryCaller, refs: Sequence[TicketRef]
) -> dict[TicketRef, dict[str, Any]]:
    """Each linked ticket the caller may read, by reference; the rest are left out.

    Each project is checked once and its tickets read in one query.
    """
    by_project: dict[str, list[str]] = {}
    for ref in refs:
        by_project.setdefault(ref.project_id, []).append(ref.ticket_id)
    found: dict[TicketRef, dict[str, Any]] = {}
    for project_id, ticket_ids in by_project.items():
        try:
            there = caller_on(factory, caller, project_id)
            require_level(there, LEVEL_READ)
        except OmnigentError:
            continue
        stages = _stages(there.project)
        foreign = caller.source_session_id is not None and project_id != caller.project.id
        for ticket in factory.tickets.get_tickets(project_id, ticket_ids).values():
            found[TicketRef(ticket.project_id, ticket.id)] = _linked_view(
                ticket, stages, foreign=foreign
            )
    return found


def family_view(
    factory: FactoryRuntime, caller: FactoryCaller, family: TicketFamily
) -> dict[str, Any]:
    """A ticket's parent and ordered children as plain data.

    Each link names its project and ticket. Its ``ticket`` is a summary, or null when
    the caller can't read that project or the ticket is gone, so the order and count
    stay whole without revealing what's there. An agent sees only the state of a
    ticket on another project.
    """
    refs = [*([family.parent] if family.parent else []), *family.children]
    found = _resolve_links(factory, caller, refs)

    def link(ref: TicketRef) -> dict[str, Any]:
        return {**ref.view(), "ticket": found.get(ref)}

    return {
        "parent": link(family.parent) if family.parent is not None else None,
        "children": [link(ref) for ref in family.children],
    }


def ticket_family(
    factory: FactoryRuntime, caller: FactoryCaller, ticket_id: str
) -> dict[str, Any]:
    """A ticket's parent and its children, in the parent's order."""
    require_level(caller, LEVEL_READ)
    family = factory.tickets.get_family(caller.project.id, ticket_id)
    if family is None:
        raise _ticket_not_found()
    return {"ticket_id": parse_id(ticket_id), **family_view(factory, caller, family)}


def _back_office_placing(
    factory: FactoryRuntime, caller: FactoryCaller, parent: Ticket, child: TicketRef
) -> bool:
    """Whether this placement finishes a back office's hand-off of its task: the parent is
    the task its worker works on, and the child is a ticket it filed elsewhere for that task.

    :raises OmnigentError: ``FORBIDDEN`` when a back office's worker places anything else
        from another project.
    """
    from omnigent.factory import board_reads

    if caller.source_session_id is None or child.project_id == caller.project.id:
        return False
    source = factory.session_conversation(caller.source_session_id)
    task_id = (
        board_reads.back_office_task(factory, caller.project, source)
        if source is not None and source.project_id == caller.project.id
        else None
    )
    if task_id is None:
        return False
    if parent.id != task_id or not _filed_for(factory, caller.project.id, task_id, child):
        raise OmnigentError(
            "A back office places only the tickets it filed for its task, under that task",
            code=ErrorCode.FORBIDDEN,
        )
    return True


def _filed_for(factory: FactoryRuntime, project_id: str, task_id: str, child: TicketRef) -> bool:
    """Whether *child* was filed from *project_id* for its ticket *task_id*."""
    first = factory.tickets.list_events(child.project_id, child.ticket_id, limit=1).items
    source = first[0].payload.get("source") if first else None
    return (
        first[0].kind == "created"
        and isinstance(source, dict)
        and source.get("project_id") == project_id
        and source.get("ticket_id") == task_id
    )


def place_child(
    factory: FactoryRuntime,
    caller: FactoryCaller,
    ticket_id: str,
    child_ticket_id: str,
    *,
    child_project_id: str | None = None,
    position: int | None = None,
) -> dict[str, Any]:
    """Add a child ticket, from any project, at *position*, or move an existing one there.

    Needs Editor on this project and on the child's. *position* counts from 0; left out,
    a new child goes last and a moved one moves last.
    """
    require_level(caller, LEVEL_EDIT)
    parent = factory.tickets.get_ticket(caller.project.id, ticket_id)
    if parent is None:
        raise _ticket_not_found()
    child = _link_target(child_project_id, child_ticket_id, caller.project.id)
    family = factory.tickets.get_family(caller.project.id, parent.id)
    if family is None or child not in family.children:
        # Reordering is fine; a new child under a task that's a project isn't.
        from omnigent.omni_agents.task_projects import refuse_agent_board_sub_task

        refuse_agent_board_sub_task(factory, caller.project, parent.id)
    there = caller_on(
        factory,
        caller,
        child.project_id,
        writing=True,
        filing=_back_office_placing(factory, caller, parent, child),
    )
    if there.level < LEVEL_EDIT:
        raise OmnigentError(
            "Adding a child needs Editor access to the child's project",
            code=ErrorCode.FORBIDDEN,
        )
    with _store_errors():
        written = factory.tickets.place_child(
            TicketRef(parent.project_id, parent.id), child, position=position, actor=caller.actor
        )
    if written is None:
        raise _ticket_not_found()
    _announce_family_write(factory, written)
    return {"ticket_id": parent.id, **family_view(factory, caller, written.family)}


def remove_child(
    factory: FactoryRuntime,
    caller: FactoryCaller,
    ticket_id: str,
    child_ticket_id: str,
    *,
    child_project_id: str | None = None,
) -> dict[str, Any]:
    """Take a child out of a ticket's children and clear its link back (Editor).

    The parent's list is its own, so this needs Editor only here: a child whose project
    the caller can no longer reach can still be removed.
    """
    require_level(caller, LEVEL_EDIT)
    parent = parse_id(ticket_id)
    if parent is None:
        raise _ticket_not_found()
    child = _link_target(child_project_id, child_ticket_id, caller.project.id)
    with _store_errors():
        written = factory.tickets.remove_child(
            TicketRef(caller.project.id, parent), child, actor=caller.actor
        )
    if written is None:
        raise _ticket_not_found()
    _announce_family_write(factory, written)
    return {"ticket_id": parent, **family_view(factory, caller, written.family)}


def _announce_family_write(factory: FactoryRuntime, written: Any) -> None:
    if written.parent_events:
        factory.ticket_events_written(written.parent, written.parent_events)
    if written.child is not None and written.child_events:
        factory.ticket_events_written(written.child, written.child_events)


def ticket_summary(
    factory: FactoryRuntime,
    caller: FactoryCaller,
    *,
    needs: str | None = None,
    owner: OwnerSelection = None,
    query: str | None = None,
) -> dict[str, Any]:
    """How many tickets each of the project's stages holds, counted up to
    :data:`SUMMARY_STAGE_COUNT_MAX` each, with each stage's ``is_complete`` and
    ``outcome``. ``delivered`` totals the done end stages and ``cancelled`` the cancelled
    ones, so a ticket counts by the stage it's in now: one moved from a done stage to a
    cancelled one is no longer delivered."""
    require_level(caller, LEVEL_READ)
    stages = _stages(caller.project).stages
    selected = _board_filter(caller, needs, query)
    if owner is not None:
        _require_exact(factory, "owner")
    filtered = (
        _board_counts(factory, caller, selected, [owner])
        if selected.active or owner is not None
        else None
    )
    counts: dict[str, int] = (
        {}
        if filtered is not None
        else factory.tickets.stage_counts(
            caller.project.id, [stage.id for stage in stages], cap=SUMMARY_STAGE_COUNT_MAX
        )
    )
    rows: list[dict[str, Any]] = [
        {
            "id": stage.id,
            "name": stage.name,
            "is_complete": stage.is_complete,
            "outcome": stage.outcome,
            **(
                filtered[owner, stage.id]
                if filtered is not None
                else {
                    "count": min(counts[stage.id], SUMMARY_STAGE_COUNT_MAX),
                    "more": counts[stage.id] > SUMMARY_STAGE_COUNT_MAX,
                }
            ),
        }
        for stage in stages
    ]

    def total(outcome: str) -> dict[str, Any]:
        ended = [row for row in rows if row["outcome"] == outcome]
        return {
            "count": None
            if any(row["count"] is None for row in ended)
            else sum(row["count"] for row in ended),
            "more": any(row["more"] for row in ended),
            **(
                {"complete": all(row["complete"] for row in ended)} if filtered is not None else {}
            ),
        }

    return {"stages": rows, "delivered": total(DONE), "cancelled": total(CANCELLED)}


def _lane_cursor(field: str, value: str) -> str:
    encoded = base64.urlsafe_b64encode(value.encode()).decode().rstrip("=")
    return f"{_LANE_CURSOR_PREFIX}{field}.{encoded}"


def _lane_after(field: str, cursor: str | None) -> str | None:
    """The last lane value a lanes cursor carries, when it belongs to *field*.

    :raises OmnigentError: ``INVALID_INPUT`` for a malformed cursor or another group's.
    """
    if cursor is None:
        return None
    if not cursor.startswith(_LANE_CURSOR_PREFIX):
        raise _invalid("malformed cursor")
    group, _, encoded = cursor.removeprefix(_LANE_CURSOR_PREFIX).partition(".")
    if group != field:
        raise _invalid("This cursor belongs to a different group; start again from the first page")
    try:
        value = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)).decode()
    except ValueError as exc:
        raise _invalid("malformed cursor") from exc
    # Decoding skips stray characters, so only a cursor this listing issued is accepted.
    if _lane_cursor(field, value) != cursor:
        raise _invalid("malformed cursor")
    return value


def ticket_lanes(
    factory: FactoryRuntime, caller: FactoryCaller, field: str, *, after: str | None = None
) -> dict[str, Any]:
    """One page of the values the project's tickets hold for filter *field*: the board's
    lanes when it groups by owner or kind.

    Lists at most :data:`~omnigent.factory.ticket_store.FILTER_LANES_MAX` values in index
    order; past them ``next_cursor`` resumes the listing. The last page ends with the lane
    of tickets without a value: its ``value`` is empty, it is marked ``no_value``, and
    clients give it their own label, such as "No owner".

    :raises OmnigentError: ``CONFLICT`` for a field this database can't compare exactly.
    """
    require_level(caller, LEVEL_READ)
    _require_exact(factory, field)
    last = _lane_after(field, after)
    with _store_errors():
        found = factory.tickets.filter_lanes(caller.project.id, field, after=last)
    lanes: list[dict[str, Any]] = [{"value": value} for value in found.values]
    if field == "kind":
        rules = project_work_rules(factory_settings(caller.project.config))
        names = {kind.id: kind.name for kind in rules.kinds}
        lanes = [{**lane, "label": names.get(lane["value"], lane["value"])} for lane in lanes]
    if found.has_none:
        lanes.append({"value": FILTER_NULL, "no_value": True})
    next_cursor = _lane_cursor(field, found.values[-1]) if found.has_more else None
    return {"group": field, "lanes": lanes, "has_more": found.has_more, "next_cursor": next_cursor}


def ticket_counts(
    factory: FactoryRuntime,
    caller: FactoryCaller,
    field: str,
    values: Sequence[str],
    *,
    needs: str | None = None,
    owner: OwnerSelection = None,
    query: str | None = None,
) -> dict[str, Any]:
    """How many tickets each of *values* (lanes of filter *field*) holds in each of the
    project's stages, counted up to :data:`FILTER_COUNT_MAX` per cell; ``more`` marks a
    cell past it.

    :raises OmnigentError: ``CONFLICT`` for a field this database can't compare exactly.
    """
    require_level(caller, LEVEL_READ)
    _require_exact(factory, field)
    lanes = list(dict.fromkeys(values))
    if not 1 <= len(lanes) <= FILTER_COUNT_LANES_MAX:
        raise _invalid(f"Count between 1 and {FILTER_COUNT_LANES_MAX} lanes at once")
    if field == "kind":
        with _store_errors():
            for value in lanes:
                ticket_filter(kind=value)
            ticket_filter(owner=owner)
    stages = _stages(caller.project).stages
    selected = _board_filter(caller, needs, query)
    if selected.active or owner is not None:
        if owner is not None:
            _require_exact(factory, "owner")
        counted = _board_counts(factory, caller, selected, lanes, owner_filter=owner, field=field)
        return {
            "group": field,
            "lanes": [
                {
                    "value": value,
                    "stages": [{"id": stage.id, **counted[value, stage.id]} for stage in stages],
                }
                for value in lanes
            ],
        }
    with _store_errors():
        counts = factory.tickets.filter_counts(
            caller.project.id,
            field,
            lanes,
            [stage.id for stage in stages],
            cap=FILTER_COUNT_MAX,
        )
    return {
        "group": field,
        "lanes": [
            {
                "value": value,
                "stages": [
                    {
                        "id": stage.id,
                        "count": min(counts[value, stage.id], FILTER_COUNT_MAX),
                        "more": counts[value, stage.id] > FILTER_COUNT_MAX,
                    }
                    for stage in stages
                ],
            }
            for value in lanes
        ],
    }


def search_terms(query: str) -> list[str]:
    """The distinct case-folded words of *query*, at most :data:`SEARCH_TERMS_MAX`."""
    return list(dict.fromkeys(word.casefold() for word in query.split()))[:SEARCH_TERMS_MAX]


def search_snippet(text: str, term: str | re.Pattern[str]) -> str:
    """A one-line excerpt of *text* around the first *term*, clipped with ellipses."""
    flat = " ".join(text.split())
    if isinstance(term, str):
        at = flat.casefold().find(term)
    else:
        found = term.search(flat)
        at = found.start() if found else -1
    if at < 0 or len(flat) <= SEARCH_SNIPPET_CHARS:
        return flat[:SEARCH_SNIPPET_CHARS]
    end = min(len(flat), max(0, at - SEARCH_SNIPPET_CHARS // 3) + SEARCH_SNIPPET_CHARS)
    start = max(0, end - SEARCH_SNIPPET_CHARS)
    return ("…" if start else "") + flat[start:end] + ("…" if end < len(flat) else "")


def _match(ticket: Ticket, terms: list[str]) -> dict[str, str] | None:
    """Where the first term hits the title or description, when every term does."""
    title, description = ticket.title.casefold(), ticket.description.casefold()
    if not all(term in title or term in description for term in terms):
        return None
    if terms[0] in title:
        return {"field": "title", "snippet": ""}
    return {"field": "description", "snippet": search_snippet(ticket.description, terms[0])}


# "T-12", "T12" and "#12", in any case. A bare number such as "12" stays a word search.
_NUMBER_QUERY = re.compile(r"\s*(?:t-?|#)([1-9][0-9]{0,14})\s*", re.IGNORECASE)


def _number_query(query: str) -> int | None:
    """The ticket number *query* names on its own, or ``None`` for an ordinary search."""
    matched = _NUMBER_QUERY.fullmatch(query)
    return int(matched.group(1)) if matched else None


@functools.lru_cache(maxsize=64)
def _number_pattern(number: int) -> re.Pattern[str]:
    """Mentions of ticket *number* in any accepted form, but not of a longer number."""
    return re.compile(rf"(?<![0-9a-z])(?:t-?|#){number}(?![0-9])", re.IGNORECASE)


def _query_match(ticket: Ticket, terms: list[str], number: int | None) -> dict[str, str] | None:
    """Where a search hits *ticket*: by its own number, by a mention of that number,
    or, for an ordinary query, by every word in its title or description."""
    if number is None:
        return _match(ticket, terms)
    if ticket.number == number:
        return {"field": "number", "snippet": ""}
    pattern = _number_pattern(number)
    if pattern.search(ticket.title):
        return {"field": "title", "snippet": ""}
    if pattern.search(ticket.description) is None:
        return None
    return {"field": "description", "snippet": search_snippet(ticket.description, pattern)}


# Larger than any stored id, so a cursor at a ticket's second resumes before that ticket.
_TOP_ID = "f" * 32


def _named_first(
    named: tuple[Ticket, dict[str, str]] | None,
    scan: Callable[[int], tuple[list[tuple[Ticket, dict[str, str]]], str | None]],
    limit: int,
) -> tuple[list[tuple[Ticket, dict[str, str]]], str | None]:
    """*named* in the first of *limit* slots, then what *scan* finds. A one-ticket page
    holds only *named*, and its cursor resumes just before the first mention."""
    if named is None:
        return scan(limit)
    found, cursor = scan(max(1, limit - 1))
    if limit > 1:
        return [named, *found], cursor
    if not found:
        return [named], cursor
    return [named], f"{found[0][0].created_at}:{_TOP_ID}"


class _ScanStop(Exception):
    """Raised by a scan's *hit* to end the call before the ticket it was given."""


def _scan(
    factory: FactoryRuntime,
    caller: FactoryCaller,
    hit: Callable[[Ticket], _Hit | None],
    *,
    stage_id: str | None,
    after: str | None,
    limit: int,
) -> tuple[list[tuple[Ticket, _Hit]], str | None]:
    """Up to *limit* of the project's tickets, newest first, that *hit* finds something
    in, reading at most :data:`SCAN_MAX` of them; the cursor resumes after the last one
    read, or is ``None`` when none are left. *hit* may raise :class:`_ScanStop` to end
    the call before a ticket, which the cursor then resumes at."""
    found: list[tuple[Ticket, _Hit]] = []
    cursor, scanned, more = after, 0, True
    while more and scanned < SCAN_MAX and len(found) < limit:
        with _store_errors():
            page = factory.tickets.list_tickets(
                caller.project.id,
                stage_id=stage_id,
                after=cursor,
                limit=min(TICKET_PAGE_MAX, SCAN_MAX - scanned),
            )
        more = page.next_cursor is not None
        for index, ticket in enumerate(page.items):
            try:
                found_in = hit(ticket)
            except _ScanStop:
                return found, cursor
            scanned += 1
            cursor = ticket_cursor(ticket)
            if found_in is not None:
                found.append((ticket, found_in))
                if len(found) == limit:
                    more = more or index < len(page.items) - 1
                    break
    return found, cursor if more else None


def _finished_since(
    factory: FactoryRuntime,
    caller: FactoryCaller,
    since: int,
    *,
    stage_id: str | None,
    after: str | None,
    limit: int,
) -> dict[str, Any]:
    stages = _stages(caller.project)
    end_ids = {stage.id for stage in stages.end_stages}
    budget = _EventBudget(COMPLETED_SINCE_EVENT_BUDGET)

    def finished(ticket: Ticket) -> int | None:
        # A ticket that finished since then has changed since then, so the rest are skipped.
        if ticket.stage_id not in end_ids or ticket.updated_at < since:
            return None
        # A ticket that has begun always ends, so each call gets past at least one.
        if budget.left <= 0:
            raise _ScanStop
        return _completion(factory, ticket, stages, since=since, budget=budget)

    found, cursor = _scan(
        factory, caller, finished, stage_id=stage_id, after=after, limit=_page(limit)
    )
    roles = _roles_for(factory, caller.project, [ticket.labels for ticket, _ in found])
    return {
        "data": _escalated(
            factory,
            caller.project,
            [
                {**ticket_view(ticket, roles), "completed_at": finished_at}
                for ticket, finished_at in found
            ],
        ),
        "next_cursor": cursor,
    }


def _number_search(
    factory: FactoryRuntime,
    caller: FactoryCaller,
    number: int,
    *,
    stage_id: str | None,
    after: str | None,
    limit: int,
) -> tuple[list[tuple[Ticket, dict[str, str]]], str | None]:
    """The ticket numbered *number* first on the first page, read directly, then the
    newest tickets that mention that number. Its cursors carry a number-search mark."""
    mark = _number_mark(
        _board_mark(caller, _board_filter(caller, None, f"t-{number}"), "search", stage_id, None),
        number,
    )
    store_after, shown = _number_cursor(after, mark, None)
    named = None
    if after is None:
        with _store_errors():
            named = factory.tickets.get_ticket_by_number(caller.project.id, number)
        if named is not None and stage_id is not None and named.stage_id != stage_id:
            named = None
    found, cursor = _named_first(
        (named, {"field": "number", "snippet": ""}) if named is not None else None,
        lambda size: _scan(
            factory,
            caller,
            lambda ticket: (
                None if shown and ticket.number == number else _query_match(ticket, [], number)
            ),
            stage_id=stage_id,
            after=store_after,
            limit=size,
        ),
        limit,
    )
    return found, _number_next(cursor, mark, shown, found, number)


def search_tickets(
    factory: FactoryRuntime,
    caller: FactoryCaller,
    query: str,
    *,
    stage_id: str | None = None,
    after: str | None = None,
    limit: int = SEARCH_PAGE_DEFAULT,
    needs: str | None = None,
    owner: OwnerSelection = None,
) -> dict[str, Any]:
    """Tickets whose title or description holds every word of *query*, newest first.

    A query that names a ticket number ("T-12", "T12" or "#12") puts that ticket
    first, then the tickets that mention that exact number. One call reads at most
    :data:`SCAN_MAX` tickets; ``next_cursor`` resumes from the last one it read, so a
    long board is searched page by page.
    """
    require_level(caller, LEVEL_READ)
    selected = _board_filter(caller, needs, query)
    if needs is not None or owner is not None:
        return _board_listing(
            factory,
            caller,
            selected,
            stage_id=stage_id,
            owner=owner,
            after=after,
            limit=limit,
            mode="search",
        )
    terms = search_terms(query)
    if not terms:
        raise _invalid("Search for at least one word")
    number = _number_query(query)
    if number is None:
        found, cursor = _scan(
            factory,
            caller,
            lambda ticket: _match(ticket, terms),
            stage_id=stage_id,
            after=after,
            limit=_page(limit),
        )
    else:
        found, cursor = _number_search(
            factory, caller, number, stage_id=stage_id, after=after, limit=_page(limit)
        )
    roles = _roles_for(factory, caller.project, [ticket.labels for ticket, _ in found])
    return {
        "data": _escalated(
            factory,
            caller.project,
            [{**ticket_view(ticket, roles), "match": hit} for ticket, hit in found],
        ),
        "next_cursor": cursor,
    }
