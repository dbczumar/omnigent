"""The board summary counts only the tasks really running, and names what the others wait on.

A stage count alone reads a task held on a question, stuck, or marked done with no pull
request as in flight. The summary an agent reads answers each group from the Tasks list's
own rows, so the count and the blocker it names are the ones the list shows.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from omnigent.factory import in_flight as in_flight_module
from omnigent.factory import tickets
from omnigent.factory.access import FactoryCaller
from omnigent.factory.in_flight import in_flight
from omnigent.factory.stages import DONE
from omnigent.factory.stall import NEEDS_HUMAN_LABEL
from omnigent.factory.sub_tasks import STUCK_LABEL
from omnigent.factory.ticket_store import EventActor
from omnigent.factory.tools import _board_summary, _with_work
from omnigent.server.auth import LEVEL_MANAGE
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.server.routes.test_factory_identity_sessions import (  # noqa: F401 -- shared fixture
    ALICE,
    client_for,
)
from tests.server.test_omni_hand_off_link import _boards, _stages

#: The stage an open task sits in once work has begun; the first stage is not started.
_IN_PROGRESS = 1


def _task(factory: Any, db_uri: str, board: str, stage: int | str, labels: Any = ()) -> Any:
    """A task in stage *stage*, or in the board's done end stage for ``"done"``."""
    if stage == "done":
        stage_id = next(end.id for end in _stages(db_uri, board).end_stages if end.outcome == DONE)
    else:
        stage_id = _stages(db_uri, board).stages[stage].id
    return factory.tickets.create_ticket(
        board,
        title=f"Task {uuid.uuid4().hex[:6]}",
        description="",
        actor=EventActor(user_id=ALICE),
        requested_by=ALICE,
        stage_id=stage_id,
        labels=list(labels),
    )


def _caller(db_uri: str, board: str) -> FactoryCaller:
    project = SqlAlchemyProjectStore(db_uri).get(board, user_id=ALICE)
    assert project is not None
    return FactoryCaller(ALICE, project, LEVEL_MANAGE)


@pytest.mark.asyncio
async def test_summary_counts_only_the_task_really_running(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    _omni_id, builder_id = await _boards(client, db_uri)
    running = _task(factory, db_uri, builder_id, _IN_PROGRESS)
    _task(factory, db_uri, builder_id, "done")
    _task(factory, db_uri, builder_id, _IN_PROGRESS, [{"key": NEEDS_HUMAN_LABEL, "value": ""}])
    _task(factory, db_uri, builder_id, _IN_PROGRESS, [{"key": STUCK_LABEL, "value": "stalled"}])

    summary = in_flight(factory, _caller(db_uri, builder_id))

    assert summary["in_flight"]["count"] == 1
    assert summary["in_flight"]["numbers"] == [running.number]
    assert summary["held"]["count"] == 1
    assert summary["stale"]["count"] == 1
    assert summary["done_without_pr"]["count"] == 1


@pytest.mark.asyncio
async def test_held_tasks_name_their_blocker_once(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    _omni_id, builder_id = await _boards(client, db_uri)
    for _ in range(3):
        _task(factory, db_uri, builder_id, _IN_PROGRESS, [{"key": NEEDS_HUMAN_LABEL, "value": ""}])

    summary = in_flight(factory, _caller(db_uri, builder_id))

    assert summary["in_flight"]["count"] == 0
    assert summary["held"]["count"] == 3
    assert [blocker["count"] for blocker in summary["held"]["blockers"]] == [3]


@pytest.mark.asyncio
async def test_done_task_with_a_pull_request_is_not_unshipped(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    _omni_id, builder_id = await _boards(client, db_uri)
    shipped = _task(factory, db_uri, builder_id, "done")
    unshipped = _task(factory, db_uri, builder_id, "done")
    caller = _caller(db_uri, builder_id)
    real_pull_requests = in_flight_module.pull_requests

    def with_one_pull_request(factory: Any, caller: Any, ticket_id: str, **kwargs: Any) -> Any:
        """The pull request read, answering that only *shipped* has a pull request."""
        if ticket_id == shipped.id:
            return {"data": [{"url": "pr"}], "next_cursor": None}
        return real_pull_requests(factory, caller, ticket_id, **kwargs)

    monkeypatch.setattr(in_flight_module, "pull_requests", with_one_pull_request)

    summary = in_flight(factory, caller)

    assert summary["done_without_pr"]["numbers"] == [unshipped.number]


@pytest.mark.asyncio
async def test_board_summary_tool_carries_in_flight_with_the_stage_counts(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    _omni_id, builder_id = await _boards(client, db_uri)
    _task(factory, db_uri, builder_id, _IN_PROGRESS, [{"key": NEEDS_HUMAN_LABEL, "value": ""}])

    result = _board_summary(factory, _caller(db_uri, builder_id))

    assert "stages" in result
    assert result["in_flight"]["count"] == 0
    assert result["held"]["count"] == 1


@pytest.mark.asyncio
async def test_ticket_list_and_search_rows_say_what_each_task_is_doing(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """An agent counting from a listing, not the summary, still tells running work apart."""
    client = client_for("factory")
    factory = client._transport.app.state.factory
    _omni_id, builder_id = await _boards(client, db_uri)
    running = _task(factory, db_uri, builder_id, _IN_PROGRESS)
    held = _task(
        factory, db_uri, builder_id, _IN_PROGRESS, [{"key": NEEDS_HUMAN_LABEL, "value": ""}]
    )
    stale = _task(
        factory, db_uri, builder_id, _IN_PROGRESS, [{"key": STUCK_LABEL, "value": "stalled"}]
    )
    unshipped = _task(factory, db_uri, builder_id, "done")
    caller = _caller(db_uri, builder_id)
    expected = {
        running.id: "running",
        held.id: "held",
        stale.id: "stale",
        unshipped.id: "done_without_pr",
    }

    listed = _with_work(tickets.list_tickets)(factory, caller)
    searched = _with_work(tickets.search_tickets)(factory, caller, "Task")

    assert {row["id"]: row.get("work") for row in listed["data"]} == expected
    assert {row["id"]: row.get("work") for row in searched["data"]} == expected


@pytest.mark.asyncio
async def test_a_done_task_whose_link_may_be_on_a_later_page_isnt_called_unshipped(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    _omni_id, builder_id = await _boards(client, db_uri)
    busy = _task(factory, db_uri, builder_id, "done")

    def more_outputs_to_read(factory: Any, caller: Any, ticket_id: str, **kwargs: Any) -> Any:
        """A first page of outputs with no link on it, and more pages after it."""
        return {"data": [], "next_cursor": "later"}

    monkeypatch.setattr(in_flight_module, "pull_requests", more_outputs_to_read)

    listed = _with_work(tickets.list_tickets)(factory, _caller(db_uri, builder_id))

    [row] = [row for row in listed["data"] if row["id"] == busy.id]
    assert "work" not in row


@pytest.mark.asyncio
async def test_a_listing_still_answers_when_its_tasks_work_cant_be_read(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    _omni_id, builder_id = await _boards(client, db_uri)
    task = _task(factory, db_uri, builder_id, _IN_PROGRESS)

    def unreadable(*args: Any, **kwargs: Any) -> Any:
        """The Tasks list read, failing as a store outage would."""
        raise RuntimeError("store down")

    monkeypatch.setattr(in_flight_module, "list_tasks", unreadable)

    listed = _with_work(tickets.list_tickets)(factory, _caller(db_uri, builder_id))

    assert [row["id"] for row in listed["data"]] == [task.id]
    assert "work" not in listed["data"][0]
