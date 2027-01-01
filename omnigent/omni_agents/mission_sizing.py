"""Dig-in-first mission sizing.

A read-only investigation produces a ``MissionProbeEvidence``. Sizing turns that
evidence and a proposed title plus subtasks into a ``MissionSizingDecision``. The
checks here are structural (typed values, token comparisons); they never parse
prose control lines.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum

_LONG_ASK_CHARS = 40
_CLARIFICATION_MAX_CHARS = 200
_CLARIFY_PREFIX = "Clarify: "
_DEFAULT_PREFIX = "Default if you don't answer: "
_NO_DEFAULT_TAIL = "Reply with the outcome you want."
_ELLIPSIS = "..."
# The reason keeps at least this many characters when the default guess is long.
_MIN_REASON_CHARS = 20
_RESTATE_PARENT_COVERAGE_THRESHOLD = 0.8

_VAGUE_OPENERS: tuple[tuple[str, ...], ...] = (
    ("help", "me"),
    ("help", "with"),
    ("look", "into"),
    ("figure", "out"),
    ("sort", "out"),
    ("deal", "with"),
    ("take", "care", "of"),
    ("handle",),
    ("improve",),
    ("make", "it"),
    ("do", "something"),
    ("work", "on"),
)

_POLITENESS_TOKENS = frozenset({"please", "can", "you", "could", "help", "me"})

_BOILERPLATE_OPENERS: tuple[tuple[str, ...], ...] = (
    ("you", "are", "a"),
    ("you", "are", "an"),
    ("act", "as", "a"),
    ("act", "as", "an"),
    ("your", "responsibilities", "include"),
    ("your", "role", "is"),
)


class MissionFormFactor(StrEnum):
    INLINE = "inline"
    BACKGROUND_TASK = "background_task"
    LONG_RUNNING_PROJECT = "long_running_project"


class SizingOutcome(StrEnum):
    SIZED = "sized"
    NEEDS_CLARIFICATION = "needs_clarification"


@dataclass(frozen=True)
class MissionProbeEvidence:
    """Signals from a read-only dig-in-first investigation."""

    investigated: bool
    sources_checked: tuple[str, ...]
    workstream_count: int
    estimated_steps: int
    ongoing_horizon: bool
    ambiguity_reason: str | None = None
    default_guess: str | None = None

    def __post_init__(self) -> None:
        for name, count in (
            ("workstream_count", self.workstream_count),
            ("estimated_steps", self.estimated_steps),
        ):
            if isinstance(count, bool) or not isinstance(count, int):
                raise ValueError(f"{name} must be an integer")
            if count < 0:
                raise ValueError(f"{name} must be non-negative")

        sources = self.sources_checked
        if isinstance(sources, str) or not isinstance(sources, (tuple, list)):
            raise ValueError("sources_checked must be a tuple of strings")
        if not all(isinstance(source, str) for source in sources):
            raise ValueError("sources_checked must be a tuple of strings")
        object.__setattr__(self, "sources_checked", tuple(sources))

        if self.sources_checked and not self.investigated:
            raise ValueError("sources_checked requires investigated=True")
        if self.investigated and not self.sources_checked:
            raise ValueError("investigated=True requires at least one entry in sources_checked")

        if self.default_guess is not None:
            object.__setattr__(self, "default_guess", self.default_guess.strip() or None)


@dataclass(frozen=True)
class ProposedSubtask:
    title: str
    scope: str


@dataclass(frozen=True)
class MissionSizingDecision:
    outcome: SizingOutcome
    form_factor: MissionFormFactor
    recommended_title: str
    rationale: str
    clarification_question: str | None = None
    subtasks: tuple[ProposedSubtask, ...] = ()


def _tokens(text: str) -> tuple[str, ...]:
    cleaned = "".join(ch.lower() if ch.isalnum() else " " for ch in text)
    return tuple(cleaned.split())


def _starts_with(tokens: tuple[str, ...], prefix: tuple[str, ...]) -> bool:
    return tokens[: len(prefix)] == prefix


def _strip_politeness(tokens: tuple[str, ...]) -> tuple[str, ...]:
    index = 0
    while index < len(tokens) and tokens[index] in _POLITENESS_TOKENS:
        index += 1
    return tokens[index:]


def _is_vague_or_long(raw_ask: str) -> bool:
    if len(raw_ask.strip()) > _LONG_ASK_CHARS:
        return True
    tokens = _tokens(raw_ask)
    core = _strip_politeness(tokens)
    return any(
        _starts_with(tokens, opener) or _starts_with(core, opener) for opener in _VAGUE_OPENERS
    )


def _restates(child: tuple[str, ...], parent: tuple[str, ...]) -> bool:
    """True when the child covers most of the parent's tokens, so it only repeats the parent.

    A smaller, distinct subset of the parent is a real partial subtask, not a restatement.
    """
    child_set = set(child)
    parent_set = set(parent)
    if not child_set or not parent_set:
        return False
    if child_set == parent_set:
        return True
    coverage = len(child_set & parent_set) / len(parent_set)
    return coverage >= _RESTATE_PARENT_COVERAGE_THRESHOLD


def validate_task_title_not_copying_ask(title: str, raw_ask: str) -> str:
    """Return the stripped title, or raise ``ValueError`` if it is not a real title."""
    stripped = title.strip()
    if not stripped:
        raise ValueError("Task title is empty; name the concrete outcome in a few words.")

    title_tokens = _tokens(stripped)
    if any(_starts_with(title_tokens, opener) for opener in _BOILERPLATE_OPENERS):
        raise ValueError(
            "Task title reads like a job description; write the outcome the task "
            "delivers instead of a role or responsibilities list."
        )

    if _is_vague_or_long(raw_ask) and title_tokens == _tokens(raw_ask):
        raise ValueError(
            "Task title repeats the raw request verbatim; rewrite it as a short, "
            "concrete outcome (for example, 'Summarize retry failures for the export job')."
        )
    return stripped


def validate_distinct_subtasks(
    parent_title: str, subtasks: Sequence[ProposedSubtask]
) -> tuple[ProposedSubtask, ...]:
    """Return the subtasks, or raise ``ValueError`` on restated or duplicate titles."""
    parent_tokens = _tokens(parent_title)
    seen: set[tuple[str, ...]] = set()
    for subtask in subtasks:
        title_tokens = _tokens(subtask.title)
        if not title_tokens:
            raise ValueError("Subtask title is empty; give each subtask a concrete title.")
        if title_tokens in seen:
            raise ValueError(f"Duplicate subtask title: {subtask.title.strip()!r}.")
        seen.add(title_tokens)

    if len(subtasks) == 1 and _restates(_tokens(subtasks[0].title), parent_tokens):
        raise ValueError(
            "A lone subtask only restates the parent task; either split the work into "
            "distinct parts or drop the subtask."
        )
    return tuple(subtasks)


def _one_line(text: str) -> str:
    return " ".join(text.split())


def _default_tail(default_guess: str | None) -> str:
    """Return the closing sentence of a clarification question, capped so the reason keeps room."""
    guess = _one_line(default_guess or "").rstrip(".")
    if not guess:
        return _NO_DEFAULT_TAIL
    max_tail = _CLARIFICATION_MAX_CHARS - len(_CLARIFY_PREFIX) - len("... ") - _MIN_REASON_CHARS
    full = f"{_DEFAULT_PREFIX}{guess}."
    if len(full) <= max_tail:
        return full
    keep = max_tail - len(_DEFAULT_PREFIX) - len(_ELLIPSIS)
    return f"{_DEFAULT_PREFIX}{guess[:keep].rstrip()}{_ELLIPSIS}"


def _build_clarification_question(ambiguity: str, default_guess: str | None) -> str:
    reason = _one_line(ambiguity)
    tail = _default_tail(default_guess)
    question = f"{_CLARIFY_PREFIX}{reason}. {tail}"
    if len(question) <= _CLARIFICATION_MAX_CHARS:
        return question

    room_for_reason = _CLARIFICATION_MAX_CHARS - len(f"{_CLARIFY_PREFIX}{_ELLIPSIS} {tail}")
    return f"{_CLARIFY_PREFIX}{reason[:room_for_reason].rstrip()}{_ELLIPSIS} {tail}"


def assess_mission_sizing(
    raw_ask: str,
    *,
    proposed_title: str,
    evidence: MissionProbeEvidence,
    subtasks: Sequence[ProposedSubtask] = (),
) -> MissionSizingDecision:
    """Size a mission from investigation evidence.

    Non-trivial asks must be investigated before sizing, and an ambiguity may only be
    raised after investigation, so the user is asked a question the investigation
    could not answer.
    """
    non_trivial = _is_vague_or_long(raw_ask)
    if not evidence.investigated and non_trivial:
        raise ValueError(
            "Investigate the request with read-only lookups before sizing a vague or long mission."
        )

    if evidence.ambiguity_reason is not None and evidence.ambiguity_reason.strip():
        if not evidence.investigated:
            raise ValueError("Investigate before asking for clarification.")
        title = validate_task_title_not_copying_ask(proposed_title, raw_ask)
        reason = evidence.ambiguity_reason.strip()
        question = _build_clarification_question(reason, evidence.default_guess)
        return MissionSizingDecision(
            outcome=SizingOutcome.NEEDS_CLARIFICATION,
            # Provisional until the user answers; sizing is deferred.
            form_factor=MissionFormFactor.INLINE,
            recommended_title=title,
            rationale=f"Investigation left an open question: {_one_line(reason)}",
            clarification_question=question,
        )

    title = validate_task_title_not_copying_ask(proposed_title, raw_ask)
    checked_subtasks = validate_distinct_subtasks(title, subtasks)

    if evidence.ongoing_horizon or evidence.workstream_count >= 3:
        form_factor = MissionFormFactor.LONG_RUNNING_PROJECT
        if evidence.ongoing_horizon and evidence.workstream_count < 3:
            rationale = "Ongoing mission horizon; tracked as a long-running project."
        else:
            rationale = (
                f"Ongoing or spans {evidence.workstream_count} workstreams; "
                "tracked as a long-running project."
            )
    elif (
        evidence.estimated_steps >= 3
        or evidence.workstream_count == 2
        or len(checked_subtasks) >= 2
    ):
        form_factor = MissionFormFactor.BACKGROUND_TASK
        rationale = (
            f"About {evidence.estimated_steps} steps across "
            f"{evidence.workstream_count} workstream(s) with "
            f"{len(checked_subtasks)} subtask(s); runs as a background task."
        )
    else:
        form_factor = MissionFormFactor.INLINE
        rationale = "Small, bounded work; completes inline in this session."

    return MissionSizingDecision(
        outcome=SizingOutcome.SIZED,
        form_factor=form_factor,
        recommended_title=title,
        rationale=rationale,
        subtasks=checked_subtasks,
    )
