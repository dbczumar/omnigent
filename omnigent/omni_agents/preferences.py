"""A person's saved preferences, last in the startup text of the sessions they apply to.

Preferences rank below the agent's mandate and skills and apply only to the person who
saved them. Which person a session loads is decided in code from a typed
:class:`PreferenceContext`:

- a person's own chat with the agent loads that person's;
- a worker or role session loads its single task requester's;
- anything else loads none.

They're read from the person's own long-term memory, the entry at
:func:`~omnigent.omni_agents.memory.preferences_path`, and rendered within
:data:`~omnigent.omni_agents.memory.PREFERENCES_MAX_CHARS`.

:func:`generalize_preference_from_feedback` turns a person's answers, approvals, edits
and rejections into short ask-or-act rules for their preferences entry.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Protocol

from omnigent.factory.instructions import fenced_data
from omnigent.omni_agents.memory import (
    PREFERENCES_MAX_CHARS,
    PREFERENCES_TARGET_TOKENS,
    preferences_path,
)
from omnigent.stores.memory_store import ACTOR_TYPE_USER, MemoryActor

if TYPE_CHECKING:
    from omnigent.entities import Conversation
    from omnigent.stores.memory_store import MemoryStore

_logger = logging.getLogger(__name__)

PREFERENCES_HEADING = "## Saved preferences of "
PREFERENCES_FENCE = "PREFERENCES"
#: The memory tool that reads one entry by path.
MEMORY_READ_TOOL = "memory_get"
#: The memory tool that replaces one entry by path.
MEMORY_WRITE_TOOL = "memory_write"
#: Ends preferences cut to fit the startup budget when the agent isn't known.
TRUNCATED_POINTER = f"\n… (cut to fit; `{MEMORY_READ_TOOL}` your preferences entry for the rest)"


def truncated_pointer(agent_id: str | None) -> str:
    """What ends preferences cut to fit: where :data:`MEMORY_READ_TOOL` finds the rest."""
    if not agent_id:
        return TRUNCATED_POINTER
    return (
        f"\n… (cut to fit; `{MEMORY_READ_TOOL}` path `{preferences_path(agent_id)}` has the rest)"
    )


_UNSAFE_NAME = re.compile(r"[^\w@.+-]+")


class SessionKind(StrEnum):
    FRONT_CHAT = "front_chat"
    WORKER = "worker"
    ROLE = "role"
    OTHER = "other"


@dataclass(frozen=True)
class PreferenceContext:
    """What a session is, as far as whose preferences it loads.

    :param chat_person: The person a front chat is with.
    :param task_requester: The one person every task of a worker or role session is
        for, or ``None`` when its tasks are for several people or none.
    :param is_manager: Whether *chat_person* manages the agent.
    """

    agent_id: str
    session_kind: SessionKind
    chat_person: str | None = None
    task_requester: str | None = None
    is_manager: bool = False


class PreferenceContextSource(Protocol):
    def preference_context(self, conversation: Conversation) -> PreferenceContext | None:
        """The session's context, or ``None`` outside an active agent's project."""
        ...


#: Reads ``(agent_id, person)`` to their saved preferences text, or ``None``.
PreferenceReader = Callable[[str, str], "str | None"]


def memory_preference_reader(
    memory_for: Callable[[str], MemoryStore | None],
) -> PreferenceReader:
    """A reader over each person's long-term memory; *memory_for* is ``None`` when off."""

    def read(agent_id: str, person: str) -> str | None:
        store = memory_for(person)
        if store is None:
            return None
        entry = store.get(MemoryActor(ACTOR_TYPE_USER, person), preferences_path(agent_id))
        return entry.content if entry is not None else None

    return read


def preferences_person(context: PreferenceContext) -> tuple[str | None, bool]:
    """The person whose preferences the session loads, and whether it's their own chat."""
    if context.session_kind is SessionKind.FRONT_CHAT:
        return context.chat_person, True
    if context.session_kind in (SessionKind.WORKER, SessionKind.ROLE):
        return context.task_requester, False
    return None, False


def _display_name(person: str) -> str:
    # The id comes from sign-in, but a heading must stay on one line.
    return _UNSAFE_NAME.sub(" ", person).strip() or "this person"


def _fit(text: str, limit: int, pointer: str) -> str:
    if len(text) <= limit:
        return text
    keep = max(0, limit - len(pointer))
    return text[:keep].rstrip() + pointer


def sorting_line(context: PreferenceContext) -> str:
    """Where this chat saves its person's remarks, in one line."""
    if context.is_manager:
        where = "a rule for everyone goes in the mandate, how they like things in"
    else:
        where = "anything about how you work for them goes in"
    return (
        f"Saving remarks: {where} `{MEMORY_WRITE_TOOL}` path "
        f"`{preferences_path(context.agent_id)}` (about {PREFERENCES_TARGET_TOKENS} tokens; "
        "a write replaces the whole entry)."
    )


def preferences_block(
    person: str,
    text: str,
    *,
    for_chat: bool,
    max_chars: int = PREFERENCES_MAX_CHARS,
    agent_id: str | None = None,
) -> str:
    """The fenced section for *person*'s saved preferences, at most *max_chars* long.

    :param agent_id: Names the entry's full path when the text is cut.
    """
    name = _display_name(person)
    if for_chat:
        intro = (
            f"Follow these for {name}'s requests only. A different ask now wins for that "
            "task only; keep the saved preference."
        )
    else:
        intro = f"This work is for {name}: follow how they like things. Don't edit these here."
    head = f"{PREFERENCES_HEADING}{name} (below the agent's rules)\n{intro}\n\n"
    empty = fenced_data(PREFERENCES_FENCE, f"{name}'s saved preferences", "")
    room = max_chars - len(head) - len(empty)
    body = _fit(text.strip(), max(0, room), truncated_pointer(agent_id))
    block = head + fenced_data(PREFERENCES_FENCE, f"{name}'s saved preferences", body)
    # Defusing markup can lengthen the body; the cap holds regardless.
    return block if len(block) <= max_chars else block[: max_chars - 1] + "…"


class OmniPreferencesInstructionsProvider:
    """A person's saved preferences, for the sessions that work with or for them.

    Register it after the skills provider, so the preferences close the startup text.
    """

    for_sdk_harnesses = True

    def __init__(
        self,
        contexts: PreferenceContextSource,
        reader: PreferenceReader,
        *,
        enabled: Callable[[], bool] = lambda: True,
    ) -> None:
        self._contexts = contexts
        self._reader = reader
        self._enabled = enabled

    def applies(self, conversation: Conversation) -> bool:
        """Only sessions in a project, while the feature may be on. Reads nothing."""
        return bool(conversation.project_id) and self._enabled()

    def current_instructions(self, conversation: Conversation) -> str | None:
        if not self.applies(conversation):
            return None
        context = self._contexts.preference_context(conversation)
        if context is None:
            return None
        person, for_chat = preferences_person(context)
        if not person:
            return None
        try:
            text = self._reader(context.agent_id, person)
        except Exception:  # A broken reader must not block a launch.
            _logger.warning("Couldn't read saved preferences", exc_info=True)
            text = None
        line = sorting_line(context) if for_chat else ""
        room = PREFERENCES_MAX_CHARS - (len(line) + 2 if line else 0)
        blocks = []
        if text and text.strip():
            blocks.append(
                preferences_block(
                    person, text, for_chat=for_chat, max_chars=room, agent_id=context.agent_id
                )
            )
        if line:
            blocks.append(line)
        return "\n\n".join(blocks) or None


# ── Ask-vs-act generalization ──────────────────────────────────────────────


class FeedbackKind(StrEnum):
    ANSWER = "answer"
    APPROVAL = "approval"
    EDIT = "edit"
    REJECTION = "rejection"


class RuleDecision(StrEnum):
    ACT = "act"
    ASK = "ask"


#: Ends every line :func:`add_rules_to_preferences` writes, so only those are replaced.
LEARNED_RULE_MARK = " (learned)"

#: Approvals on this many different subjects generalize to the whole action class.
GENERALIZE_AFTER_SUBJECTS = 2


@dataclass(frozen=True)
class PreferenceFeedback:
    """One structured reaction from a person to something the agent asked or did.

    :param action_class: The typed kind of action, from the tool call or card, e.g.
        ``"open_pull_request"``; never read from prose.
    :param subject: What it acted on, e.g. a repository; ``None`` when it has none.
    :param proceed: For an answer, whether the person said to go ahead.
    :param adjustment: For an edit, the change they made, kept with the rule.
    """

    person: str
    kind: FeedbackKind
    action_class: str
    at: float
    subject: str | None = None
    proceed: bool | None = None
    adjustment: str | None = None

    @property
    def acts(self) -> bool:
        if self.kind is FeedbackKind.ANSWER:
            return bool(self.proceed)
        return self.kind is not FeedbackKind.REJECTION


@dataclass(frozen=True)
class GeneralizedPreferenceRule:
    """A person's rule for one action class: act without asking, or ask first.

    :param subject: ``None`` when the rule covers every subject of the class.
    """

    person: str
    action_class: str
    decision: RuleDecision
    subject: str | None = None
    adjustments: tuple[str, ...] = ()
    evidence: int = 1

    def line_key(self) -> str:
        """The start every line for this action class and subject shares."""
        what = self.action_class.replace("_", " ")
        where = f" on {self.subject}" if self.subject else ""
        return f"- {what}{where}:"

    def as_line(self) -> str:
        """The rule's line, marked with :data:`LEARNED_RULE_MARK` as machine-written."""
        if self.decision is RuleDecision.ACT:
            line = f"{self.line_key()} go ahead without asking"
        else:
            line = f"{self.line_key()} ask first"
        if self.adjustments:
            line += "; " + "; ".join(self.adjustments)
        return line + LEARNED_RULE_MARK


@dataclass
class _Tally:
    latest: dict[str | None, PreferenceFeedback] = field(default_factory=dict)
    adjustments: list[str] = field(default_factory=list)
    count: int = 0


def generalize_preference_from_feedback(
    feedback: Iterable[PreferenceFeedback],
) -> list[GeneralizedPreferenceRule]:
    """The rules *feedback* supports, per person and action class.

    The latest reaction per subject decides it. When every subject's latest reaction
    went ahead, and there are at least :data:`GENERALIZE_AFTER_SUBJECTS` of them, the
    rule covers the whole class; otherwise each subject keeps its own rule. Every action
    class can generalize: what the person approved is what the agent may do.
    """
    tallies: dict[tuple[str, str], _Tally] = {}
    for item in sorted(feedback, key=lambda entry: entry.at):
        tally = tallies.setdefault((item.person, item.action_class), _Tally())
        tally.latest[item.subject] = item
        tally.count += 1
        if item.kind is FeedbackKind.EDIT and item.adjustment:
            note = " ".join(item.adjustment.split())
            if note and note not in tally.adjustments:
                tally.adjustments.append(note)
    rules: list[GeneralizedPreferenceRule] = []
    for (person, action_class), tally in tallies.items():
        latest = tally.latest
        adjustments = tuple(tally.adjustments)
        decisions = {item.acts for item in latest.values()}
        if len(decisions) == 1 and (len(latest) >= GENERALIZE_AFTER_SUBJECTS or None in latest):
            acts = decisions.pop()
            rules.append(
                GeneralizedPreferenceRule(
                    person,
                    action_class,
                    RuleDecision.ACT if acts else RuleDecision.ASK,
                    adjustments=adjustments if acts else (),
                    evidence=tally.count,
                )
            )
            continue
        for subject, item in sorted(latest.items(), key=lambda pair: pair[0] or ""):
            rules.append(
                GeneralizedPreferenceRule(
                    person,
                    action_class,
                    RuleDecision.ACT if item.acts else RuleDecision.ASK,
                    subject=subject,
                    adjustments=adjustments if item.acts else (),
                )
            )
    return rules


def _normalized_line(line: str) -> str:
    return " ".join(line.split()).casefold()


def _replaced_by(line: str, rule: GeneralizedPreferenceRule) -> bool:
    if _normalized_line(line) in {
        _normalized_line(rule.as_line()),
        _normalized_line(rule.as_line().removesuffix(LEARNED_RULE_MARK)),
    }:
        return True  # An exact duplicate of the rule, however it was written.
    if not line.rstrip().endswith(LEARNED_RULE_MARK.strip()):
        return False  # The person's own line, kept as written.
    keys = [rule.line_key()]
    if rule.subject is None:
        # A class-wide rule replaces the class's learned per-subject ones too.
        keys.append(rule.line_key().removesuffix(":") + " on ")
    return line.startswith(tuple(keys))


def add_rules_to_preferences(text: str | None, rules: Sequence[GeneralizedPreferenceRule]) -> str:
    """*text* with each rule's line in place of the learned line it last wrote for its key.

    Only lines ending in :data:`LEARNED_RULE_MARK`, and exact duplicates of a rule, are
    replaced; the person's own lines are kept as written, even on the same action.
    """
    lines = (text or "").rstrip().splitlines()
    for rule in rules:
        lines = [line for line in lines if not _replaced_by(line, rule)]
        lines.append(rule.as_line())
    return "\n".join(lines)
