"""A task's question about one sub-task closes once that sub-task is done, and nothing
later shows it as open again."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from omnigent.factory import ticket_store
from omnigent.omni_agents.task_briefs import TaskBriefs
from tests.server.routes.test_factory_routes import (  # noqa: F401 -- shared fixture
    AS_ALICE,
    _from_agent,
    _project,
    server,
)
from tests.server.routes.test_task_sub_tasks import (
    _agent_board,
    _patch,
    _ticket,
    _ticket_view,
)
from tests.server.test_project_access_provider import ALICE

pytestmark = pytest.mark.asyncio


class _Clock:
    """The ticket store's clock, moved by hand so "before Done" and "after Done" are exact."""

    def __init__(self) -> None:
        self.now = 1_800_000_000

    def __call__(self) -> int:
        return self.now


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    fake = _Clock()
    monkeypatch.setattr(ticket_store, "now_epoch", fake)
    return fake


async def _task_with(
    client: httpx.AsyncClient, db_uri: str, *titles: str
) -> tuple[str, str, list[tuple[str, int]]]:
    """A task on an agent board and its sub-tasks: the board, the task, each (id, number)."""
    board = await _project(client, db_uri)
    _agent_board(db_uri, board)
    task = await _ticket(client, board, "Usage page polish")
    children = []
    for title in titles:
        child = await _ticket(client, board, title)
        placed = await client.put(
            f"/v1/projects/{board}/tickets/{task}/children",
            headers=AS_ALICE,
            json={"child_ticket_id": child, "child_project_id": board},
        )
        assert placed.status_code == 200, placed.text
        children.append((child, (await _ticket_view(client, board, child))["number"]))
    return board, task, children


async def _agent_asks(
    client: httpx.AsyncClient, db_uri: str, board: str, task: str, question: str
) -> None:
    await _patch(
        client,
        board,
        task,
        # Each sub-task's question is its own, not one another ticket already asks.
        {
            "add_labels": [
                {"key": "needs-human", "value": question},
                {"key": "separate-question", "value": ""},
            ]
        },
        headers=_from_agent(db_uri, ALICE),
    )


async def _cited_as_open(
    client: httpx.AsyncClient, board: str, task: str, cited: str
) -> list[str]:
    """Every place the task still shows a question naming *cited*."""
    view = await _ticket_view(client, board, task)
    found = []
    ask = view.get("ask")
    if ask is not None and cited in (ask.get("question") or ""):
        found.append(f"open ask: {ask['question']}")
    labels = {label["key"]: label.get("value", "") for label in view["labels"]}
    if cited in labels.get("needs-human", ""):
        found.append(f"needs-human: {labels['needs-human']}")
    if view["latest_update"].startswith("Question") and cited in view["latest_update"]:
        found.append(f"latest update: {view['latest_update']}")
    return found


async def test_a_question_about_a_sub_task_closes_when_it_is_done_and_stuck_never_reposts_it(
    server: Any,  # noqa: F811
    db_uri: str,
    clock: _Clock,
) -> None:
    """Guards that a task's question relaying its sub-task's own closes once the sub-task's
    is answered and it's done, and that flagging the task Stuck shows no question citing it."""
    client, _provider, app = await server("factory")
    briefs = TaskBriefs(app.state.factory)
    board, task, [(shipping, number), _] = await _task_with(
        client, db_uri, "Ship the usage page", "Polish the chart"
    )
    # The sub-task's worker asks, and the task relays that question as its own.
    await _agent_asks(client, db_uri, board, shipping, "PR #315 isn't merged. Merge it?")
    question = f"T-{number}: PR #315 is open and tested but isn't merged. Merge it?"
    await _agent_asks(client, db_uri, board, task, question)
    await briefs.heard(board, task)
    assert (await _ticket_view(client, board, task))["latest_update"] == f"Question: {question}"

    clock.now += 60
    await _patch(client, board, shipping, {"remove_labels": ["needs-human"]})
    await _patch(client, board, shipping, {"stage_id": "done"})
    await briefs.heard(board, shipping)

    view = await _ticket_view(client, board, task)
    assert view["ask"] is None
    assert view["latest_update"] == "1 of 2 sub-tasks done. Next: “Polish the chart”."
    closed = [
        event["payload"]["text"]
        for event in (
            await client.get(f"/v1/projects/{board}/tickets/{task}/events", headers=AS_ALICE)
        ).json()["data"]
        if isinstance(event["payload"].get("text"), str)
    ]
    assert f"Closed the question: T-{number}, which it asked about, is done." in closed

    # The Stuck flag a restarted worker gets is a label write, which reads the task again.
    clock.now += 4 * 3600
    await _patch(client, board, task, {"add_labels": [{"key": "stuck", "value": "worker down"}]})
    await briefs.heard(board, task)
    assert await _cited_as_open(client, board, task, f"T-{number}") == []
    assert await _cited_as_open(client, board, task, "#315") == []


async def test_a_question_stays_while_its_sub_task_is_open(
    server: Any,  # noqa: F811
    db_uri: str,
    clock: _Clock,
) -> None:
    """Guards that a question about a sub-task still being worked on stays open."""
    client, _provider, app = await server("factory")
    briefs = TaskBriefs(app.state.factory)
    board, task, [(working, number), _] = await _task_with(client, db_uri, "Ship", "Polish")
    await _agent_asks(client, db_uri, board, task, f"Should T-{number} wait for the review?")
    clock.now += 60
    await _patch(client, board, working, {"stage_id": "review"})
    await briefs.heard(board, working)
    view = await _ticket_view(client, board, task)
    assert view["ask"]["question"] == f"Should T-{number} wait for the review?"


async def test_a_question_citing_two_tickets_stays_when_only_one_is_done(
    server: Any,  # noqa: F811
    db_uri: str,
    clock: _Clock,
) -> None:
    """Guards that a question naming two sub-tasks isn't settled by one finishing."""
    client, _provider, app = await server("factory")
    briefs = TaskBriefs(app.state.factory)
    board, task, [(first, one), (_second, two)] = await _task_with(
        client, db_uri, "Ship", "Polish"
    )
    question = f"T-{one}: PR #315 isn't merged. T-{two}: holding its PR until it is. Merge?"
    await _agent_asks(client, db_uri, board, task, question)
    clock.now += 60
    await _patch(client, board, first, {"stage_id": "done"})
    await briefs.heard(board, first)
    assert (await _ticket_view(client, board, task))["ask"]["question"] == question


async def test_a_question_asked_after_its_sub_task_was_done_stays(
    server: Any,  # noqa: F811
    db_uri: str,
    clock: _Clock,
) -> None:
    """Guards that a question about finished work, such as whether to deploy it, waits
    for its answer."""
    client, _provider, app = await server("factory")
    briefs = TaskBriefs(app.state.factory)
    board, task, [(shipped, number), _] = await _task_with(client, db_uri, "Ship", "Polish")
    await _patch(client, board, shipped, {"stage_id": "done"})
    await briefs.heard(board, shipped)
    clock.now += 60
    await _agent_asks(client, db_uri, board, task, f"T-{number} is done; should I deploy it?")
    await briefs.heard(board, task)
    clock.now += 60
    await _patch(client, board, task, {"add_labels": [{"key": "stuck", "value": "worker down"}]})
    await briefs.heard(board, task)
    view = await _ticket_view(client, board, task)
    assert view["ask"]["question"] == f"T-{number} is done; should I deploy it?"


async def test_a_question_about_another_boards_ticket_stays(
    server: Any,  # noqa: F811
    db_uri: str,
    clock: _Clock,
) -> None:
    """Guards that a sub-task sharing a number with another board's ticket doesn't
    settle a question about that ticket."""
    client, _provider, app = await server("factory")
    briefs = TaskBriefs(app.state.factory)
    board, task, [(first, one), _] = await _task_with(client, db_uri, "Ship", "Polish")
    question = f"OAB T-{one}: PR #315 isn't merged. Merge it?"
    await _agent_asks(client, db_uri, board, task, question)
    clock.now += 60
    await _patch(client, board, first, {"stage_id": "done"})
    await briefs.heard(board, first)
    assert (await _ticket_view(client, board, task))["ask"]["question"] == question


async def test_a_question_of_the_tasks_own_stays_when_its_sub_task_is_done(
    server: Any,  # noqa: F811
    db_uri: str,
    clock: _Clock,
) -> None:
    """Guards that a question about what comes after a sub-task, not relayed from it,
    waits for its answer once the sub-task is done."""
    client, _provider, app = await server("factory")
    briefs = TaskBriefs(app.state.factory)
    board, task, [(first, one), _] = await _task_with(client, db_uri, "Ship", "Polish")
    question = f"May I open a follow-up PR after T-{one} lands?"
    await _agent_asks(client, db_uri, board, task, question)
    clock.now += 60
    await _patch(client, board, first, {"stage_id": "done"})
    await briefs.heard(board, first)
    assert (await _ticket_view(client, board, task))["ask"]["question"] == question
