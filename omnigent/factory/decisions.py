"""Project decisions: a person's answer to a rule-conflict ask, kept for the project's workers.

A worker that can't tell which of two standing rules wins asks a person with the
``rule-conflict`` label on the same write as ``needs-human``. When someone who can decide
for the project (its owner or a Manager) answers that ask in a comment, the server keeps
the comment's stored words in project memory, under :data:`PROJECT_DECISIONS_PREFIX`.
Only that write path sets a decision's marker, and project memory refuses other writes
there, so no agent can add or change one. Later role sessions get the decisions in their
startup text and follow them without asking again. A person removes one by deleting its
memory entry.
"""

from __future__ import annotations

import logging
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
    "A person settled each rule conflict below on this project. Only the Answer is their "
    "wording, kept as written; the question is an agent's. Follow a decision as written, and "
    "don't stretch it to cases it doesn't name. A person can remove one."
)
_DECISIONS_LABEL = "PROJECT_DECISIONS"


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
) -> bool:
    """Keep *answer*, a person's comment that settled *ask*, as a project decision.

    The caller has already checked that *answered_by* may decide for the project and that
    the answer came from a person. Nothing here rewords the answer.

    :returns: Whether the decision was saved; a decision too large for project memory isn't.
    """
    from omnigent.factory.beta.memory import ProjectMemory

    when = datetime.fromtimestamp(answered_at, UTC).strftime("%Y-%m-%d %H:%M UTC")
    text = (
        f"Project decision on ticket {ticket_id}, from a rule-conflict question.\n"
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
