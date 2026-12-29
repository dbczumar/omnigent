"""An agent's spend: this month's total against its optional limit, and each task's cost.

Both come from Factory's spend records for the agent's project, so every session on
the project counts: the owner's and teammates' chats, the leads and the workers.

- **This month** adds up the project's daily cost totals (:func:`omnigent.factory.beta.cost.spend`)
  from the first UTC day of the current month through today. It is as fresh as the
  last cost flush, about half a minute.
- **A task's cost** reads Factory's spend attribution by ticket
  (:mod:`omnigent.factory.beta.attribution_snapshot`), which shares each session's
  daily cost among the tickets it worked on. A task is charged for its own ticket and
  for the tickets that relate to it. The attribution is a snapshot that an Editor
  refreshes, so it can lag; :func:`refresh_task_costs` builds it.

Turns on a model without a price add nothing anywhere: Factory records only priced
costs. Every figure is in integer micro-dollars and approximate, as Factory's are.

The beta package is imported inside each function, so the server loads it on the first
spend read rather than at startup.
"""

from __future__ import annotations

import contextvars
import datetime
import logging
import threading
import time
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from omnigent.factory.runtime import FactoryRuntime
    from omnigent.server.omni_agents import OmniAgent

_logger = logging.getLogger(__name__)

#: Days of attribution a task's cost covers, counting today.
TASK_COST_DAYS = 90
#: A task-cost snapshot older than this is rebuilt when the owner looks at spend.
TASK_COST_STALE_SECONDS = 5 * 60
#: Most refresh phases one rebuild runs; each phase is bounded by Factory's clock.
REFRESH_PHASES_MAX = 200
#: Most attribution pages one read takes, at the store's page size.
TASK_COST_PAGES_MAX = 20
_PAGE = 100
#: Most other agents' boards whose cost one spend read brings back to the tasks here.
VIA_BOARDS_MAX = 20

_refreshing: set[str] = set()
_refreshing_lock = threading.Lock()


def month_window(now: float) -> tuple[str, int, int]:
    """The current UTC month as ``YYYY-MM``, with its first day and today as epoch days."""
    today = datetime.datetime.fromtimestamp(now, tz=datetime.UTC).date()
    first = today.replace(day=1)
    epoch = datetime.date(1970, 1, 1)
    return f"{today:%Y-%m}", (first - epoch).days, (today - epoch).days


def month_spend(factory: FactoryRuntime, project_id: str, *, now: float) -> dict[str, Any]:
    """The project's spend from the first UTC day of this month through today."""
    from omnigent.factory.beta import cost

    month, first_day, today = month_window(now)
    window = {"month": month, "first_day": first_day, "last_day": today}
    if not factory.beta_open(project_id):
        # Factory records spend only for projects it's on for.
        return {**window, "tracked": False, "spent_micros": 0, "approximation_reasons": []}
    total = cost.spend(factory.beta, project_id, days=today - first_day + 1, now=now)
    return {
        **window,
        "tracked": True,
        "spent_micros": total["total_micros"],
        "approximation_reasons": total["approximation_reasons"],
    }


def _split(micros: int, ways: int) -> list[int]:
    """*micros* in *ways* whole shares that add back up to it."""
    share, rest = divmod(micros, ways)
    return [share + (1 if index < rest else 0) for index in range(ways)]


def task_costs(factory: FactoryRuntime, project_id: str) -> dict[str, Any]:
    """Each task's cost from the latest attribution snapshot, or ``status`` saying why not.

    A ticket labeled as a task keeps its own cost. Any other ticket's cost goes to the
    tasks on this project it relates to, shared evenly; one that relates to no task is
    a task of its own, as the Tasks list shows it.
    """
    from omnigent.factory.beta import attribution_snapshot
    from omnigent.omni_agents.scope import is_task

    if not factory.beta_open(project_id):
        return {"status": "untracked", "days": TASK_COST_DAYS, "by_task": {}}
    # A rebuild that swaps the snapshot mid-read fails the next page; start over once.
    for attempt in range(2):
        by_ticket: dict[str, int] = {}
        after: str | None = None
        page: dict[str, Any] = {}
        try:
            for _ in range(TASK_COST_PAGES_MAX):
                page = attribution_snapshot.read_snapshot(
                    factory,
                    project_id,
                    dimension="ticket",
                    days=TASK_COST_DAYS,
                    after=after,
                    limit=_PAGE,
                )
                for item in page["items"]:
                    by_ticket[item["ticket_id"]] = item["micros"]
                if (after := page["next_cursor"]) is None:
                    break
            break
        except attribution_snapshot.SnapshotUnavailable:
            if attempt or after is None:
                return {"status": "not_calculated", "days": TASK_COST_DAYS, "by_task": {}}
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
            tasks or [ticket_id], _split(micros, len(tasks) or 1), strict=True
        ):
            by_task[task_id] = by_task.get(task_id, 0) + share
    return {
        "status": "ready",
        "days": TASK_COST_DAYS,
        "as_of": page.get("as_of"),
        "partial": bool(page.get("partial")) or after is not None,
        "by_task": by_task,
    }


def via_costs(factory: FactoryRuntime, project_id: str) -> dict[str, Any]:
    """What other agents paid for this project's tasks, by task: ``{"by_task", "boards"}``.

    A task's milestone on another agent's board is work that agent does, so its sessions
    count against that agent's own spend and limit, never this project's. Its cost comes
    from that board's task costs and is listed under the task with the agent that paid,
    one entry per agent: ``micros`` is ``None`` while that board's snapshot isn't built.
    ``boards`` names the boards read, so their snapshots can be refreshed too.
    """
    from omnigent.factory.global_tasks import TASKS_READ_MAX
    from omnigent.omni_agents.scope import is_task

    wanted: dict[str, list[tuple[str, str]]] = {}
    for ticket, family in factory.tickets.list_recent_families_across(
        [project_id], limit=TASKS_READ_MAX
    ):
        if not is_task(ticket):
            continue
        for ref in family.children:
            if ref.project_id != project_id:
                wanted.setdefault(ref.project_id, []).append((ticket.id, ref.ticket_id))
    by_task: dict[str, dict[str, dict[str, Any]]] = {}
    boards: list[str] = []
    for board_id in sorted(wanted)[:VIA_BOARDS_MAX]:
        board = factory.project(board_id, refresh_gate=False)
        if board is None or not factory.beta_open(board_id):
            continue
        boards.append(board_id)
        costs = task_costs(factory, board_id)
        ready = costs["status"] == "ready"
        for task_id, child_id in wanted[board_id]:
            entry = by_task.setdefault(task_id, {}).setdefault(
                board_id, {"agent_id": board_id, "agent_name": board.name, "micros": None}
            )
            if ready:
                entry["micros"] = (entry["micros"] or 0) + costs["by_task"].get(child_id, 0)
    return {
        "by_task": {task_id: list(paid.values()) for task_id, paid in by_task.items()},
        "boards": boards,
    }


def _ticket(factory: FactoryRuntime, project_id: str, ticket_id: str) -> Any:
    return factory.tickets.get_ticket(project_id, ticket_id)


def refresh_task_costs(factory: FactoryRuntime, project_id: str) -> bool:
    """Run attribution refresh phases until a snapshot finishes; ``True`` once one does.

    The caller owns the Editor gate, as for Factory's own refresh route.
    """
    from omnigent.factory.beta import attribution_snapshot

    for _ in range(REFRESH_PHASES_MAX):
        try:
            progress = attribution_snapshot.refresh_snapshot(
                factory, project_id, days=TASK_COST_DAYS
            )
        except attribution_snapshot.SnapshotRefreshConflict:
            return False
        if progress["complete"]:
            return True
    return False


def _snapshot_age(factory: FactoryRuntime, project_id: str, now: float) -> float | None:
    """Seconds since the task-cost snapshot was built, or ``None`` with none built yet."""
    from omnigent.factory.beta import attribution_snapshot
    from omnigent.factory.beta.store import BetaStoreError

    try:
        saved = factory.beta.get_doc(
            project_id, attribution_snapshot.HEAD_KIND, str(TASK_COST_DAYS)
        )
    except BetaStoreError:
        return None
    as_of = saved.payload.get("as_of") if saved is not None else None
    return now - as_of if isinstance(as_of, int | float) else None


def refresh_if_stale(factory: FactoryRuntime, project_id: str, *, now: float) -> bool:
    """Start rebuilding a missing or stale task-cost snapshot in the background.

    Returns whether a rebuild started. One runs per project at a time; Factory's lease
    also keeps two servers from building the same one.
    """
    if not factory.beta_open(project_id):
        return False
    age = _snapshot_age(factory, project_id, now)
    if age is not None and age < TASK_COST_STALE_SECONDS:
        return False
    with _refreshing_lock:
        if project_id in _refreshing:
            return False
        _refreshing.add(project_id)
    context = contextvars.copy_context()

    def run() -> None:
        try:
            context.run(refresh_task_costs, factory, project_id)
        except Exception:
            _logger.exception("Couldn't refresh task costs for %s", project_id)
        finally:
            with _refreshing_lock:
                _refreshing.discard(project_id)

    threading.Thread(target=run, name="omni-agent-task-costs", daemon=True).start()
    return True


def agent_spend(
    factory: FactoryRuntime | None, agent: OmniAgent, *, now: float | None = None
) -> dict[str, Any]:
    """The agent's spend view: this month against its limit, and each task's cost.

    ``tasks.via`` lists, by task, what other agents paid for its milestones on their
    boards; none of it is in this agent's month.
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
            "days": TASK_COST_DAYS,
            "by_task": {},
            "via": {},
        }
    else:
        spent = month_spend(factory, agent.id, now=now)
        tasks = {**task_costs(factory, agent.id), "via": via_costs(factory, agent.id)["by_task"]}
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
