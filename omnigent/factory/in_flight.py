"""What a board's open and finished tasks are doing, as the Tasks list decides it.

A stage count can't tell a task that is running from one held on an open question, stuck,
or marked done with nothing shipped. This answers each group from the Tasks list's own rows,
so the count an agent reports is the same rule the list and the sidebar use.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from omnigent.factory.access import FactoryCaller
from omnigent.factory.global_tasks import list_tasks
from omnigent.factory.runtime import FactoryRuntime
from omnigent.factory.tickets import pull_requests
from omnigent.server.auth import LEVEL_MANAGE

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


def in_flight(factory: FactoryRuntime, caller: FactoryCaller) -> dict[str, Any]:
    """Tasks on *caller*'s board, grouped: ``in_flight`` really running, ``held`` on an open
    question (each distinct question named once, with its tasks), ``stale`` open and stuck
    without a question, and ``done_without_pr`` finished, not cancelled, with no pull request.

    Only a Manager sees every task on the board; anyone else counts the tasks they asked for.
    """
    listed = list_tasks(
        factory,
        caller.user_id,
        project_id=caller.project.id,
        agent_filter="all",
        done_days=7,
        own_board=True,
    )
    rows = [row for row in listed["data"] if row["project_id"] == caller.project.id]
    if caller.level < LEVEL_MANAGE:
        rows = [row for row in rows if row["mine"]]
    open_rows = [row for row in rows if row["state"] != "done"]
    running = [row for row in open_rows if row["spinning"]]
    held = [
        row
        for row in open_rows
        if not row["spinning"] and (row["ask"] is not None or row["needs_human"] is not None)
    ]
    held_ids = {row["id"] for row in held}
    stale = [
        row
        for row in open_rows
        if not row["spinning"] and row["stuck"] and row["id"] not in held_ids
    ]
    by_question: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in held:
        by_question[_question(row)].append(row)
    blockers = [
        {"question": question, **_numbers(group)}
        for question, group in sorted(
            by_question.items(),
            key=lambda item: max(row["number"] for row in item[1]),
            reverse=True,
        )
    ]
    unshipped = []
    finished = sorted(
        (row for row in rows if row["state"] == "done" and not row["canceled"]),
        key=lambda row: row["number"],
        reverse=True,
    )
    for row in finished[:DONE_READ_MAX]:
        if not pull_requests(factory, caller, row["id"])["data"]:
            unshipped.append(row)
    return {
        "in_flight": _numbers(running),
        "held": {**_numbers(held), "blockers": blockers},
        "stale": _numbers(stale),
        "done_without_pr": _numbers(unshipped),
    }
