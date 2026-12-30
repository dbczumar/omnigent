"""Which open tasks spin: the one rule every surface reads.

A task spins while it is in progress and assigned to an agent. It doesn't need a worker
running right now: an agent's work between steps, or work on another board, still means
the task is in hand. A task waiting on a person, a stuck task, a task not started yet and
a finished one never spin. The server decides this once and each surface reads the result,
so the Tasks list, its sub-tasks, the tray and the sidebar can't disagree.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from omnigent.factory.assignees import ASSIGNEE_LABEL, assigned_identity
from omnigent.factory.stall import HANDED_OFF_LABEL
from omnigent.omni_agents.task_projects import TASK_PROJECT_LABEL

#: An open task with no update for this long is flagged stuck.
STUCK_AFTER_SECONDS = 2 * 24 * 3600


def assigned_to_agent(labels: Iterable[Mapping[str, Any]], agent_board: bool) -> bool:
    """Whether the task is an agent's: it sits on an agent's own board, a role is its
    assignee, a chat handed it to an agent, or it's realized through another project."""
    if agent_board:
        return True
    for label in labels:
        key, value = label.get("key"), label.get("value")
        if key == ASSIGNEE_LABEL and assigned_identity(value) is not None:
            return True
        if key in (HANDED_OFF_LABEL, TASK_PROJECT_LABEL) and value:
            return True
    return False


def quiet_too_long(updated_at: int, now: int) -> bool:
    """Whether an open task has had no update for long enough to be stuck."""
    return now - updated_at >= STUCK_AFTER_SECONDS


def started_now(row_started: bool, hand_off: Mapping[str, Any] | None) -> bool:
    """Whether work has begun. A hand-off that its agent hasn't started answers for itself,
    as the Tasks page shows it as not started."""
    if (
        hand_off is not None
        and not hand_off.get("their_task")
        and hand_off.get("started") is not None
    ):
        return bool(hand_off["started"])
    return row_started


def spins(
    *,
    open_: bool,
    started: bool,
    assigned: bool,
    waiting: bool,
    stuck: bool,
) -> bool:
    """The rule itself: the task spins while it is open, started and an agent's, and neither
    waiting on a person nor stuck."""
    return open_ and started and assigned and not waiting and not stuck
