"""What a board's open and finished tasks are doing, as the Tasks list decides it.

A stage count can't tell a task that is running from one held on an open question, stuck,
or marked done with nothing shipped. This answers each group from the Tasks list's own rows,
so the count an agent reports is the same rule the list and the sidebar use.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from typing import Any

from omnigent.factory.access import FactoryCaller
from omnigent.factory.global_tasks import list_tasks
from omnigent.factory.runtime import FactoryRuntime
from omnigent.factory.tickets import pull_requests
from omnigent.server.auth import LEVEL_MANAGE

_logger = logging.getLogger(__name__)

#: Most task numbers any group lists; each group's count stays exact.
IN_FLIGHT_LISTED_MAX = 20
#: Most done tasks whose pull requests are read in one summary.
DONE_READ_MAX = 20
#: Longest blocking question quoted, in code points.
QUESTION_MAX_CHARS = 300


def _numbers(rows: list[dict[str, Any]]) -> dict[str, Any]:
    newest_first = sorted(rows, key=lambda row: row["number"], reverse=True)
    return {
        "count": len(rows),
        "numbers": [row["number"] for row in newest_first[:IN_FLIGHT_LISTED_MAX]],
    }


def _question(row: dict[str, Any]) -> str:
    ask = row.get("ask")
    text = (ask or {}).get("question") or row.get("needs_human") or ""
    return text[:QUESTION_MAX_CHARS]


def _board_rows(factory: FactoryRuntime, caller: FactoryCaller) -> list[dict[str, Any]]:
    listed = list_tasks(
        factory,
        caller.user_id,
        project_id=caller.project.id,
        agent_filter="all",
        done_days=7,
        own_board=True,
    )
    return [row for row in listed["data"] if row["project_id"] == caller.project.id]


def _open_work(row: dict[str, Any]) -> str:
    if row["spinning"]:
        return "running"
    if row["ask"] is not None or row["needs_human"] is not None:
        return "held"
    if row["stuck"]:
        return "stale"
    return "idle"


def _classified(
    factory: FactoryRuntime,
    caller: FactoryCaller,
    rows: list[dict[str, Any]],
    only: set[str] | None = None,
) -> dict[str, str]:
    """Each row's ``work``: an open task's ``running``, ``held``, ``stale`` or ``idle``;
    a finished one's ``canceled``, or, for the newest :data:`DONE_READ_MAX` done ones,
    ``shipped`` or ``done_without_pr``. With *only*, just the rows with those ids."""
    work: dict[str, str] = {}
    finished = []
    for row in rows:
        if only is not None and row["id"] not in only:
            continue
        if row["state"] != "done":
            work[row["id"]] = _open_work(row)
        elif row["canceled"]:
            work[row["id"]] = "canceled"
        else:
            finished.append(row)
    finished.sort(key=lambda row: row["number"], reverse=True)
    for row in finished[:DONE_READ_MAX]:
        found = pull_requests(factory, caller, row["id"])
        if found["data"]:
            work[row["id"]] = "shipped"
        elif found["next_cursor"] is None:
            work[row["id"]] = "done_without_pr"
        # Otherwise its link may sit past the first page of outputs: unknown, so left out.
    return work


def in_flight(factory: FactoryRuntime, caller: FactoryCaller) -> dict[str, Any]:
    """Tasks on *caller*'s board, grouped: ``in_flight`` really running, ``held`` on an open
    question (each distinct question named once, with its tasks), ``stale`` open and stuck
    without a question, and ``done_without_pr`` finished, not cancelled, with no pull request.

    Only a Manager sees every task on the board; anyone else counts the tasks they asked for.
    """
    rows = _board_rows(factory, caller)
    if caller.level < LEVEL_MANAGE:
        rows = [row for row in rows if row["mine"]]
    work = _classified(factory, caller, rows)
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        grouped[work.get(row["id"], "")].append(row)
    by_question: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in grouped["held"]:
        by_question[_question(row)].append(row)
    blockers = [
        {"question": question, **_numbers(group)}
        for question, group in sorted(
            by_question.items(),
            key=lambda item: max(row["number"] for row in item[1]),
            reverse=True,
        )
    ]
    return {
        "in_flight": _numbers(grouped["running"]),
        "held": {**_numbers(grouped["held"]), "blockers": blockers},
        "stale": _numbers(grouped["stale"]),
        "done_without_pr": _numbers(grouped["done_without_pr"]),
    }


def with_work(
    factory: FactoryRuntime, caller: FactoryCaller, page: dict[str, Any]
) -> dict[str, Any]:
    """*page* of tickets with each task's ``work`` (see :func:`_classified`), so a listing
    tells a running task from one held, stuck, or done with nothing shipped. A ticket the
    Tasks list doesn't carry, such as one finished over a week ago, gets none."""
    tickets = page.get("data") or []
    if not tickets:
        return page
    ids = {ticket["id"] for ticket in tickets if ticket.get("id")}
    try:
        work = _classified(factory, caller, _board_rows(factory, caller), ids)
    except Exception:
        # The listing still answers; only its tasks' work is missing.
        _logger.exception("in flight: could not read the work of %d tickets", len(ids))
        return page
    for ticket in tickets:
        state = work.get(ticket.get("id"))
        if state is not None:
            ticket["work"] = state
    return page
