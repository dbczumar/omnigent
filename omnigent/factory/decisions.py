"""Project decisions: a person's answer that settles a question, kept for the project's workers.

A worker that can't tell which of two standing rules wins asks a person with the
``rule-conflict`` label on the same write as ``needs-human``. When someone who can decide
for the project (its owner or a Manager) answers that ask in a comment, or answers any
question with a standing "don't ask again", the server keeps the comment's stored words in
project memory, under :data:`PROJECT_DECISIONS_PREFIX`.
Only that write path sets a decision's marker, and project memory refuses other writes
there, so no agent can add or change one. Later role sessions get the decisions in their
startup text and follow them without asking again. A person removes one by deleting its
memory entry.
"""

from __future__ import annotations

import logging
import re
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from omnigent.factory.instructions import fenced_data
from omnigent.factory.memory_layout import PROJECT_DECISIONS_PREFIX
from omnigent.factory.signoffs import NEEDS_HUMAN_LABEL, label_values
from omnigent.factory.waits import open_project_tickets

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from omnigent.entities import Project
    from omnigent.factory.asks import Ask
    from omnigent.factory.beta.store import SqlAlchemyBetaFactoryStore
    from omnigent.factory.runtime import FactoryRuntime
    from omnigent.factory.stages import Stages
    from omnigent.planes.project_records import Ticket

_logger = logging.getLogger(__name__)

#: The label that marks an ask as a standing-rule conflict. Set on the write that raises it.
RULE_CONFLICT_LABEL = "rule-conflict"
#: Most open rule-conflict asks a refused worker is shown; the rest are counted.
OPEN_CONFLICTS_SHOWN = 5
#: Most decisions one session's startup text carries, read in key order.
DECISIONS_MAX = 20
#: Bytes of decision text one session's startup text carries; the rest are read with memory_list.
DECISIONS_GUIDANCE_BYTES = 8_000
DECISIONS_HEADING = "## Project decisions"
DECISIONS_INTRO = (
    "A person settled each question below on this project. Only the Answer is their "
    "wording, kept as written; the question is an agent's. Follow a decision as written, and "
    "don't stretch it to cases it doesn't name. A person can remove one."
)
_DECISIONS_LABEL = "PROJECT_DECISIONS"
#: Set by an agent on a question it raises again after a decision was shown and doesn't
#: cover it.
DECISIONS_CHECKED_LABEL = "decisions-checked"
#: Most decisions a refused question is shown.
DECISIONS_SHOWN = 5
_DECISION_ANSWER_SHOWN_CHARS = 200
#: An answer that tells the agents not to ask it again, so it holds past its own ticket.
_STANDING_ANSWER = re.compile(
    r"\b(?:don['’]?t|do\s+not|never)\s+(?:ever\s+)?ask(?:\s+(?:me|us))?"
    r"(?:\s+(?:this|that|it))?\s+(?:again|anymore|any\s+more)\b",
    re.IGNORECASE,
)


def is_standing_answer(text: str | None) -> bool:
    """Whether a person's answer *text* says not to ask the question again."""
    return text is not None and _STANDING_ANSWER.search(text) is not None


def decision_path(ticket_id: str, ask_position: int) -> str:
    """The memory path of the decision one answered ask leaves."""
    return f"{PROJECT_DECISIONS_PREFIX}/{ticket_id}-{ask_position}"


def record_rule_conflict_decision(
    store: SqlAlchemyBetaFactoryStore,
    project: Project,
    ticket_id: str,
    ask: Ask,
    *,
    answer: str,
    answered_by: str,
    answered_at: int,
    rule_conflict: bool = True,
) -> bool:
    """Keep *answer*, a person's comment that settled *ask*, as a project decision.

    The caller has already checked that *answered_by* may decide for the project and that
    the answer came from a person. Nothing here rewords the answer.

    :returns: Whether the decision was saved; a decision too large for project memory isn't.
    """
    from omnigent.factory.beta.memory import ProjectMemory

    when = datetime.fromtimestamp(answered_at, UTC).strftime("%Y-%m-%d %H:%M UTC")
    text = (
        f"Project decision on ticket {ticket_id}, from "
        f"{'a rule-conflict question' if rule_conflict else 'a question answered for good'}.\n"
        f"Question (written by an agent on the ticket): {ask.question or '(none)'}\n"
        f"Answer, in the words of {answered_by} on {when}:\n{answer}"
    )
    try:
        ProjectMemory(store, project.id).write(
            decision_path(ticket_id, ask.position or 0),
            text,
            decision={"answered_by": answered_by, "answered_at": when, "ticket": ticket_id},
        )
    except Exception as error:  # noqa: BLE001 - The answer stands even if its decision can't be kept.
        _logger.warning(
            "Couldn't keep a project decision for ticket %s in project %s (%s)",
            ticket_id,
            project.id,
            type(error).__name__,
        )
        return False
    return True


def is_open_rule_conflict(labels: Sequence[Mapping[str, Any]]) -> bool:
    """Whether *labels* carry an open rule-conflict ask.

    An answer removes ``needs-human`` and keeps the marker, so both must be set.
    """
    keys = label_values(labels)
    return NEEDS_HUMAN_LABEL in keys and RULE_CONFLICT_LABEL in keys


def open_rule_conflicts(
    factory: FactoryRuntime,
    project: Project,
    stages: Stages,
    *,
    except_ticket_id: str | None,
) -> list[Ticket]:
    """The project's open rule-conflict asks, other than *except_ticket_id*'s."""
    return [
        ticket
        for ticket in open_project_tickets(factory, project, stages)
        if ticket.id != except_ticket_id and is_open_rule_conflict(ticket.labels)
    ]


def repeat_conflict_refusal(open_asks: Sequence[Ticket]) -> str:
    """Why a rule-conflict ask is refused while *open_asks* stand, and what to do instead.

    Whether a new conflict is the same as one listed is the worker's call; the refusal
    only names the open asks so the worker can make it.
    """
    shown = [
        f"T-{ticket.number} ({label_values(ticket.labels).get(NEEDS_HUMAN_LABEL) or ticket.title})"
        for ticket in open_asks[:OPEN_CONFLICTS_SHOWN]
    ]
    more = len(open_asks) - len(shown)
    listed = ", ".join(shown) + (f", and {more} more" if more else "")
    return (
        f"A rule-conflict question is already open on this project: {listed}. Don't ask it "
        "again. If your conflict is one of these, set `waiting` to `on T-<number>` for that "
        "ticket, with no needs-human, and keep working on what doesn't depend on it; its "
        "answer releases you. If it's a different conflict, add needs-human without the "
        "rule-conflict label."
    )


def project_decisions(store: SqlAlchemyBetaFactoryStore, project: Project) -> list[str]:
    """The text of each decision a person settled on *project*, in key order."""
    from omnigent.factory.beta.memory import MemoryList, ProjectMemory

    memory = ProjectMemory(store, project.id)
    listed = memory.list_entries(
        MemoryList(path_prefix=PROJECT_DECISIONS_PREFIX, page_size=DECISIONS_MAX)
    )
    entries = [memory.read(entry["path"]) for entry in listed["entries"]]
    return [entry["text"] for entry in entries if entry is not None and "decision" in entry]


def _answer_first(text: str) -> str:
    """One decision as its answer, then the question it settled, each cut short."""
    # The answer is last, so an agent's question can't pose as it.
    head, _, answer = text.rpartition("\nAnswer, in the words of ")
    answer = answer.partition(":\n")[2] or answer
    question = head.partition("\nQuestion (written by an agent on the ticket): ")[2]

    def short(part: str) -> str:
        return " ".join(part.split())[:_DECISION_ANSWER_SHOWN_CHARS]

    return f"Answer: {short(answer)} (to: {short(question)})" if question else short(text)


def settled_question_refusal(decisions: Sequence[str]) -> str:
    """Why an agent's new question is refused while *decisions* stand, and what to do."""
    shown = [_answer_first(text) for text in decisions[:DECISIONS_SHOWN]]
    more = len(decisions) - len(shown)
    listed = "\n".join(f"- {text}" for text in shown) + (f"\n- and {more} more" if more else "")
    return (
        "A person already settled questions on this project, and their answers stand:\n"
        f"{listed}\n"
        "If one of these answers covers your question, act on it now and don't ask. Only if "
        f"none does, ask again on the same write with the `{DECISIONS_CHECKED_LABEL}` label."
    )


def decisions_guidance(entries: list[dict[str, Any]]) -> str | None:
    """The startup text for the project's decisions, or ``None`` when there are none.

    *entries* are the project's memory entries under :data:`PROJECT_DECISIONS_PREFIX`, in
    key order; only those carrying a decision marker are shown.
    """
    chosen: list[str] = []
    size = 0
    for entry in entries:
        if "decision" not in entry:
            continue
        block = f"{entry['path']}\n{entry['text']}"
        if size + len(block.encode()) > DECISIONS_GUIDANCE_BYTES:
            break
        chosen.append(block)
        size += len(block.encode())
    if not chosen:
        return None
    return f"{DECISIONS_HEADING}\n{DECISIONS_INTRO}\n\n" + fenced_data(
        _DECISIONS_LABEL, "Saved project memory", "\n\n".join(chosen)
    )
