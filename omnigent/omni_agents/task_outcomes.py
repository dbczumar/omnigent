"""Tell the chat that recorded a task how it ended: one plain line, once.

A task an Omni chat recorded carries the chat's id (``omni-via-chat``). When that task
reaches an end stage, or is flagged Stuck, the chat gets one line in its transcript: the
task is done, couldn't be finished, or is stuck, with its number and why (a repeat the chat
recorded by mistake is said to be closed as a duplicate instead). A sub-task that
fails or gets Stuck still tells the chat, naming the task it belongs to; a sub-task that's
done doesn't, so a big job gives one line, not a stream.

The line is a ``resource_event`` item written straight to the transcript, so it shows
without starting a turn and the agent never improvises it. Its id is derived from the
ticket and the transition, so a replay after a retry, a restart or a redeploy finds the
line already there and writes nothing.
"""

from __future__ import annotations

import hashlib
import logging
import re
import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from omnigent.entities.conversation import NewConversationItem, parse_item_data
from omnigent.factory.instructions import WRAPPER_TAGS, defuse_tags
from omnigent.factory.stages import CANCELLED, project_stages
from omnigent.factory.stall import HANDED_OFF_LABEL
from omnigent.factory.sub_tasks import CANCELLED_WITH_LABEL, STUCK_LABEL
from omnigent.factory.system_actors import TASK_PROGRESS_AGENT_ID
from omnigent.factory.ticket_workers import NO_WORKTREE_COMMENT
from omnigent.omni_agents.hand_off_link import (
    HAND_OFF_TASK_LABEL,
    is_sync_close,
    receives_hand_off,
    reference_of,
    sender_of,
)
from omnigent.omni_agents.hand_offs import (
    ASKED_BY_LABEL,
    DUPLICATE_MATCH_LABELS,
    HAND_OFF_CHAT_LABEL,
    HAND_OFF_THREAD_LABEL,
    STUCK_VIA_LABEL,
    URGENT_ASK_LABEL,
    hand_off_acknowledgement,
    hand_off_sent,
    open_hand_offs,
    same_chat_duplicate,
    sent_hand_offs,
)
from omnigent.omni_agents.progress_cards import (
    card_chats,
    creating_thread,
    done_card,
    done_event,
    persons_chat,
    shows_done_card,
    wake_saved,
)
from omnigent.omni_agents.wakes import is_agent_board
from omnigent.planes.project_records import TicketRef, factory_settings

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

    from omnigent.entities import Project
    from omnigent.factory.runtime import FactoryRuntime
    from omnigent.omni_agents.budget import Budget
    from omnigent.planes.api import TurnDeliveryRequest
    from omnigent.planes.project_records import Ticket, TicketEvent, TicketFamily
    from omnigent.stores.conversation_store import ConversationStore

_logger = logging.getLogger(__name__)

#: The ``event_type`` of the ``resource_event`` transcript item the web renders.
TASK_OUTCOME_EVENT_TYPE = "omni.task.outcome_notice"

Outcome = Literal["done", "cancelled", "stuck", "paused", "undelivered", "rerouted"]

#: The longest outcome text a line carries; the rest is left on the task.
_REASON_CHARS = 200
#: How far up a sub-task's parents to look for the chat that recorded its task.
_CHAT_ANCESTORS = 5
#: How many sub-tasks' outcomes stand in for a parent whose own update only counts them.
_SUB_TASK_OUTCOMES = 3
#: The count-only brief a task closed by its sub-tasks gets (``sub_tasks.done_brief`` and
#: its legacy wording): it says nothing about what was delivered.
_COUNT_BRIEF = re.compile(
    r"^done(:|\s+with\b).*\b(sub-tasks?|milestones?) finished\.?$", re.IGNORECASE
)
#: The update the board writes itself for a change with no comment (``tickets._summary``).
_BOARD_SUMMARY = re.compile(
    r"^(Moved to .+|Priority: .+|Updated the ticket|Linked (a pull request|pull requests))$"
)
#: The note the board's own Cancel writes; the line's verb already says it was cancelled.
_REQUESTER_CANCEL = re.compile(r"^canceled by its requester(?:\s*:\s*|\.?\s*$)", re.IGNORECASE)
#: A leading "Done" the line's own verb already says.
_DONE_PREFIX = re.compile(r"^done(?:\s*[:.!,-]\s*|\s*$)", re.IGNORECASE)


def outcome_line(
    reference: str,
    outcome: Outcome,
    reason: str = "",
    *,
    part_of: str | None = None,
    sub_tasks: int = 0,
) -> str:
    """The chat's line for a task *reference* that ended as *outcome*.

    *part_of* names the recorded task a sub-task belongs to. *reason* is the outcome text,
    trimmed to one line; an empty one leaves the line without a colon. *sub_tasks* counts
    the sub-tasks cancelled with a cancelled task.
    """
    subject = reference if part_of is None else f"{reference} (part of {part_of})"
    verb = {
        "done": "is done",
        "cancelled": "couldn't be finished",
        "stuck": "is stuck",
    }[outcome]
    if outcome == "cancelled" and sub_tasks:
        verb += f", with {sub_tasks} sub-task" + ("" if sub_tasks == 1 else "s")
    text = _one_line(reason)
    if not text:
        return f"{subject} {verb}."
    # A clipped reason already ends in its ellipsis; the task holds the rest.
    return f"{subject} {verb}: {text}" + ("" if text.endswith(_CLIP) else ".")


_CLIP = "…"


def moved_line(reference: str, agent: str, replacement: str | None = None) -> str:
    """The chat's line for a task *reference* cancelled for *agent* to do instead.

    With the *replacement* task when it was recorded first; a move recorded after the
    cancel has no task to name yet.
    """
    to = _one_line(agent)
    return (
        f"{reference} moved to {to} ({replacement})."
        if replacement
        else f"{reference} moved to {to}."
    )


def duplicate_line(reference: str, original: str) -> str:
    """The chat's line for a task *reference* cancelled as a repeat of its task *original*."""
    return f"{reference} was closed as a duplicate of {original}."


#: A markdown link; the line renders as plain text, so only its words are kept.
_MARKDOWN_LINK = re.compile(r"\[([^\[\]\n]+)\]\([^()\s]*\)")
#: Markdown marks the one-line text drops: code ticks, emphasis, and a line's heading,
#: list or quote marker. The full result keeps them and renders them.
_INLINE_MARKS = re.compile(r"`+|\*\*|__")
#: The same marks, except inline code, which a card's take renders as a file link.
_EMPHASIS_MARKS = re.compile(r"\*\*|__")
_LINE_MARKER = re.compile(r"^\s*(?:#{1,6}\s+|[-*+]\s+|\d+[.)]\s+|>\s*)", re.MULTILINE)
#: The longest full result a done line carries for the chat to expand.
_DETAIL_CHARS = 20_000
#: Who the board shows for a final update the server writes from the task's own result.
FINAL_UPDATE_ACTOR_NAME = "task-outcome"


def _flat(text: str, *, keep_code: bool = False) -> str:
    """*text* as plain words on one line, with any wrapper tag it carries defused.

    With *keep_code*, inline code keeps its backticks, so a card's take links the file it names.
    """
    marks = _EMPHASIS_MARKS if keep_code else _INLINE_MARKS
    plain = marks.sub("", _LINE_MARKER.sub("", _MARKDOWN_LINK.sub(r"\1", text)))
    return " ".join(defuse_tags(plain, WRAPPER_TAGS).split()).rstrip(" .")


def _one_line(text: str) -> str:
    """*text* on one line, with any wrapper tag it carries defused and no trailing stop."""
    flat = _flat(text)
    if len(flat) <= _REASON_CHARS:
        return flat
    return flat[: _REASON_CHARS - 1].rstrip(" .,;:") + _CLIP


def outcome_item_id(ticket_id: str, key: str) -> str:
    """The stable id of the chat line for *ticket_id*'s transition *key*."""
    seed = f"omni-task-outcome:{ticket_id}:{key}"
    return hashlib.sha256(seed.encode()).hexdigest()[:32]


def _label(ticket: Ticket, key: str) -> str | None:
    return next(
        (label.get("value") or None for label in ticket.labels if label.get("key") == key),
        None,
    )


def _since_reopened(events: Sequence[TicketEvent]) -> list[TicketEvent]:
    """*events*, newest first, back to the last move out of an end stage.

    What a task said before it was reopened belongs to its earlier completion.
    """
    kept: list[TicketEvent] = []
    for event in events:
        payload = event.payload
        if event.kind == "updated" and isinstance(payload.get("stage"), dict):
            previous = payload.get("previous_stage")
            if (
                isinstance(previous, dict)
                and previous.get("is_complete") is True
                and payload["stage"].get("is_complete") is False
            ):
                break
        kept.append(event)
    return kept


def _worktree_notice(text: str) -> bool:
    """Whether *text* is the server's note on where a worker started, posted as the worker.

    It says nothing about what was delivered. Matched on its opening words, which every
    wording shares and the board's cut latest update keeps.
    """
    return text.strip().startswith(NO_WORKTREE_COMMENT.split(":", 1)[0])


def _says_what_was_delivered(text: str) -> bool:
    """Whether *text* is a result, not a count, a board summary or delivery plumbing."""
    from omnigent.factory.tickets import names_a_session

    # A note naming a session is about delivery plumbing, for engineers.
    return (
        bool(text)
        and not _COUNT_BRIEF.match(text)
        and not _BOARD_SUMMARY.match(text)
        and not names_a_session(text)
    )


def final_update_text(
    factory: FactoryRuntime, project: Project, ticket: Ticket, *, agent_only: bool = False
) -> str:
    """The ticket's newest final update since it was last reopened that says what it delivered.

    Empty when it has none: its other notes may say what it was still waiting on. With
    *agent_only*, the server's own final update of the task (its full detail) doesn't count.
    """
    events = _since_reopened(
        factory.tickets.list_events(project.id, ticket.id, newest_first=True, limit=50).items
    )
    for event in events:
        text = str(event.payload.get("text") or "").strip()
        if (
            event.kind == "comment"
            and event.payload.get("final") is True
            and not (agent_only and event.payload.get("system_actor") == FINAL_UPDATE_ACTOR_NAME)
            and not _worktree_notice(text)
            and _says_what_was_delivered(text)
        ):
            return text
    return ""


def _own_update(
    factory: FactoryRuntime, project: Project, ticket: Ticket, *, full: bool = False
) -> str:
    """The ticket's last final update, else its latest update, else its newest comment.

    A move, an edit or a count of sub-tasks, as the board sums them up, says nothing about
    what was delivered, so none of those counts. With *full*, the latest update is the
    whole comment it was cut from.
    """
    events = [
        event
        for event in _since_reopened(
            factory.tickets.list_events(project.id, ticket.id, newest_first=True, limit=50).items
        )
        if not (event.kind == "comment" and _worktree_notice(str(event.payload.get("text") or "")))
    ]
    written = [
        str(event.payload["text"]).strip()
        for event in events
        if event.kind == "comment"
        and event.payload.get("text")
        and not event.payload.get("system_actor")
    ]
    # A worker's result is often its own note, for agents; one for people says it better.
    for_people = [
        str(event.payload["text"]).strip()
        for event in events
        if event.kind == "comment"
        and event.payload.get("text")
        and event.payload.get("audience") == "human"
        and not event.payload.get("system_actor")
    ]
    finals = [
        str(event.payload["text"]).strip()
        for event in events
        if event.kind == "comment"
        and event.payload.get("final") is True
        and event.payload.get("text")
    ]
    latest = (ticket.latest_update or "").strip()
    if _worktree_notice(latest):
        latest = ""
    if full and latest:
        # The board keeps only the start of a comment as the latest update.
        whole = next((text for text in written if text.startswith(latest)), None)
        if whole is not None:
            latest = whole
        elif (note := _note_under_close(events, latest)) is not None:
            latest = f"{latest}\n\n{note}"
    from omnigent.factory.tickets import names_a_session

    # A note naming a session is about delivery plumbing, for engineers: the result is
    # the newest note that isn't.
    for_people = [text for text in for_people if not names_a_session(text)]
    written = [text for text in written if not names_a_session(text)]
    for text in (*finals[:1], latest, *for_people[:1], *written[:1]):
        if _says_what_was_delivered(text):
            return text
    return ""


def _note_under_close(events: list[TicketEvent], latest: str) -> str | None:
    """The note an agent left the person, when *latest* is its sub-tasks' close of the task.

    That close only sums up what its sub-tasks said; what was delivered is the note.
    """
    from omnigent.omni_agents.task_briefs import MARKER_KEY, SYSTEM_ACTOR_NAME

    if _COUNT_BRIEF.match(latest) or _BOARD_SUMMARY.match(latest):
        return None
    close = next(
        (
            event
            for event in events
            if event.kind == "updated"
            and isinstance(event.payload.get("changes"), dict)
            and "stage_id" in event.payload["changes"]
        ),
        None,
    )
    marker = close.payload.get(MARKER_KEY) if close is not None else None
    if (
        close is None
        or close.payload.get("system_actor") != SYSTEM_ACTOR_NAME
        or not isinstance(marker, dict)
        or marker.get("closed") is not True
        or str(marker.get("said") or "").strip() != latest
    ):
        return None
    note = next(
        (
            str(event.payload["text"]).strip()
            for event in events
            if event.kind == "comment"
            and event.payload.get("text")
            and event.payload.get("audience") == "human"
            and not event.payload.get("system_actor")
            # An agent's, not the person's own words back.
            and event.actor.session_id is not None
        ),
        None,
    )
    return note if note and note not in latest else None


def task_result(
    factory: FactoryRuntime, project: Project, ticket: Ticket, outcome: Outcome
) -> str:
    """What *ticket* delivered, in full, for a report to whoever asked for it."""
    return _final_update(factory, project, ticket, outcome, full=True)


def _final_update(
    factory: FactoryRuntime,
    project: Project,
    ticket: Ticket,
    outcome: Outcome,
    *,
    full: bool = False,
) -> str:
    """What the task delivered, in its own words or, failing those, its sub-tasks'.

    A task with finished sub-tasks says what they delivered: its own final update if it wrote
    one, else their results. A comment or latest update it left while a part was still
    running describes only the parts done then. A cancelled task's reason is only ever its own.
    """
    if outcome != "done":
        text = _own_update(factory, project, ticket, full=full)
        return _DONE_PREFIX.sub("", _REQUESTER_CANCEL.sub("", text))
    finished = _finished_parts(factory, project, ticket)
    if full:
        # Show result keeps the agent's own note (see _note_under_close) and the server's
        # saved final update, so only the card take below changes.
        closed = _closed_by_parts_result(factory, project, ticket, finished) if finished else None
        text = closed or _own_update(factory, project, ticket, full=True)
        # "" means its parts closed it and were already read for what they delivered.
        if not text and finished and closed is None:
            text = delivered_text(factory, finished, full=True)
    elif finished:
        # The server writes the task's own final update from its parts (see _write_final_update),
        # so the agent's final is the one that wins; the card's take is one sentence per part.
        from omnigent.omni_agents.task_briefs import delivered_sentences

        text = final_update_text(factory, project, ticket, agent_only=True)
        if not text:
            text = delivered_sentences(factory, finished, keep_code=True) or delivered_text(
                factory, finished
            )
    else:
        text = _own_update(factory, project, ticket, full=False)
    stripped = _DONE_PREFIX.sub("", text)
    if full and stripped != text:
        # Whole, it's read on its own, so it starts a sentence where "Done:" was.
        stripped = stripped[:1].upper() + stripped[1:]
    return stripped or ticket.title


def _finished_parts(
    factory: FactoryRuntime, project: Project, ticket: Ticket
) -> list[tuple[Project, Ticket]]:
    """The sub-tasks of *ticket* that finished with a result, not cancelled.

    One on another board counts only when the task's readers may read it: one of its
    agent's own boards, or a specialist this board may still file on.
    """
    from omnigent.factory.sub_tasks import _internal
    from omnigent.omni_agents.filed_reports import _may_report

    family = factory.tickets.get_family(project.id, ticket.id)
    refs = family.children if family is not None else []
    boards: dict[str, Project | None] = {project.id: project}
    for ref in refs:
        if ref.project_id not in boards:
            other = factory.project(ref.project_id, refresh_gate=False)
            readable = (
                other is not None
                and project.user_id is not None
                and other.user_id == project.user_id
                and (_internal(project, other) or _may_report(factory, other, project))
            )
            boards[ref.project_id] = other if readable else None
    found: dict[str, dict[str, Ticket]] = {}
    for board_id, board in boards.items():
        ids = [ref.ticket_id for ref in refs if ref.project_id == board_id]
        if board is not None and ids:
            found[board_id] = factory.tickets.get_tickets(board_id, ids)
    finished: list[tuple[Project, Ticket]] = []
    for ref in refs:
        board = boards.get(ref.project_id)
        child = found.get(ref.project_id, {}).get(ref.ticket_id)
        if board is None or child is None:
            continue
        stage = project_stages(factory_settings(board.config)).get(child.stage_id)
        if stage is not None and stage.is_complete and stage.outcome != CANCELLED:
            finished.append((board, child))
    return finished


def _closed_by_parts_result(
    factory: FactoryRuntime,
    project: Project,
    ticket: Ticket,
    finished: list[tuple[Project, Ticket]],
) -> str | None:
    """The full result of a task its sub-tasks closed, or ``None`` when they didn't close it.

    ``""`` when they closed it and neither they nor its agent said what was delivered.

    That close's brief is clipped, so the result is what they delivered, in full, then the
    note its agent left the person. What it said while a part was out, it could only say
    it was waiting, so that doesn't count; for a part on another board, nothing said before
    the close does.
    """
    from omnigent.factory.tickets import names_a_session
    from omnigent.omni_agents.task_briefs import MARKER_KEY, SYSTEM_ACTOR_NAME

    events = _since_reopened(
        factory.tickets.list_events(project.id, ticket.id, newest_first=True, limit=50).items
    )
    close = next(
        (
            index
            for index, event in enumerate(events)
            if event.kind == "updated"
            and isinstance(event.payload.get("changes"), dict)
            and "stage_id" in event.payload["changes"]
        ),
        None,
    )
    marker = events[close].payload.get(MARKER_KEY) if close is not None else None
    if (
        close is None
        or events[close].payload.get("system_actor") != SYSTEM_ACTOR_NAME
        or not isinstance(marker, dict)
        or marker.get("closed") is not True
    ):
        return None
    elsewhere = any(board.id != project.id for board, _ in finished)
    # Between a part's placing and the close, its agent could only say it was waiting.
    placed = (
        len(events)
        if elsewhere
        else max(
            (
                index
                for index, event in enumerate(events)
                if _places(event, {child.id for _, child in finished})
            ),
            default=close,
        )
    )
    said = [
        event
        for index, event in enumerate(events)
        if (index < close or index > placed)
        and event.kind == "comment"
        and event.payload.get("text")
        and not event.payload.get("system_actor")
        and event.actor.session_id is not None
        and not _worktree_notice(str(event.payload["text"]))
        and not names_a_session(str(event.payload["text"]))
    ]
    final = next(
        (
            text
            for event in said
            if event.payload.get("final") is True
            and _says_what_was_delivered(text := str(event.payload["text"]).strip())
        ),
        None,
    )
    if final is not None:
        return final
    text = delivered_text(factory, finished, full=True)
    note = next(
        (
            str(event.payload["text"]).strip()
            for event in said
            if event.payload.get("audience") == "human"
        ),
        None,
    )
    if note and note not in text:
        text = f"{text}\n\n{note}" if text else note
    return text


def _places(event: TicketEvent, child_ids: set[str]) -> bool:
    """Whether *event* placed one of *child_ids* under its ticket."""
    changes = event.payload.get("changes")
    children = changes.get("children") if isinstance(changes, dict) else None
    return (
        event.kind == "updated"
        and isinstance(children, dict)
        and children.get("action") == "added"
        and children.get("ticket_id") in child_ids
    )


def delivered_text(
    factory: FactoryRuntime, finished: list[tuple[Project, Ticket]], *, full: bool = False
) -> str:
    """What the first few of these finished sub-tasks delivered, each in its own words.

    *finished* pairs each sub-task with its board. One that only counts its own sub-tasks,
    or says nothing, adds nothing.
    """
    parts: list[str] = []
    for project, child in finished:
        if full:
            # One its own sub-tasks closed gives theirs, not the clipped close.
            own = _final_update(factory, project, child, "done", full=True)
            own = "" if own == child.title else own
        else:
            own = _own_update(factory, project, child, full=False)
        part = _DONE_PREFIX.sub("", own.strip())
        # Whole, each part reads as written; a brief runs them into one line.
        part = part if full else part.rstrip(" .")
        if part:
            parts.append(part)
        if len(parts) == _SUB_TASK_OUTCOMES:
            break
    return ("\n\n" if full else "; ").join(parts)


def task_chat_or(factory: FactoryRuntime, project: Project, ticket_id: str, chat_id: str) -> str:
    """The chat about *ticket_id* of whoever owns *chat_id* once they've opened it, else *chat_id*.

    A task's lines go where its person talks with the agent about it.
    """
    from omnigent.server.omni_agents import OmniAgent, OmniAgentThreads
    from omnigent.server.routes._auth_helpers import get_session_owner_id

    store = factory.conversation_store
    agent = OmniAgent.from_project(project)
    if store is None or agent is None:
        return chat_id
    permissions = (
        getattr(factory, "permission_store", None)
        if getattr(factory, "authenticated", False)
        else None
    )
    try:
        owner = get_session_owner_id(chat_id, permissions) if permissions is not None else None
        if permissions is not None and owner is None:
            return chat_id
        return OmniAgentThreads(store, permissions).task_chat(owner, agent, ticket_id) or chat_id
    except Exception:
        _logger.warning("Couldn't look up the chat about task %s", ticket_id, exc_info=True)
        return chat_id


def _part_of_same_chat(factory: FactoryRuntime, project: Project, ticket: Ticket) -> str | None:
    """The reference of the recorded task above *ticket* that shares its chat, or None.

    The closing step of a task the chat recorded carries the chat's label too. Only the
    nearest labelled task above counts: a different chat there means it isn't part of it.
    """
    chat_id = _label(ticket, HAND_OFF_CHAT_LABEL)
    if not chat_id:
        return None
    current = ticket
    for _ in range(_CHAT_ANCESTORS):
        family = factory.tickets.get_family(project.id, current.id)
        parent = family.parent if family is not None else None
        if parent is None or parent.project_id != project.id:
            return None
        found = factory.tickets.get_ticket(project.id, parent.ticket_id)
        if found is None:
            return None
        if _label(found, HAND_OFF_CHAT_LABEL):
            if _label(found, HAND_OFF_CHAT_LABEL) != chat_id or found.number is None:
                return None
            return f"T-{found.number}"
        current = found
    return None


def _chat_for(
    factory: FactoryRuntime, project: Project, ticket: Ticket, *, direct_only: bool
) -> tuple[list[str], str | None] | None:
    """The chats that get *ticket*'s lines, and the recorded task's reference when it's a
    part of one.

    A sub-task's own label is read first, then each parent's, up to a few levels. With
    *direct_only*, only the ticket's own label counts.
    """
    current = ticket
    for _ in range(_CHAT_ANCESTORS):
        chat_id = _label(current, HAND_OFF_CHAT_LABEL)
        if chat_id:
            part_of = None if current.id == ticket.id else f"T-{current.number}"
            return card_chats(factory, project, current.id, chat_id), part_of
        if direct_only:
            return None
        family = factory.tickets.get_family(project.id, current.id)
        parent = family.parent if family is not None else None
        if parent is None or parent.project_id != project.id:
            return None
        found = factory.tickets.get_ticket(project.id, parent.ticket_id)
        if found is None:
            return None
        current = found
    return None


def _filed_chat(
    factory: FactoryRuntime, project: Project, ticket: Ticket
) -> tuple[list[str], None] | None:
    """The chat that filed a top-level task itself, when no chat recorded it.

    Its Done card goes there, as a recorded task's does, resolved as the task's cards are.
    """
    family = factory.tickets.get_family(project.id, ticket.id)
    if family is not None and family.parent is not None:
        return None
    chat_id = creating_thread(factory, project, ticket)
    return (card_chats(factory, project, ticket.id, chat_id), None) if chat_id else None


def post_outcome(factory: FactoryRuntime, project: Project, event: TicketEvent) -> None:
    """Write the chat's line for *event*, if it ends or sticks a task a chat recorded.

    Runs for every ticket event as it's planned, so it sees moves by any actor. A failure
    is logged and not retried: the digest and the failure watch still see the event.
    """
    try:
        _post_outcome(factory, project, event)
    except Exception:
        _logger.warning("Could not tell a chat how its task ended", exc_info=True)


def _post_outcome(factory: FactoryRuntime, project: Project, event: TicketEvent) -> None:
    rewrite: TicketEvent | None = None
    if event.kind == "comment" and isinstance(event.payload.get(REPLACES_KEY), str):
        # The agent's own final update took the place of the copy: the chat's Done follows it.
        close = _close_before(factory, project, event)
        if close is None:
            return
        rewrite, event = event, close
    if event.kind != "updated" or not is_agent_board(project):
        return
    changes = event.payload.get("changes")
    stage_id = changes.get("stage_id") if isinstance(changes, dict) else None
    ticket = factory.tickets.get_ticket(project.id, event.ticket_id)
    if ticket is None or ticket.number is None:
        return
    stages = project_stages(factory_settings(project.config))
    stage = stages.get(stage_id) if isinstance(stage_id, str) else None
    if stage is not None and stage.is_complete:
        if is_sync_close(event):
            # The chat's ticket closed with its receiver: the receiver's own line says how.
            return
        outcome: Outcome = "cancelled" if stage.outcome == CANCELLED else "done"
        if rewrite is not None and outcome != "done":
            return
        if outcome == "cancelled" and _cancelled_with_its_task(factory, project, ticket):
            # Its task's own line counts it.
            return
        detail = _final_update(factory, project, ticket, outcome, full=True)
        if outcome == "done" and ticket.stage_id == stage_id:
            try:
                _write_final_update(factory, project, ticket, event, detail)
            except Exception:
                # The chat still hears how the task ended.
                _logger.warning("Could not write a task's final update", exc_info=True)
        # A sub-task that's done is part of a recorded task's stream: it posts nothing.
        chat = _chat_for(factory, project, ticket, direct_only=outcome == "done")
        if chat is None and outcome == "done":
            chat = _filed_chat(factory, project, ticket)
        if chat is None:
            return
        if outcome == "done" and _part_of_same_chat(factory, project, ticket) is not None:
            # A closing step in its task's chat posts nothing: the task's own Done says how it
            # ended.
            return
        reason = _final_update(factory, project, ticket, outcome)
        key = event.id if rewrite is None else rewrite.id
    elif _label(ticket, STUCK_LABEL) is not None:
        # Read from the ticket, not the edit: the failure watch's flag records no label change.
        _post_stuck(factory, project, ticket)
        return
    else:
        return
    chat_ids, part_of = chat
    chat_id = chat_ids[0]
    original = (
        same_chat_duplicate(
            factory,
            project,
            title=ticket.title,
            chat_id=chat_id,
            at=ticket.created_at,
            labels={key: _label(ticket, key) for key in DUPLICATE_MATCH_LABELS},
            exclude_id=ticket.id,
        )
        if outcome == "cancelled" and part_of is None
        else None
    )
    closing = (
        [_name_key(words) for words in _closing_comments(factory, project, ticket, chat_id)]
        if outcome == "cancelled" and part_of is None and original is None
        else []
    )
    said = " ".join(closing)
    replacement = (
        _replacement(factory, project, ticket, said, chat_id, event.created_at) if said else None
    )
    # The chat often closes the task first and hands it on after: then its words alone say
    # where it went.
    moved_to_agent = (
        replacement[1]
        if replacement is not None
        else _named_move(factory, project, ticket, closing[0] if closing else "")
    )
    # A task's Done reaches every chat that holds it: its own chat and the one that recorded
    # it. A part's Done and any other line stay in the chat the task is in.
    targets = chat_ids if outcome == "done" and part_of is None else chat_ids[:1]
    item_id = outcome_item_id(ticket.id, key)
    if rewrite is not None and moved_to_agent is not None:
        return
    if moved_to_agent is not None:
        # A move, not a failure, in the chat that made it. The asker still hears as
        # before: the replacement may answer another asker, or none.
        for target in targets:
            _write_line(
                factory,
                project,
                target,
                ticket,
                moved_line(
                    f"T-{ticket.number}",
                    moved_to_agent,
                    f"T-{replacement[0].number}" if replacement is not None else None,
                ),
                item_id,
                outcome="rerouted",
            )
    elif original is not None:
        # Closing a repeat of a task the chat still has, open or done, isn't a failure.
        # The kept task has the same asker, so the asker hears from that one.
        for target in targets:
            _write_line(
                factory,
                project,
                target,
                ticket,
                duplicate_line(f"T-{ticket.number}", f"T-{original.number}"),
                item_id,
                outcome=outcome,
            )
        return
    else:
        text = outcome_line(
            f"T-{ticket.number}",
            outcome,
            reason,
            part_of=part_of,
            sub_tasks=_cancelled_with(factory, project, ticket) if outcome == "cancelled" else 0,
        )
        # The task's last completion is its Done card, in place of a progress card.
        card = (
            done_card(factory, project, chat_ids, ticket, reason)
            if outcome == "done" and part_of is None
            else None
        )
        for target in targets:
            # One chat's failed write doesn't keep the other chats from hearing the line.
            try:
                _write_line(
                    factory,
                    project,
                    target,
                    ticket,
                    text,
                    item_id,
                    outcome=outcome,
                    detail=detail,
                    card=card,
                    rewrites=rewrite is not None,
                )
            except Exception:
                _logger.warning("Could not write a task's line to a chat", exc_info=True)
    if part_of is None:
        # The first finish keeps its old key, so replays of it dedupe. A finish after a reopen
        # is news, so it gets its own line.
        asked_key = f"asked:{ticket.id}"
        if outcome == "done" and _refinished(factory, project, ticket, event):
            asked_key = f"asked:{ticket.id}:{event.id}"
        _post_to_asker(
            factory,
            project,
            ticket,
            chat_id,
            outcome,
            reason,
            asked_key,
            detail=detail,
        )


#: Newest events read for the words a cancelled task closed with.
_CLOSING_EVENTS = 10


def _closing_comments(
    factory: FactoryRuntime, project: Project, ticket: Ticket, chat_id: str
) -> list[str]:
    """What *chat_id* itself wrote on *ticket* since it was last reopened, newest first.

    Only the chat's own words say where it moved the task: a worker's or a person's
    comment naming another task may be about anything. The latest update is left out:
    on a plain cancel it is the board's own "Moved to …" summary.
    """
    events = factory.tickets.list_events(
        project.id, ticket.id, newest_first=True, limit=_CLOSING_EVENTS
    ).items
    return [
        str(event.payload.get("text") or "")
        for event in _since_reopened(events)
        if event.kind == "comment"
        and event.actor.session_id == chat_id
        and not event.payload.get("system_actor")
    ]


def _names(text: str, words: str) -> bool:
    """Whether *text* holds *words* whole, not inside a longer word."""
    return re.search(rf"(?<!\w){re.escape(words)}(?!\w)", text) is not None


#: Pages of the board's newest tickets read for a cancelled task's replacement.
_REPLACEMENT_PAGES = 2


def _moves_to(said: str, name: str) -> bool:
    """Whether a closing comment *said* gives the task to *name*: moved to it, or it does
    the work instead. Bare "instead" or "moving on" may be about anything."""
    to = re.escape(name)
    return (
        re.search(
            r"\b(mov(e|ed|ing)|re-?assign(ed|ing)?|re-?rout(e|ed|ing)|switch(ed|ing)?"
            r"|pass(ed|ing)?|g(ave|iven|oing|oes)|hand(ed|ing)?( it| this)?( off| over| on)?)"
            rf"( it| this)?( over| off| on)? to (the )?{to}(?!\w)",
            said,
        )
        is not None
        or re.search(rf"(?<!\w){to} (will|is going to|should|can) [^.;!?]*\binstead\b", said)
        is not None
    )


def _named_move(
    factory: FactoryRuntime, project: Project, ticket: Ticket, closing: str
) -> str | None:
    """The other agent the chat's own *closing* comment says it moved the cancelled
    *ticket* to: the one agent of the owner's it names, named as where the work went.
    Naming an agent alone may say why the task ended, not where it went.
    """
    store = factory.project_store
    if not closing or store is None:
        return None
    named = {
        _name_key(board.name): board.name
        for board in store.list(user_id=project.user_id)
        if is_agent_board(board)
        and board.id != project.id
        and _names(closing, _name_key(board.name))
    }
    # "Helper" inside a named "Docs Helper" isn't named itself.
    named = {
        key: name
        for key, name in named.items()
        if not any(key != other and _names(other, key) for other in named)
    }
    # The agent it's moving from may be named too: "instead of Notes Helper".
    was = _name_key(_label(ticket, HANDED_OFF_LABEL) or "")
    named.pop(was, None)
    if len(named) != 1:
        return None
    key, name = next(iter(named.items()))
    return name if _moves_to(closing, key) else None


def _replacement(
    factory: FactoryRuntime,
    project: Project,
    ticket: Ticket,
    said: str,
    chat_id: str,
    cancelled_at: int,
) -> tuple[Ticket, str] | None:
    """The task *chat_id* recorded for another agent in place of the cancelled *ticket*.

    Recorded after *ticket* and before its cancel, not cancelled itself, and named by the
    chat's own closing words *said*, by its agent or its reference: a later hand-off alone
    may be other work. The newest such, with its agent's name.
    """
    was = _name_key(_label(ticket, HANDED_OFF_LABEL) or "")
    stages = project_stages(factory_settings(project.config))
    after: str | None = f"{cancelled_at + 1}:{'0' * 32}"
    for _ in range(_REPLACEMENT_PAGES):
        page = factory.tickets.list_tickets(project.id, after=after)
        for other in page.items:
            if other.created_at < ticket.created_at:
                return None
            agent = _label(other, HANDED_OFF_LABEL)
            stage = stages.get(other.stage_id)
            if (
                other.id == ticket.id
                # Numbered in order, so one recorded in the same second before it isn't later.
                or other.number is None
                or ticket.number is None
                or other.number < ticket.number
                or not agent
                or _name_key(agent) == was
                or _label(other, HAND_OFF_CHAT_LABEL) != chat_id
                or (stage is not None and stage.outcome == CANCELLED)
            ):
                continue
            if _names(said, _name_key(agent)) or _names(said, f"t-{other.number}"):
                return other, agent
        after = page.next_cursor
        if not after:
            return None
    return None


def _has_final_update(factory: FactoryRuntime, project: Project, ticket: Ticket) -> bool:
    """Whether a final update was posted since *ticket* last reached an end stage.

    Read as the board's own Final update reads it: newest first, back to the move in.
    """
    events = factory.tickets.list_events(project.id, ticket.id, newest_first=True, limit=50).items
    for event in events:
        payload = event.payload
        if event.kind == "comment" and payload.get("final") is True:
            return True
        if event.kind == "updated" and isinstance(payload.get("stage"), dict):
            previous = payload.get("previous_stage")
            if payload["stage"].get("is_complete") is False or (
                isinstance(previous, dict) and previous.get("is_complete") is False
            ):
                return False
    return False


def _close_before(
    factory: FactoryRuntime, project: Project, event: TicketEvent
) -> TicketEvent | None:
    """The move into an end stage that *event*, written since, followed."""
    earlier = factory.tickets.list_events(
        project.id, event.ticket_id, newest_first=True, before_position=event.position, limit=50
    ).items
    for moved in earlier:
        if moved.kind == "updated" and isinstance(moved.payload.get("stage"), dict):
            return moved if moved.payload["stage"].get("is_complete") is True else None
    return None


#: The payload key of an agent's final update that takes the place of the server's copy.
REPLACES_KEY = "replaces"


def final_copy_to_replace(factory: FactoryRuntime, project_id: str, ticket_id: str) -> str | None:
    """The id of the server's copy of the task's result that an agent's final update now
    takes the place of, or ``None``.

    Only this completion's copy counts, and only while it's the newest final update: one
    written after it, by an agent or a person, stands as it is.
    """
    events = factory.tickets.list_events(project_id, ticket_id, newest_first=True, limit=50).items
    for event in events:
        payload = event.payload
        if event.kind == "comment" and payload.get("final") is True:
            return event.id if payload.get("system_actor") == FINAL_UPDATE_ACTOR_NAME else None
        if event.kind == "updated" and isinstance(payload.get("stage"), dict):
            # The copy is written after the close, so this completion has none.
            return None
    return None


def replaced_copies(
    factory: FactoryRuntime, project_id: str, events: Sequence[TicketEvent]
) -> set[str]:
    """Which of *events* are the server's copies of a result that a later final replaced.

    A person sees one final update: the agent's, in the copy's place.
    """
    copies = [
        event
        for event in events
        if event.kind == "comment"
        and event.payload.get("final") is True
        and event.payload.get("system_actor") == FINAL_UPDATE_ACTOR_NAME
    ]
    replaced: set[str] = set()
    for copy in copies:
        later = factory.tickets.list_events(
            project_id, copy.ticket_id, since_position=copy.position, limit=50
        ).items
        if any(event.payload.get(REPLACES_KEY) == copy.id for event in later):
            replaced.add(copy.id)
    return replaced


def _write_final_update(
    factory: FactoryRuntime, project: Project, ticket: Ticket, event: TicketEvent, text: str
) -> None:
    """Post the task's own full result as its final update, when its finisher left none.

    A worker often closes a task with an ordinary comment, which leaves the task's Final
    update empty. Written once per completion, as an activity entry that wakes no one.
    """
    from omnigent.factory.tickets import COMMENT_MAX_CHARS
    from omnigent.planes.project_records import NOTIFICATION_SKIPPED, EventActor

    if not text.strip() or text == ticket.title:
        return
    later = factory.tickets.list_events(
        project.id, ticket.id, since_position=event.position, limit=50
    ).items
    if any(e.kind == "updated" and "stage" in e.payload for e in later):
        # Moved again since: this completion is over, and a final now would join the next.
        return
    if _has_final_update(factory, project, ticket):
        return
    text = text[:COMMENT_MAX_CHARS]
    factory.tickets.append_event(
        project.id,
        ticket.id,
        kind="comment",
        payload={
            "text": text,
            "audience": "human",
            "final": True,
            "system_actor": FINAL_UPDATE_ACTOR_NAME,
        },
        actor=EventActor(user_id=project.user_id, agent_id=TASK_PROGRESS_AGENT_ID),
        notification_state=NOTIFICATION_SKIPPED,
        event_id=uuid.uuid5(uuid.NAMESPACE_URL, f"omnigent:task-final:{event.id}").hex,
    )
    factory.ticket_activity_hinted(project.id, (ticket.id,))


def _cancelled_with_its_task(factory: FactoryRuntime, project: Project, ticket: Ticket) -> bool:
    """Whether *ticket* was cancelled with its still-cancelled task and has no chat of its own.

    A sub-task handed off from a chat still tells that chat.
    """
    task_id = _label(ticket, CANCELLED_WITH_LABEL)
    if not task_id or _label(ticket, HAND_OFF_CHAT_LABEL):
        return False
    # The task may be on another of the agent's boards than this sub-task.
    family = factory.tickets.get_family(project.id, ticket.id)
    parent = family.parent if family is not None else None
    if parent is None or parent.ticket_id != task_id:
        return False
    task = factory.tickets.get_ticket(parent.project_id, task_id)
    stage_id = task.stage_id if task is not None else None
    stage = project_stages(factory_settings(project.config)).get(stage_id) if stage_id else None
    return stage is not None and stage.outcome == CANCELLED


def _cancelled_with(factory: FactoryRuntime, project: Project, ticket: Ticket) -> int:
    """How many of *ticket*'s sub-tasks, on any board, were cancelled because it was."""
    family = factory.tickets.get_family(project.id, ticket.id)
    by_board: dict[str, list[str]] = {}
    for child in family.children if family is not None else []:
        by_board.setdefault(child.project_id, []).append(child.ticket_id)
    return sum(
        1
        for board, ids in by_board.items()
        for child in factory.tickets.get_tickets(board, ids).values()
        if _label(child, CANCELLED_WITH_LABEL) == ticket.id
    )


def _post_to_asker(
    factory: FactoryRuntime,
    project: Project,
    ticket: Ticket,
    thread_id: str,
    outcome: Outcome,
    reason: str,
    key: str,
    *,
    detail: str = "",
) -> None:
    """Also tell the chat that handed this task over, under its own task's number, once.

    That chat hears it from the server, not only from the agent remembering to report
    back. The label is writable from the board, so the line only goes to a chat whose
    open task the server sent into the thread that recorded this one.
    """
    store = factory.conversation_store
    asker_id = _label(ticket, ASKED_BY_LABEL)
    if store is None or asker_id is None:
        return
    asker = store.get_conversation(asker_id)
    if asker is None or not asker.project_id:
        return
    handed = _handed_over(factory, store, asker, project.id, thread_id, ticket)
    if handed is None:
        return
    board = factory.project(asker.project_id, refresh_gate=False)
    if board is None:
        return
    if outcome == "done" and shows_done_card(store, asker.id, handed.id):
        # The chat closed its task itself, and that Done card already says so.
        return
    # The chat's task reads as done by the agent that did it, on its card rather than a
    # second line about the same result.
    card = (
        done_card(
            factory,
            board,
            [asker.id],
            handed,
            reason,
            # The name the chat was shown at hand-off, which a rename since doesn't change.
            doer=_label(handed, HANDED_OFF_LABEL) or project.name,
        )
        if outcome == "done"
        else None
    )
    _write_line(
        factory,
        board,
        asker.id,
        handed,
        outcome_line(f"T-{handed.number}", outcome, reason),
        outcome_item_id(handed.id, key),
        outcome=outcome,
        detail=detail,
        card=card,
    )


def finish_wakes(
    factory: FactoryRuntime, project_id: str, ticket_id: str, workspace_id: int
) -> list[tuple[str, TurnDeliveryRequest]]:
    """Wake the chat that asked for *ticket_id* when it finishes again after a reopen.

    A first finish reaches that chat as its Done card, and starts no turn. A finish after a
    reopen comes after the chat's agent may have told the person it was still pending, and
    its transcript never shows the line, so the agent is woken with the line as a fact.
    """
    try:
        return _finish_wakes(factory, project_id, ticket_id, workspace_id)
    except Exception:
        # The finish and its card stand either way.
        _logger.warning("Could not tell a chat its task finished again", exc_info=True)
        return []


def _finish_wakes(
    factory: FactoryRuntime, project_id: str, ticket_id: str, workspace_id: int
) -> list[tuple[str, TurnDeliveryRequest]]:
    from omnigent.db.utils import now_epoch

    store = factory.conversation_store
    project = factory.project(project_id, refresh_gate=False)
    if store is None or project is None or not is_agent_board(project):
        return []
    task = factory.tickets.get_ticket(project.id, ticket_id)
    if task is None or task.number is None:
        return []
    thread_id = _label(task, HAND_OFF_CHAT_LABEL)
    asker_id = _label(task, ASKED_BY_LABEL)
    if not thread_id or not asker_id:
        return []
    closing = done_event(factory, project, task)
    if closing is None or closing.created_at < now_epoch() - _WAKE_FRESH_S:
        # An old finish is what the chat already had, whenever a later write reaches it.
        return []
    if not _refinished(factory, project, task, closing):
        return []
    asker = store.get_conversation(asker_id)
    if asker is None or not asker.project_id:
        return []
    handed = _handed_over(factory, store, asker, project.id, thread_id, task)
    board = factory.project(asker.project_id, refresh_gate=False)
    if handed is None or handed.number is None or board is None:
        return []
    # The chat closed its own task, and its Done card already says so.
    if shows_done_card(store, asker.id, handed.id):
        return []
    stable_id = outcome_item_id(handed.id, f"asked-wake:{task.id}:{closing.id}")
    if wake_saved(factory, asker.id, stable_id):
        return []
    line = outcome_line(
        f"T-{handed.number}", "done", _final_update(factory, project, task, "done")
    )
    return [(asker.id, _finish_wake(workspace_id, board, stable_id, line))]


#: How recent a finish after a reopen must be to wake its asker: a write reaching an old one
#: after a restart mustn't.
_WAKE_FRESH_S = 600
#: Pages of a task's events read back for a reopen and a finish before it.
_EVENT_PAGES = 20


def _newest_events(
    factory: FactoryRuntime, project_id: str, ticket_id: str
) -> Iterator[TicketEvent]:
    after: str | None = None
    for _ in range(_EVENT_PAGES):
        page = factory.tickets.list_events(
            project_id, ticket_id, newest_first=True, limit=50, after=after
        )
        yield from page.items
        after = page.next_cursor
        if after is None:
            return


def _is_reopen(event: TicketEvent) -> bool:
    """A move out of an end stage; a migration off a removed stage is not a reopen."""
    stage = event.payload.get("stage")
    previous = event.payload.get("previous_stage")
    return (
        event.kind == "updated"
        and isinstance(stage, dict)
        and isinstance(previous, dict)
        and previous.get("is_complete") is True
        and stage.get("is_complete") is False
        and event.payload.get("reason") != "stage_removed"
    )


def _is_finish(event: TicketEvent) -> bool:
    stage = event.payload.get("stage")
    return (
        event.kind == "updated"
        and isinstance(stage, dict)
        and stage.get("is_complete") is True
        and event.payload.get("reason") != "stage_removed"
    )


def _refinished(
    factory: FactoryRuntime, project: Project, ticket: Ticket, closing: TicketEvent
) -> bool:
    """Whether *closing* finishes *ticket* again: a reopen came before it, after an earlier finish.

    Reads back past the newest pages until it has both, so a long history doesn't hide one.
    """
    passed = reopened = False
    for event in _newest_events(factory, project.id, ticket.id):
        if not passed:
            passed = event.id == closing.id
            continue
        if not reopened:
            reopened = _is_reopen(event)
            continue
        if _is_finish(event):
            return True
    return False


def _finish_wake(
    workspace_id: int, project: Project, stable_id: str, line: str
) -> TurnDeliveryRequest:
    """The turn that tells the chat's agent the *line* it was just shown, as a fact."""
    from omnigent.entities.conversation import FAILURE_WATCH_ORIGIN
    from omnigent.omni_agents.failure_watch import watch_notice_header
    from omnigent.planes.api import TurnDeliveryRequest
    from omnigent.stores.conversation_store import PROJECT_IDENTITY_LABEL_KEY
    from omnigent.util.session_lifecycle import CLOSED_LABEL_KEY

    text = (
        f"{watch_notice_header('Task finished')}\n"
        f'The chat now shows the person: "{line}" The task finished again after it was '
        "reopened, so anything you told the person about it is out of date. If they are "
        "waiting on it, say so in one line; otherwise write nothing."
    )
    return TurnDeliveryRequest(
        workspace_id=workspace_id,
        project_id=project.id,
        user_id=project.user_id,
        stable_id=stable_id,
        text=text,
        automatic=FAILURE_WATCH_ORIGIN,
        label_keys=(PROJECT_IDENTITY_LABEL_KEY, CLOSED_LABEL_KEY),
    )


def _handed_over(
    factory: FactoryRuntime,
    store: ConversationStore,
    asker: Any,
    agent_project_id: str,
    thread_id: str,
    ticket: Ticket,
) -> Ticket | None:
    """The asking chat's task that *ticket*, recorded in *thread_id*, answers.

    Every hand-off from that chat to the agent shares the one thread, so it's the one
    whose acknowledgement named *ticket*, open or closed (a task closed by the link's sync
    still answers). Failing that, the only open one sent before *ticket* was filed.
    """
    linked = sender_of(factory, ticket)
    if (
        linked is not None
        and _label(linked, HAND_OFF_CHAT_LABEL) == asker.id
        and _label(linked, HAND_OFF_THREAD_LABEL) == thread_id
    ):
        return linked
    sent = [
        handed
        for handed in sent_hand_offs(factory, asker, agent_project_id)
        if handed.number is not None
        and _label(handed, HAND_OFF_THREAD_LABEL) == thread_id
        and handed.created_at <= ticket.created_at
    ]
    reference = f"T-{ticket.number}"
    for handed in sent:
        named = hand_off_acknowledgement(
            store,
            asker.id,
            thread_id,
            handed.id,
            handed.created_at,
            handed.number,
        )
        if named == reference:
            return handed
    open_ids = {handed.id for handed in open_hand_offs(factory, asker, agent_project_id)}
    candidates = [handed for handed in sent if handed.id in open_ids]
    return candidates[0] if len(candidates) == 1 else None


def paused_line(subject: str, agent: str, limit_micros: int | None) -> str:
    """The chat's line for a task *subject* that *agent*'s monthly spend limit holds back.

    *limit_micros* is ``None`` for a person who can't change the limit: they aren't shown
    it, and a Manager raises it.
    """
    if limit_micros is None:
        return (
            f"{subject} is paused: {agent} reached its monthly spend limit. "
            "A Manager can raise the limit, or it waits until next month."
        )
    return (
        f"{subject} is paused: {agent} reached its {_dollars(limit_micros)} monthly limit. "
        "Raise the limit, or it waits until next month."
    )


def _dollars(micros: int) -> str:
    whole, cents = divmod(round(micros / 10_000), 100)
    return f"${whole:,}" if cents == 0 else f"${whole:,}.{cents:02d}"


def post_paused(
    factory: FactoryRuntime, project: Project, ticket: Ticket, *, agent: Project, budget: Budget
) -> None:
    """Tell the chat that recorded *ticket* that *agent*'s spend limit holds it, once.

    *agent* is the board whose limit it reached: *project* itself for the agent's own
    work, or the agent a task was handed to. The line is kept once per month and limit,
    so a raised limit that's reached again says so again.
    """
    from omnigent.omni_agents.automations import can_manage_agent

    if ticket.number is None:
        return
    chat = _chat_for(factory, project, ticket, direct_only=False)
    if chat is None:
        return
    chat_ids, part_of = chat
    chat_id = chat_ids[0]
    subject = f"T-{ticket.number}" if part_of is None else f"T-{ticket.number} (part of {part_of})"
    # A recorded task is requested by the person whose chat recorded it. A failed read
    # leaves the amount out, so it's never shown to someone who may not see it.
    try:
        shown = can_manage_agent(factory, agent, ticket.requested_by)
    except Exception:
        _logger.warning("Couldn't read a requester's level on an agent", exc_info=True)
        shown = False
    _write_line(
        factory,
        project,
        chat_id,
        ticket,
        paused_line(subject, agent.name, budget.limit_micros if shown else None),
        outcome_item_id(ticket.id, f"paused:{budget.key}"),
        outcome="paused",
    )


def _write_line(
    factory: FactoryRuntime,
    project: Project,
    chat_id: str,
    ticket: Ticket,
    text: str,
    stable_id: str,
    *,
    outcome: Outcome,
    detail: str = "",
    card: dict[str, Any] | None = None,
    rewrites: bool = False,
) -> bool:
    """Write the line once; whether this call wrote it.

    :param rewrites: The line is the task's Done again, in the words of the final update
        that replaced the copy: the chat shows it in the earlier Done's place.
    """
    from omnigent.runtime import session_stream

    store = factory.conversation_store
    if store is None:
        return False
    chat = store.get_conversation(chat_id)
    # The label is writable from the board, so only a chat in this project can take a line.
    if chat is None or chat.project_id != project.id:
        return False
    item_data: dict[str, Any] = {
        "event_type": TASK_OUTCOME_EVENT_TYPE,
        "resource_id": ticket.id,
        "resource_type": "ticket",
        "resource": {"text": text, "outcome": outcome},
    }
    full = defuse_tags(detail, WRAPPER_TAGS).strip()[:_DETAIL_CHARS]
    if full and _flat(full) != _flat(text.split(": ", 1)[-1]):
        # The whole result, markdown and all, for the chat to expand under the line.
        item_data["resource"]["detail"] = full
    if card is not None:
        # The time the card's header shows, as a progress card's is stamped when written.
        item_data["resource"]["card"] = {**card, "posted_at": int(time.time())}
    if rewrites:
        item_data["resource"]["rewrites"] = True
    persisted = store.append(
        chat_id,
        [
            NewConversationItem(
                type="resource_event",
                response_id=f"task_outcome_{stable_id}",
                data=parse_item_data("resource_event", item_data),
                stable_id=stable_id,
            )
        ],
    )
    # An append that finds the line already written returns it marked deduplicated.
    if not persisted or persisted[0].deduplicated:
        return False
    session_stream.publish(
        chat_id,
        {
            "type": "response.output_item.done",
            "item": {
                "id": persisted[0].id,
                "type": "resource_event",
                "response_id": persisted[0].response_id,
                "created_at": persisted[0].created_at,
                **item_data,
            },
        },
    )
    return True


def post_stuck(factory: FactoryRuntime, project: Project, ticket_id: str) -> None:
    """Write the stuck line for a task the failure watch just flagged, if a chat recorded it.

    The watch writes it before its note to the chat, which leaves the stall to this line;
    the same line from the flag's ticket event then adds nothing.
    """
    try:
        if not is_agent_board(project):
            return
        ticket = factory.tickets.get_ticket(project.id, ticket_id)
        if ticket is not None and ticket.number is not None:
            _post_stuck(factory, project, ticket)
    except Exception:
        _logger.warning("Could not tell a chat its task is stuck", exc_info=True)


def _post_stuck(factory: FactoryRuntime, project: Project, ticket: Ticket) -> None:
    stuck = _label(ticket, STUCK_LABEL)
    via = _label(ticket, STUCK_VIA_LABEL)
    if via is not None and via.startswith(f"{project.id}:"):
        # A sub-task on the same board flagged it: that one's line already told this chat.
        return
    chat = _chat_for(factory, project, ticket, direct_only=False) if stuck else None
    if stuck is None or chat is None:
        return
    chat_ids, part_of = chat
    chat_id = chat_ids[0]
    # The reason stands for the flag, so a label edit that leaves it stuck posts once. An
    # Urgent task's early ask repeats its reason on a later failure, so its cycle tells them apart.
    cycle = _label(ticket, URGENT_ASK_LABEL)
    flag = f"{stuck}:{cycle}" if cycle else stuck
    _write_line(
        factory,
        project,
        chat_id,
        ticket,
        outcome_line(f"T-{ticket.number}", "stuck", stuck, part_of=part_of),
        outcome_item_id(ticket.id, f"stuck:{flag}"),
        outcome="stuck",
    )
    if part_of is None:
        # The chat that handed it over would otherwise only hear "filed it" and wait.
        _post_to_asker(
            factory, project, ticket, chat_id, "stuck", stuck, f"asked-stuck:{ticket.id}:{flag}"
        )


def post_undelivered_report(factory: FactoryRuntime, source: Any, chat_id: str) -> None:
    """Tell the chat that handed work to *source*'s agent that a report from it was refused.

    *source* is the session the thread rules allowed to report here. Only a chat with an
    open hand-off to that agent hears it, once per task, and the line carries none of the
    sender's words: the task holds its status.
    """
    try:
        _post_undelivered_report(factory, source, chat_id)
    except Exception:
        _logger.warning("Could not tell a chat its agent's report was refused", exc_info=True)


def _post_undelivered_report(factory: FactoryRuntime, source: Any, chat_id: str) -> None:
    from omnigent.omni_agents.hand_offs import open_hand_off

    if not source.project_id:
        return
    chat = factory.session_conversation(chat_id)
    if chat is None or not chat.project_id:
        return
    ticket = open_hand_off(factory, chat, source.project_id)
    project = factory.project(chat.project_id, refresh_gate=False) if ticket else None
    agent = factory.project(source.project_id, refresh_gate=False) if project else None
    if ticket is None or project is None or agent is None or ticket.number is None:
        return
    reference = f"T-{ticket.number}"
    text = (
        f"{_one_line(agent.name)} tried to report back here on {reference}, but the "
        f"message was refused. Open {reference} for its latest."
    )
    _write_line(
        factory,
        project,
        chat.id,
        ticket,
        text,
        outcome_item_id(ticket.id, f"undelivered:{source.project_id}"),
        outcome="undelivered",
    )


def change_of_plan_line(agent: str, title: str, *, part: bool = False) -> str:
    """The chat's line once *agent* does its task *title*, or a *part* of it, instead.

    People never see board numbers, so the task goes by its title.
    """
    return (
        f"Change of plan: {_one_line(agent)} is doing {'part of ' if part else ''}"
        f'"{_one_line(title)}" now.'
    )


#: Events read per page while looking for who wrote a link or label on a task.
_EVENT_PAGE = 100
#: Sub-tasks remembered as placed by the chat that recorded their task.
_PLACED_MEMO_MAX = 4096


class DoerMemo:
    """What a server remembers between writes about who placed a task's sub-tasks.

    A link's author never changes, so a sub-task the chat placed itself is read back
    through the task's events once, not on every write.
    """

    def __init__(self, size: int = _PLACED_MEMO_MAX) -> None:
        self._size = size
        self._placed: OrderedDict[tuple[str, str, str], None] = OrderedDict()

    def placed(self, task_id: str, ref: TicketRef) -> bool:
        return (task_id, ref.project_id, ref.ticket_id) in self._placed

    def remember(self, task_id: str, ref: TicketRef) -> None:
        self._placed[(task_id, ref.project_id, ref.ticket_id)] = None
        while len(self._placed) > self._size:
            self._placed.popitem(last=False)


def post_doer_changes(
    factory: FactoryRuntime,
    project_id: str,
    ticket_id: str,
    workspace_id: int,
    family: TicketFamily | None = None,
    memo: DoerMemo | None = None,
) -> list[tuple[str, TurnDeliveryRequest]]:
    """Tell the chat that recorded a task when another agent does it, or part of it, now.

    The chat speaks before the agent's own workers choose who does the work, so what it
    said may name the wrong doer. Each agent that takes the task on gets one line, keyed
    by the task and that agent's board, and the turn that tells the chat's agent; the turns
    are returned for the caller to send, again on a later write until the chat holds one.
    Nothing is said of the agent the chat handed it to itself, of sub-tasks the chat placed,
    nor of sub-tasks the agent's own roles do.

    :param family: The task's links when the caller already read them.
    :param memo: What the caller keeps across writes; a fresh one when omitted.
    """
    try:
        return _post_doer_changes(
            factory, project_id, ticket_id, workspace_id, family, memo or DoerMemo()
        )
    except Exception:
        _logger.warning("Could not tell a chat who does its task now", exc_info=True)
        return []


def _post_doer_changes(
    factory: FactoryRuntime,
    project_id: str,
    ticket_id: str,
    workspace_id: int,
    family: TicketFamily | None,
    memo: DoerMemo,
) -> list[tuple[str, TurnDeliveryRequest]]:
    store = factory.conversation_store
    project = factory.project(project_id, refresh_gate=False)
    if store is None or project is None or not is_agent_board(project):
        return []
    task = factory.tickets.get_ticket(project.id, ticket_id)
    chat_id = _label(task, HAND_OFF_CHAT_LABEL) if task is not None else None
    if task is None or task.number is None or not chat_id:
        return []
    stage = project_stages(factory_settings(project.config)).get(task.stage_id)
    if stage is None or stage.is_complete:
        return []
    doers = _candidate_doers(factory, project, task, chat_id, family, memo)
    if not doers:
        return []
    chat = factory.session_conversation(chat_id)
    if chat is None or not persons_chat(factory, project, chat):
        return []
    own = _own_hand_off(factory, task, chat_id)
    wakes: list[tuple[str, TurnDeliveryRequest]] = []
    told: set[str] = set()
    for doer in doers:
        if doer.key in told or (own is not None and doer.key == own.id):
            continue
        if doer.ref is None and own is None:
            # A re-assignment only of a hand-off the chat is proven to have sent.
            continue
        told.add(doer.key)
        stable_id = outcome_item_id(task.id, f"doer:{doer.key}")
        wake_id = outcome_item_id(task.id, f"doer-wake:{doer.key}")
        line = change_of_plan_line(doer.name, task.title, part=doer.part)
        if store.get_item(chat_id, stable_id) is not None:
            if not wake_saved(factory, chat_id, wake_id):
                # Shown but not yet taken by the chat's agent: sent again on this write.
                said = store.get_item(chat_id, stable_id)
                resource = getattr(said.data, "resource", None) if said else None
                line = str((resource or {}).get("text") or line)
                wakes.append((chat_id, _doer_wake(workspace_id, project, wake_id, line)))
            continue
        if doer.ref is not None and _placed_by(factory, project, task, doer.ref, chat_id):
            # The chat placed it there itself, so it already said who does it.
            memo.remember(task.id, doer.ref)
            continue
        if _write_line(factory, project, chat_id, task, line, stable_id, outcome="rerouted"):
            wakes.append((chat_id, _doer_wake(workspace_id, project, wake_id, line)))
    return wakes


@dataclass(frozen=True)
class _Doer:
    """An agent that may now do a task: *key* is its board's id, or its name when only a
    label names it; *ref* is the sub-task it does, ``None`` for the task's own label."""

    key: str
    name: str
    part: bool
    ref: TicketRef | None


def _candidate_doers(
    factory: FactoryRuntime,
    project: Project,
    task: Ticket,
    chat_id: str,
    family: TicketFamily | None,
    memo: DoerMemo,
) -> list[_Doer]:
    """Other agents the task's labels and sub-tasks name, read without any session."""
    from omnigent.omni_agents.task_projects import TASK_PROJECT_LABEL
    from omnigent.planes.project_records import TICKET_READ_MAX

    doers: list[_Doer] = []
    via = _label(task, HANDED_OFF_LABEL)
    if (
        via
        and _label(task, HAND_OFF_THREAD_LABEL)
        and _reassigned(factory, project, task, chat_id)
    ):
        doers.append(_doer_named(factory, project, via, False, None))
    if family is None:
        family = factory.tickets.get_family(project.id, task.id)
    children = [
        ref
        for ref in (family.children if family is not None else [])
        if not memo.placed(task.id, ref)
    ]
    part = len(family.children if family is not None else []) > 1
    # Its own scaled-up project is the task's own workspace, not another agent, and the
    # agent its hand-off is linked to is the one the chat already named.
    scaled_to = _label(task, TASK_PROJECT_LABEL)
    linked = (_label(task, HAND_OFF_TASK_LABEL) or "").split(":", 1)[0]
    for ref in children:
        if ref.project_id in (project.id, scaled_to, linked):
            continue
        board = factory.project(ref.project_id, refresh_gate=False)
        if board is None or not is_agent_board(board):
            continue
        if _receives_another_hand_off(factory, project, task, ref, chat_id):
            # The chat already named its agent when it handed that other task off.
            memo.remember(task.id, ref)
            continue
        doers.append(_Doer(board.id, board.name, part, ref))
    same_board = [ref.ticket_id for ref in children if ref.project_id == project.id]
    if same_board:
        found = factory.tickets.get_tickets(project.id, same_board[:TICKET_READ_MAX])
        for ticket_id in same_board:
            child = found.get(ticket_id)
            # One of this board's: another agent's only when a worker handed it on.
            name = _label(child, HANDED_OFF_LABEL) if child is not None else None
            if name:
                doers.append(
                    _doer_named(factory, project, name, part, TicketRef(project.id, ticket_id))
                )
    return doers


def _receives_another_hand_off(
    factory: FactoryRuntime, project: Project, task: Ticket, ref: TicketRef, chat_id: str
) -> bool:
    """Whether the sub-task *ref* is the receiver of another of *chat_id*'s hand-offs."""
    child = factory.tickets.get_ticket(ref.project_id, ref.ticket_id)
    if child is None:
        return False
    source = reference_of(child)
    if source is None or source[0] != project.id or source[1] == task.id:
        return False
    sender = factory.tickets.get_ticket(project.id, source[1])
    return (
        sender is not None
        and _label(sender, HAND_OFF_CHAT_LABEL) == chat_id
        and receives_hand_off(factory, child, sender)
    )


def _reassigned(factory: FactoryRuntime, project: Project, task: Ticket, chat_id: str) -> bool:
    """Whether the task's via label names another agent than the chat filed it for.

    The label the chat filed, not the agent's current name: its board may be renamed
    since, which changes no label. One read of the task's first event.
    """
    first = factory.tickets.list_events(project.id, task.id, limit=1).items
    created = first[0] if first and first[0].kind == "created" else None
    labels = created.payload.get("labels") if created is not None else None
    if created is None or created.actor.session_id != chat_id or not isinstance(labels, list):
        # Not filed by the chat as a hand-off: nothing it named to compare with.
        return False
    filed = next(
        (
            label.get("value") or None
            for label in labels
            if isinstance(label, dict) and label.get("key") == HANDED_OFF_LABEL
        ),
        None,
    )
    via = _label(task, HANDED_OFF_LABEL)
    return filed is not None and via is not None and _name_key(filed) != _name_key(via)


def _doer_named(
    factory: FactoryRuntime, project: Project, name: str, part: bool, ref: TicketRef | None
) -> _Doer:
    """The doer a label names: keyed by its agent's board when one has that name, so one
    agent is one doer however it's reached."""
    store = factory.project_store
    key = _name_key(name)
    boards = (
        [
            board.id
            for board in store.list(user_id=project.user_id)
            if is_agent_board(board) and _name_key(board.name) == key
        ]
        if store is not None
        else []
    )
    return _Doer(boards[0] if len(boards) == 1 else key, name, part, ref)


def _name_key(name: str) -> str:
    return " ".join(name.split()).casefold()


@dataclass(frozen=True)
class _OwnHandOff:
    """The agent the chat itself handed the task to: its board's *id* and current *name*."""

    id: str
    name: str


def _own_hand_off(factory: FactoryRuntime, task: Ticket, chat_id: str) -> _OwnHandOff | None:
    """The agent *chat_id* itself handed *task* to, while the task is its hand-off.

    The request the server sent into that agent's thread is the proof; labels alone are
    writable from the board.
    """
    thread_id = _label(task, HAND_OFF_THREAD_LABEL)
    thread = factory.session_conversation(thread_id, label_keys=()) if thread_id else None
    if thread_id is None or thread is None or not thread.project_id:
        return None
    board = factory.project(thread.project_id, refresh_gate=False)
    if board is None or not hand_off_sent(factory, task, chat_id, thread_id):
        return None
    return _OwnHandOff(board.id, board.name)


def _updated_events(factory: FactoryRuntime, project: Project, task: Ticket) -> Any:
    """The task's update events, newest first, a page at a time."""
    cursor: str | None = None
    while True:
        page = factory.tickets.list_events_of_kind(
            project.id, task.id, "updated", after=cursor, limit=_EVENT_PAGE
        )
        yield from page.items
        cursor = page.next_cursor
        if not cursor:
            return


def _placed_by(
    factory: FactoryRuntime, project: Project, task: Ticket, ref: TicketRef, chat_id: str
) -> bool:
    """Whether *chat_id* itself placed the sub-task *ref* under *task*.

    The link keeps no author, so the task's events are read back to its placement.
    """
    for event in _updated_events(factory, project, task):
        changes = event.payload.get("changes")
        child = changes.get("children") if isinstance(changes, dict) else None
        if (
            isinstance(child, dict)
            and child.get("action") == "added"
            and (child.get("project_id"), child.get("ticket_id"))
            == (ref.project_id, ref.ticket_id)
        ):
            return event.actor.session_id == chat_id
    return False


def _doer_wake(
    workspace_id: int, project: Project, stable_id: str, line: str
) -> TurnDeliveryRequest:
    """The turn that tells the chat's agent the *line* it was just shown, as a fact."""
    from omnigent.entities.conversation import FAILURE_WATCH_ORIGIN
    from omnigent.factory.instructions import fenced_data
    from omnigent.omni_agents.failure_watch import watch_notice_header
    from omnigent.planes.api import TurnDeliveryRequest
    from omnigent.stores.conversation_store import PROJECT_IDENTITY_LABEL_KEY
    from omnigent.util.session_lifecycle import CLOSED_LABEL_KEY

    text = (
        f"{watch_notice_header('Change of plan')}\n"
        "This note is for you only, and no reply to it is wanted. The chat already shows "
        "the person the card below: it names who does the work now and corrects anything "
        "you said about who does it. Don't hand it off or record it again. Don't "
        "acknowledge the card, sum it up or promise to report back on its task: any text "
        "about it shows as a second message repeating the card. Finish any other work you "
        "still owe the person as usual; if there's none, end your turn with an empty "
        "reply.\n\n"
        f"{fenced_data('CHANGE_OF_PLAN', 'Card text', line)}"
    )
    return TurnDeliveryRequest(
        workspace_id=workspace_id,
        project_id=project.id,
        user_id=project.user_id,
        stable_id=stable_id,
        text=text,
        automatic=FAILURE_WATCH_ORIGIN,
        label_keys=(PROJECT_IDENTITY_LABEL_KEY, CLOSED_LABEL_KEY),
    )
