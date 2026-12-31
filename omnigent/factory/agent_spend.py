"""An agent's spend: this month's total against its optional limit, and each task's cost.

Both come from Factory's spend records for the agent's project, so every session on
the project counts: the owner's and teammates' chats, the leads and the workers.

- **This month** adds up the project's daily cost totals (:func:`omnigent.factory.beta.cost.spend`)
  from the first UTC day of the current month through today. It is as fresh as the
  last cost flush, about half a minute.
- **A task's cost** is what the sessions linked to its tickets spent this month: each
  cost is charged to the tickets its session is linked to when the cost is written
  (:func:`omnigent.factory.beta.cost.ticket_spend`), so a task's cost only grows. A
  task is charged for its own ticket and for the tickets that relate to it.
- **Coordination** is the rest of the month: what sessions linked to no ticket spent,
  such as a lead planning and answering, so it and the tasks add up to the month.

Turns on a model without a price add nothing anywhere: Factory records only priced
costs. Every figure is in integer micro-dollars and approximate, as Factory's are.

The beta package is imported inside each function, so the server loads it on the first
spend read rather than at startup.
"""

from __future__ import annotations

import datetime
import threading
import time
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from omnigent.factory.runtime import FactoryRuntime
    from omnigent.server.omni_agents import OmniAgent


#: Most other agents' boards whose cost one spend read brings back to the tasks here.
VIA_BOARDS_MAX = 20
#: Seconds a board's task costs are reused for, about as often as costs are written.
BOARD_COSTS_SECONDS = 30.0


def month_window(now: float) -> tuple[str, int, int]:
    """The current UTC month as ``YYYY-MM``, with its first day and today as epoch days."""
    today = datetime.datetime.fromtimestamp(now, tz=datetime.UTC).date()
    first = today.replace(day=1)
    epoch = datetime.date(1970, 1, 1)
    return f"{today:%Y-%m}", (first - epoch).days, (today - epoch).days


def month_spend(factory: FactoryRuntime, project_id: str, *, now: float) -> dict[str, Any]:
    """The project's spend from the first UTC day of this month through today."""
    return month_spends(factory, [project_id], now=now)[project_id]


def month_spends(
    factory: FactoryRuntime, project_ids: Sequence[str], *, now: float
) -> dict[str, dict[str, Any]]:
    """:func:`month_spend` for each of *project_ids*, their totals read together."""
    from omnigent.factory.beta import cost

    month, first_day, today = month_window(now)
    window = {"month": month, "first_day": first_day, "last_day": today}
    if len(project_ids) > 1:
        # Each project's gate check is then answered from what this read for all of them.
        factory.refresh_project_gates(project_ids)
    # Factory records spend only for projects it's on for.
    tracked = [project_id for project_id in project_ids if factory.beta_open(project_id)]
    totals = (
        cost.spend_many(factory.beta, tracked, days=today - first_day + 1, now=now)
        if tracked
        else {}
    )
    return {
        project_id: {
            **window,
            "tracked": True,
            "spent_micros": totals[project_id]["total_micros"],
            "approximation_reasons": totals[project_id]["approximation_reasons"],
        }
        if project_id in totals
        else {**window, "tracked": False, "spent_micros": 0, "approximation_reasons": []}
        for project_id in project_ids
    }


def task_costs(factory: FactoryRuntime, project_id: str, *, now: float) -> dict[str, Any]:
    """Each task's cost this month; see :func:`_task_costs`."""
    return _task_costs(factory, project_id, now=now)[0]


def _task_costs(
    factory: FactoryRuntime, project_id: str, *, now: float
) -> tuple[dict[str, Any], dict[str, int]]:
    """Each task's cost this month, or ``status`` saying why not, with each ticket's own.

    A ticket labeled as a task keeps its own cost. Any other ticket's cost goes to the
    tasks on this project it relates to, shared evenly; one that relates to no task is
    a task of its own, as the Tasks list shows it. A deleted ticket's cost is left out,
    so it counts as Coordination.
    """
    from omnigent.factory.beta import cost
    from omnigent.omni_agents.scope import is_task

    _, first_day, today = month_window(now)
    days = today - first_day + 1
    if not factory.beta_open(project_id):
        return {"status": "untracked", "days": days, "by_task": {}}, {}
    by_ticket, unreadable = cost.ticket_spend(factory.beta, project_id, first_day, today)
    tickets = factory.tickets.get_tickets(project_id, sorted(by_ticket)) if by_ticket else {}
    by_task: dict[str, int] = {}
    for ticket_id, micros in by_ticket.items():
        ticket = tickets.get(ticket_id)
        if ticket is None:
            continue
        tasks = (
            []
            if is_task(ticket)
            else [
                related
                for related in dict.fromkeys(ticket.related_ids)
                if (task := tickets.get(related) or _ticket(factory, project_id, related))
                is not None
                and is_task(task)
            ]
        )
        for task_id, share in zip(
            tasks or [ticket_id], cost.split(micros, len(tasks) or 1), strict=True
        ):
            by_task[task_id] = by_task.get(task_id, 0) + share
    return {
        "status": "ready",
        "days": days,
        "partial": bool(unreadable),
        "by_task": by_task,
    }, by_ticket


def via_costs(
    factory: FactoryRuntime, project_id: str, reader: str | None, *, now: float
) -> dict[str, list[dict[str, Any]]]:
    """What other agents paid for this project's tasks, by task, as *reader* may see it.

    A task's sub-task on another agent's board is work that agent does, so its sessions
    count against that agent's own spend and limit, never this project's. Its cost is
    listed under the task with the agent that paid, one entry per agent; ``micros`` is
    ``None`` while that board's spend isn't tracked. A board *reader* can't
    read is left out, as its sub-tasks are hidden from them on the task.

    A sub-task is a child of the task or the receiver of a hand-off the server sent for
    it, each counted once. It covers the tasks among the project's most recently updated tickets,
    as the Tasks list does.
    """
    from omnigent.factory.global_tasks import TASKS_READ_MAX
    from omnigent.omni_agents.hand_off_link import linked_receiver
    from omnigent.omni_agents.scope import is_task

    if reader is None:
        return {}
    wanted: dict[str, list[tuple[str, str]]] = {}
    for ticket, family in factory.tickets.list_recent_families_across(
        [project_id], limit=TASKS_READ_MAX
    ):
        if not is_task(ticket):
            continue
        # A hand-off's receiver is linked by label, not as a child; a ticket linked both
        # ways is listed once.
        refs = [(ref.project_id, ref.ticket_id) for ref in family.children]
        receiver = linked_receiver(factory, ticket)
        refs += [(receiver.project_id, receiver.id)] if receiver is not None else []
        for ref_project_id, ref_ticket_id in dict.fromkeys(refs):
            if ref_project_id != project_id:
                wanted.setdefault(ref_project_id, []).append((ticket.id, ref_ticket_id))
    by_task: dict[str, dict[str, dict[str, Any]]] = {}
    shown = 0
    for board_id in sorted(wanted):
        if shown >= VIA_BOARDS_MAX:
            break
        board = factory.project(board_id, refresh_gate=False)
        if (
            board is None
            or factory.project_level(board, reader) is None
            or not factory.beta_open(board_id)
        ):
            continue
        shown += 1
        costs = _board_costs(factory, board_id, now=now)
        for task_id, child_id in wanted[board_id]:
            entry = by_task.setdefault(task_id, {}).setdefault(
                board_id, {"agent_id": board_id, "agent_name": board.name, "micros": None}
            )
            if costs is not None:
                entry["micros"] = (entry["micros"] or 0) + _child_cost(costs, child_id)
    return {task_id: list(paid.values()) for task_id, paid in by_task.items()}


def _child_cost(costs: tuple[dict[str, int], dict[str, int]], child_id: str) -> int:
    """A sub-task's cost on its board: as a task there, or its own when it isn't one."""
    by_task, by_ticket = costs
    return by_task[child_id] if child_id in by_task else by_ticket.get(child_id, 0)


#: Each board's task and ticket costs, with when they were read.
_board_cache: dict[str, tuple[float, tuple[dict[str, int], dict[str, int]]]] = {}
_board_cache_lock = threading.Lock()


def _board_costs(
    factory: FactoryRuntime, board_id: str, *, now: float
) -> tuple[dict[str, int], dict[str, int]] | None:
    """A board's task and ticket costs this month, or ``None`` when they aren't tracked.

    They're reused for :data:`BOARD_COSTS_SECONDS`, so however often the agents a board
    works for are polled, it's read about once per cost write.
    """
    with _board_cache_lock:
        cached = _board_cache.get(board_id)
    if cached is not None and 0 <= now - cached[0] < BOARD_COSTS_SECONDS:
        return cached[1]
    view, by_ticket = _task_costs(factory, board_id, now=now)
    if view["status"] != "ready":
        return None
    costs = (view["by_task"], by_ticket)
    with _board_cache_lock:
        _board_cache[board_id] = (now, costs)
    return costs


def _ticket(factory: FactoryRuntime, project_id: str, ticket_id: str) -> Any:
    return factory.tickets.get_ticket(project_id, ticket_id)


def agent_spend(
    factory: FactoryRuntime | None,
    agent: OmniAgent,
    *,
    now: float | None = None,
    reader: str | None = None,
) -> dict[str, Any]:
    """The agent's spend view: this month against its limit, and each task's cost.

    ``tasks.coordination_micros`` is the rest of the month, so it and the tasks' costs
    add up to ``spent_micros``. ``tasks.via`` lists, by task, what other agents paid for
    its sub-tasks on their boards, as *reader* may see it (see :func:`via_costs`); none
    of it is in this agent's month.
    """
    now = time.time() if now is None else now
    limit = agent.monthly_limit_micros
    if factory is None:
        month = month_window(now)
        spent: dict[str, Any] = {
            "month": month[0],
            "first_day": month[1],
            "last_day": month[2],
            "tracked": False,
            "spent_micros": 0,
            "approximation_reasons": [],
        }
        tasks: dict[str, Any] = {
            "status": "untracked",
            "days": month[2] - month[1] + 1,
            "by_task": {},
            "coordination_micros": 0,
            "via": {},
        }
    else:
        # The tasks are read first: a ticket's charge is written after its day total, so
        # the month read next includes every charge read here.
        tasks = task_costs(factory, agent.id, now=now)
        spent = month_spend(factory, agent.id, now=now)
        tasks["coordination_micros"] = max(
            spent["spent_micros"] - sum(tasks["by_task"].values()), 0
        )
        tasks["via"] = via_costs(factory, agent.id, reader, now=now)
    return {
        "object": "omni_agent.spend",
        "agent_id": agent.id,
        "unit": "micro_usd",
        **spent,
        "limit_micros": limit,
        "remaining_micros": None if limit is None else max(limit - spent["spent_micros"], 0),
        "over_limit": limit is not None and spent["spent_micros"] >= limit,
        "approximate": True,
        "tasks": tasks,
    }


def format_usd(micros: int) -> str:
    """``$312``, ``$4.50``, or ``<$0.01`` for a cost too small to show in cents."""
    if 0 < micros < 10_000:
        return "<$0.01"
    # Halves round up, as the web UI's Math.round does.
    cents = (micros + 5_000) // 10_000
    if cents % 100 == 0 or cents >= 10_000:
        return f"${(cents + 50) // 100:,}"
    return f"${cents / 100:,.2f}"


def spend_summary(view: dict[str, Any]) -> str:
    """The one line people see: "$312 of $500 this month", or "$312 this month"."""
    if not view["tracked"]:
        return "Spend isn't tracked until this agent's board is on."
    spent = format_usd(view["spent_micros"])
    limit = view["limit_micros"]
    line = f"{spent} this month" if limit is None else f"{spent} of {format_usd(limit)} this month"
    if view["over_limit"]:
        line += " (at or over the limit)"
    return line


def unflushed_spend(factory: FactoryRuntime, project_id: str, *, now: float) -> int:
    """This month's cost on *project_id* still in the cost buffer, which a limit counts
    before the buffer is next written."""
    from omnigent.factory.beta import cost

    _, first_day, today = month_window(now)
    return cost.pending(factory, project_id, first_day, today)
