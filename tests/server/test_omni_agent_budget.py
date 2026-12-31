"""An agent at its monthly limit: one heads-up near it, its team paused at it, and resuming."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator
from typing import Any

import pytest
import pytest_asyncio

from omnigent.factory.identities import router_identity
from omnigent.factory.priority import PRIORITY_URGENT
from omnigent.factory.runtime import SessionTurnEnd
from omnigent.factory.ticket_store import NOTIFICATION_SKIPPED, Ticket
from omnigent.omni_agents import budget as omni_budget
from omnigent.omni_agents.guidance import BUDGET_TOOL_NAME, TASK_TOOL_NAME
from omnigent.omni_agents.scope import TASK_LABEL_KEY
from omnigent.planes.api import TurnDeliveryRequest
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from omnigent.stores.conversation_store import PROJECT_IDENTITY_LABEL_KEY
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    HEADERS,
    client_for,  # noqa: F401
)
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_create import BOB, _omni_with_team
from tests.server.test_omni_agent_scope import _session
from tests.server.test_omni_agent_sessions import _register

LIMIT = 1_000_000


def _ticket(number: int, **fields: Any) -> Ticket:
    values: dict[str, Any] = {
        "project_id": "p",
        "id": f"t{number}",
        "title": f"T{number}",
        "description": "",
        "stage_id": "todo",
        "labels": [],
        "related_ids": [],
        "number": number,
        "created_at": number,
        "updated_at": number,
        "requested_by": "a@example.com",
        "priority": 0,
        "latest_update": "",
        "comment_count": 0,
        "next_event_position": 1,
    }
    values.update(fields)
    return Ticket(
        **{key: value for key, value in values.items() if key in Ticket.__dataclass_fields__}
    )


def test_budget_is_near_at_80_percent_and_at_it_at_the_limit() -> None:
    assert not omni_budget.Budget("2026-12", LIMIT, 799_999).near_limit
    assert omni_budget.Budget("2026-12", LIMIT, 800_000).near_limit
    assert not omni_budget.Budget("2026-12", LIMIT, 999_999).at_limit
    assert omni_budget.Budget("2026-12", LIMIT, 1_000_000).at_limit
    unlimited = omni_budget.Budget("2026-12", None, 10**12)
    assert not unlimited.near_limit and not unlimited.at_limit


def test_paused_work_resumes_urgent_first_then_by_date_and_age_taking_turns() -> None:
    """Guards the resume order: priority (Urgent first, none last), then earliest target
    date, then oldest, with requesters taking turns at each priority."""
    tickets = [
        _ticket(1, requested_by="a"),
        _ticket(2, requested_by="a"),
        _ticket(3, requested_by="a"),
        _ticket(4, requested_by="b"),
        _ticket(5, requested_by="b", priority=1),
        _ticket(6, requested_by="a", priority=1),
        _ticket(7, requested_by="c", labels=[{"key": "target-date", "value": "2027-01-02"}]),
        _ticket(8, requested_by="c", priority=4),
    ]
    order = [ticket.number for ticket in omni_budget.resume_order(tickets)]
    # Urgent (5, 6) first, oldest first; then Low (8); then none: the dated ticket first,
    # and a, b and a again rather than all of a's before b's.
    assert order == [5, 6, 8, 7, 1, 4, 2, 3]


@pytest_asyncio.fixture
async def agent(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[Any]:
    """Alice's Omni with a $1 limit, Bob as a Manager, and a running budget watch."""
    client = client_for("factory")
    app = client._transport.app
    factory = app.state.factory
    factory.start_beta_hooks()
    omni_id = await _omni_with_team(client, db_uri)
    limited = await client.patch(
        f"/v1/omni-agents/{omni_id}", json={"monthly_limit_micros": LIMIT}, headers=HEADERS
    )
    assert limited.status_code == 200, limited.text
    unregister = _register(client)
    watch = omni_budget.BudgetWatch(app, factory)
    watch.start()
    omni_budget.install(watch)
    stopped: list[str] = []

    async def stop(_request: Any, session_id: str, _user_id: str, **_kwargs: Any) -> None:
        stopped.append(session_id)

    app.state.role_session_stop = stop
    try:
        yield type(
            "Agent",
            (),
            {
                "client": client,
                "app": app,
                "factory": factory,
                "id": omni_id,
                "watch": watch,
                "stopped": stopped,
                "db_uri": db_uri,
            },
        )
    finally:
        omni_budget.install(None)
        await watch.stop()
        for undo in unregister:
            undo()
        omni_budget.forget(omni_id)


def _spend(agent: Any, conversation_id: str, usd: float) -> None:
    conversation = SqlAlchemyConversationStore(agent.db_uri).get_conversation(conversation_id)
    assert conversation is not None
    agent.factory.cost_delta(conversation, None, usd)


def _turn_end(agent: Any, session_id: str) -> None:
    conversation = SqlAlchemyConversationStore(agent.db_uri).get_conversation(session_id)
    assert conversation is not None
    agent.watch._turn_ended(SessionTurnEnd(conversation, ALICE, "completed"))


async def _settle(agent: Any) -> None:
    """Let the watch's background work finish."""
    for _ in range(200):
        if not agent.watch._tasks:
            return
        await asyncio.sleep(0.02)
    raise AssertionError("budget work didn't finish")


def _items(agent: Any) -> list[Ticket]:
    project = agent.factory.project(agent.id, refresh_gate=False)
    return omni_budget._budget_items(agent.factory, project, every_stage=True)


async def _file(agent: Any, title: str, **fields: Any) -> str:
    created = await agent.client.post(
        f"/v1/projects/{agent.id}/tickets",
        json={"title": title, "labels": [{"key": TASK_LABEL_KEY}], **fields},
        headers=HEADERS,
    )
    assert created.status_code == 200, created.text
    return created.json()["id"]


async def _tasks(agent: Any) -> dict[str, dict[str, Any]]:
    listed = await agent.client.get(
        f"/v1/factory/tasks?show=all&project={agent.id}", headers=HEADERS
    )
    assert listed.status_code == 200, listed.text
    return {row["id"]: row for row in listed.json()["data"]}


@pytest.mark.asyncio
async def test_crossing_80_percent_files_one_question_for_the_owner_and_managers(
    agent: Any,
) -> None:
    """Guards that the heads-up is filed once a month and limit, buffered spend counts, and
    it waits on the owner and Managers with the two choices."""
    worker = _session(agent.db_uri, agent.id, ALICE, role=True)[ORCHESTRATION_SOURCE_HEADER]
    _spend(agent, worker, 0.5)
    _turn_end(agent, worker)
    assert _items(agent) == []

    # Unflushed spend counts: the buffer isn't written yet.
    _spend(agent, worker, 0.35)
    _turn_end(agent, worker)
    _turn_end(agent, worker)
    (item,) = _items(agent)
    assert {
        "key": omni_budget.BUDGET_LABEL,
        "value": f"{time.strftime('%Y-%m', time.gmtime())}:{LIMIT}",
    } in item.labels
    rows = await _tasks(agent)
    row = rows[item.id]
    assert row["needs_you"] is True
    assert row["ask"]["options"] == [omni_budget.RAISE_OPTION, omni_budget.WAIT_OPTION]
    assert set(row["ask"]["responders"]) == {ALICE, BOB}
    assert item.title == "Omni is near its monthly spend limit"
    assert item.description.startswith("This agent is close to its monthly spend limit.")
    # The agent's own rule is in its guidance; the description people read leaves it out.
    assert "Agents leave it alone" not in item.description
    # The server wrote it, so its activity names the system rather than a person.
    events = await agent.client.get(
        f"/v1/projects/{agent.id}/tickets/{item.id}/events", headers=HEADERS
    )
    assert events.status_code == 200, events.text
    (created,) = [e for e in events.json()["data"] if e["kind"] == "created"]
    assert created["system"] is True
    assert created["user_id"] is None and created["session_id"] is None
    # The board is shared more widely than spend, so the question names no amounts.
    assert "near its monthly spend limit" in row["ask"]["question"]
    assert "$" not in row["ask"]["question"]
    # Not at the limit yet: nothing paused, nothing stopped.
    assert agent.stopped == []
    assert row["paused"] is None

    # A Manager's answer closes it.
    answered = await agent.client.post(
        f"/v1/projects/{agent.id}/tickets/{item.id}/comments",
        json={"text": omni_budget.WAIT_OPTION},
        headers=HEADERS,
    )
    assert answered.status_code == 200, answered.text
    await _settle(agent)
    closed = agent.factory.tickets.get_ticket(agent.id, item.id)
    assert closed is not None and closed.stage_id != item.stage_id
    # And it isn't raised again this month at this limit.
    _turn_end(agent, worker)
    assert len(_items(agent)) == 1


@pytest.mark.asyncio
async def test_a_heads_up_filed_before_titles_named_the_agent_is_still_reworded(
    agent: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Guards that an open 80% heads-up titled "This agent is near…" still becomes the named
    "reached" ask, rather than being taken for one a person reworded."""
    worker = _session(agent.db_uri, agent.id, ALICE, role=True)[ORCHESTRATION_SOURCE_HEADER]
    with monkeypatch.context() as patched:
        patched.setattr(
            omni_budget, "_near_title", lambda _project: omni_budget._UNNAMED_NEAR_TITLE
        )
        _spend(agent, worker, 0.85)
        _turn_end(agent, worker)
        (near,) = _items(agent)
    assert near.title == "This agent is near its monthly spend limit"

    _spend(agent, worker, 0.3)
    _turn_end(agent, worker)
    await _settle(agent)
    (item,) = _items(agent)
    assert item.id == near.id
    assert item.title == "Omni has reached its monthly spend limit"


@pytest.mark.asyncio
async def test_a_heads_up_filed_under_the_agents_old_name_is_still_reworded(
    agent: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Guards that renaming the agent between 80% and the limit doesn't leave its heads-up
    saying "near" while its work is paused."""
    worker = _session(agent.db_uri, agent.id, ALICE, role=True)[ORCHESTRATION_SOURCE_HEADER]
    with monkeypatch.context() as patched:
        patched.setattr(omni_budget, "_named", lambda _project: "Release helper")
        _spend(agent, worker, 0.85)
        _turn_end(agent, worker)
        (near,) = _items(agent)
    assert near.title == "Release helper is near its monthly spend limit"

    _spend(agent, worker, 0.3)
    _turn_end(agent, worker)
    await _settle(agent)
    (item,) = _items(agent)
    assert item.id == near.id
    assert item.title == "Omni has reached its monthly spend limit"


@pytest.mark.asyncio
async def test_crossing_the_limit_rewords_the_open_heads_up_in_place(agent: Any) -> None:
    """Guards that spend passing the limit after the 80% heads-up turns that one item into
    the "reached" ask, without filing another, and that answering it still closes it."""
    worker = _session(agent.db_uri, agent.id, ALICE, role=True)[ORCHESTRATION_SOURCE_HEADER]
    _spend(agent, worker, 0.85)
    _turn_end(agent, worker)
    (near,) = _items(agent)
    assert near.title == "Omni is near its monthly spend limit"
    before = (await _tasks(agent))[near.id]["ask"]

    _spend(agent, worker, 0.3)
    _turn_end(agent, worker)
    await _settle(agent)
    (item,) = _items(agent)
    assert item.id == near.id
    assert item.title == "Omni has reached its monthly spend limit"
    assert item.description.startswith("This agent has reached its monthly spend limit, so ")
    row = (await _tasks(agent))[item.id]
    assert row["needs_you"] is True
    # It names the agent, since a creator's panel shows its agents' asks too.
    assert row["ask"]["question"].startswith(
        "Omni has reached its monthly spend limit, so its new work is paused"
    )
    assert "$" not in row["ask"]["question"]
    # New work already waits at the limit, so raising it is the only answer left.
    assert before["options"] == [omni_budget.RAISE_OPTION, omni_budget.WAIT_OPTION]
    assert row["ask"]["options"] == [omni_budget.RAISE_OPTION]
    assert set(row["ask"]["responders"]) == set(before["responders"])
    # The at-limit behavior is unchanged: the team's session stops after its turn.
    assert agent.stopped == [worker]

    # Another turn at the limit leaves it alone.
    _turn_end(agent, worker)
    await _settle(agent)
    (again,) = _items(agent)
    assert again.title == item.title
    assert (await _tasks(agent))[item.id]["ask"]["position"] == row["ask"]["position"]

    answered = await agent.client.post(
        f"/v1/projects/{agent.id}/tickets/{item.id}/comments",
        json={"text": omni_budget.RAISE_OPTION},
        headers=HEADERS,
    )
    assert answered.status_code == 200, answered.text
    await _settle(agent)
    closed = agent.factory.tickets.get_ticket(agent.id, item.id)
    assert closed is not None and closed.stage_id != item.stage_id


@pytest.mark.asyncio
async def test_spend_crossing_the_limit_after_the_last_turn_rewords_the_heads_up(
    agent: Any,
) -> None:
    """Guards that spend counted after the crossing turn ended still rewords the heads-up:
    at the limit no team turn follows to do it, so the periodic check does."""
    worker = _session(agent.db_uri, agent.id, ALICE, role=True)[ORCHESTRATION_SOURCE_HEADER]
    _spend(agent, worker, 0.85)
    _turn_end(agent, worker)
    (near,) = _items(agent)
    assert near.title == "Omni is near its monthly spend limit"

    # The crossing turn's cost lands after its end; no limit or settings change follows.
    _spend(agent, worker, 0.3)
    omni_budget.forget(agent.id)
    project = agent.factory.project(agent.id, refresh_gate=False)
    assert await agent.watch.check_project(project) is True
    (item,) = _items(agent)
    assert item.id == near.id
    assert item.title == "Omni has reached its monthly spend limit"
    ask = (await _tasks(agent))[item.id]["ask"]
    assert ask["question"].startswith("Omni has reached its monthly spend limit")
    assert ask["options"] == [omni_budget.RAISE_OPTION]


@pytest.mark.asyncio
async def test_crossing_the_limit_leaves_an_answered_heads_up_alone(agent: Any) -> None:
    """Guards that a heads-up answered before spend passes the limit isn't reopened,
    reworded or filed again."""
    worker = _session(agent.db_uri, agent.id, ALICE, role=True)[ORCHESTRATION_SOURCE_HEADER]
    _spend(agent, worker, 0.85)
    _turn_end(agent, worker)
    (near,) = _items(agent)
    answered = await agent.client.post(
        f"/v1/projects/{agent.id}/tickets/{near.id}/comments",
        json={"text": omni_budget.WAIT_OPTION},
        headers=HEADERS,
    )
    assert answered.status_code == 200, answered.text
    await _settle(agent)
    closed = agent.factory.tickets.get_ticket(agent.id, near.id)
    assert closed is not None and closed.stage_id != near.stage_id

    _spend(agent, worker, 0.3)
    _turn_end(agent, worker)
    await _settle(agent)
    (item,) = _items(agent)
    assert item.id == near.id
    assert item.stage_id == closed.stage_id
    assert item.title == "Omni is near its monthly spend limit"
    assert agent.stopped == [worker]


@pytest.mark.asyncio
async def test_at_the_limit_the_team_pauses_and_chat_keeps_answering(agent: Any) -> None:
    """Guards the pause: a team session is stopped after its turn, no role session starts,
    no Factory turn reaches the team, open tasks show paused, and the person's chat still
    gets turns and can raise the limit, which the team's own sessions can't."""
    factory = agent.factory
    running = await _file(agent, "Ship the spring release")
    worker_headers = _session(agent.db_uri, agent.id, ALICE, role=True)
    worker = worker_headers[ORCHESTRATION_SOURCE_HEADER]
    helper = _session(agent.db_uri, agent.id, ALICE, parent=worker)[ORCHESTRATION_SOURCE_HEADER]
    chat_headers = _session(agent.db_uri, agent.id, ALICE)
    chat = chat_headers[ORCHESTRATION_SOURCE_HEADER]

    _spend(agent, worker, 1.2)
    # The chat's turn ending stops nothing.
    _turn_end(agent, chat)
    await _settle(agent)
    assert agent.stopped == []
    _turn_end(agent, worker)
    _turn_end(agent, helper)
    await _settle(agent)
    assert sorted(agent.stopped) == sorted([worker, helper])

    project = factory.project(agent.id, refresh_gate=False)
    assert omni_budget.start_refusal(factory, project) == omni_budget.AT_LIMIT_MESSAGE
    assert omni_budget.holds_delivery(factory, agent.id, worker)
    assert omni_budget.holds_delivery(factory, agent.id, helper)
    assert not omni_budget.holds_delivery(factory, agent.id, chat)

    delivered: list[str] = []

    class Inner:
        async def deliver(self, session_id: str, _request: TurnDeliveryRequest) -> bool:
            delivered.append(session_id)
            return True

    gated = omni_budget.BudgetGatedDelivery(Inner(), lambda: factory)
    for session_id in (worker, chat):
        await gated.deliver(
            session_id,
            TurnDeliveryRequest(
                workspace_id=0, project_id=agent.id, stable_id="0" * 32, text="hi", user_id=ALICE
            ),
        )
    assert delivered == [chat]

    new = await _file(agent, "Write the changelog", priority=PRIORITY_URGENT)
    rows = await _tasks(agent)
    assert rows[running]["paused"] == "budget"
    assert rows[new]["paused"] == "budget"

    # The team's own session runs as the owner but can't change the limit.
    failed, text = await _call(
        agent.client, worker_headers, BUDGET_TOOL_NAME, parse_json=False, action="set", limit_usd=5
    )
    assert failed and "only a person" in text
    # Showing spend is fine; its view reads flushed spend, as the Settings page does.
    factory._stores["cost_buffer"].flush()
    failed, shown = await _call(agent.client, worker_headers, BUDGET_TOOL_NAME)
    assert not failed and shown["over_limit"] is True

    # Raising the limit in chat resumes the work: Urgent first, each worker told to carry on.
    resumed: list[list[str]] = []
    real_resume = agent.watch.resume

    async def resume(project: Any, budget: Any, *, reason: str) -> list[str]:
        order = await real_resume(project, budget, reason=reason)
        resumed.append(order)
        return order

    agent.watch.resume = resume
    failed, raised = await _call(
        agent.client, chat_headers, BUDGET_TOOL_NAME, action="set", limit_usd=5
    )
    assert not failed, raised
    await _settle(agent)
    assert resumed == [[new, running]]
    assert not omni_budget.holds_delivery(factory, agent.id, worker)
    rows = await _tasks(agent)
    assert rows[running]["paused"] is None and rows[new]["paused"] is None


@pytest.mark.asyncio
async def test_raising_the_limit_on_settings_resumes_and_closes_the_question(agent: Any) -> None:
    """Guards that the Settings page's limit change resumes paused work and closes the
    month's heads-up, and that a change that didn't free budget resumes nothing."""
    worker = _session(agent.db_uri, agent.id, ALICE, role=True)[ORCHESTRATION_SOURCE_HEADER]
    await _file(agent, "Ship the spring release")
    _spend(agent, worker, 1.5)
    _turn_end(agent, worker)
    await _settle(agent)
    (item,) = _items(agent)

    calls: list[str] = []

    async def resume(_project: Any, _budget: Any, *, reason: str) -> list[str]:
        calls.append(reason)
        return []

    agent.watch.resume = resume
    still_low = await agent.client.patch(
        f"/v1/omni-agents/{agent.id}", json={"monthly_limit_micros": 1_200_000}, headers=HEADERS
    )
    assert still_low.status_code == 200
    await _settle(agent)
    assert calls == []

    raised = await agent.client.patch(
        f"/v1/omni-agents/{agent.id}", json={"monthly_limit_micros": 10_000_000}, headers=HEADERS
    )
    assert raised.status_code == 200
    await _settle(agent)
    assert calls == ["the limit was raised"]
    closed = agent.factory.tickets.get_ticket(agent.id, item.id)
    assert closed is not None and closed.stage_id != item.stage_id


@pytest.mark.asyncio
async def test_removing_the_limit_resumes_paused_work(agent: Any) -> None:
    """Guards that taking the limit off an agent at it brings its work back."""
    worker = _session(agent.db_uri, agent.id, ALICE, role=True)[ORCHESTRATION_SOURCE_HEADER]
    await _file(agent, "Ship the spring release")
    _spend(agent, worker, 1.5)
    _turn_end(agent, worker)
    await _settle(agent)
    calls: list[str] = []

    async def resume(_project: Any, _budget: Any, *, reason: str) -> list[str]:
        calls.append(reason)
        return []

    agent.watch.resume = resume
    removed = await agent.client.patch(
        f"/v1/omni-agents/{agent.id}", json={"monthly_limit_micros": None}, headers=HEADERS
    )
    assert removed.status_code == 200, removed.text
    await _settle(agent)
    assert calls == ["the limit was raised"]
    open_items = omni_budget._budget_items(
        agent.factory, agent.factory.project(agent.id, refresh_gate=False), every_stage=False
    )
    assert open_items == []


@pytest.mark.asyncio
async def test_a_new_limit_still_near_replaces_the_heads_up(agent: Any) -> None:
    """Guards that a heads-up quoting an old limit closes when the limit changes, the change
    asks once about the new one, and the next turn doesn't ask again."""
    worker = _session(agent.db_uri, agent.id, ALICE, role=True)[ORCHESTRATION_SOURCE_HEADER]
    _spend(agent, worker, 0.85)
    _turn_end(agent, worker)
    await _settle(agent)
    (first,) = _items(agent)
    raised = await agent.client.patch(
        f"/v1/omni-agents/{agent.id}", json={"monthly_limit_micros": 1_050_000}, headers=HEADERS
    )
    assert raised.status_code == 200, raised.text
    await _settle(agent)
    project = agent.factory.project(agent.id, refresh_gate=False)
    (second,) = omni_budget._budget_items(agent.factory, project, every_stage=False)
    assert second.id != first.id
    _turn_end(agent, worker)
    await _settle(agent)
    assert omni_budget._budget_items(agent.factory, project, every_stage=False) == [second]
    assert {
        "key": omni_budget.BUDGET_LABEL,
        "value": f"{time.strftime('%Y-%m', time.gmtime())}:1050000",
    } in second.labels


@pytest.mark.asyncio
async def test_a_limit_set_below_spend_raises_the_heads_up_once(agent: Any) -> None:
    """Guards that a Manager lowering the limit past 80% of this month's spend is asked at
    once, without waiting for another turn, and that the next turn doesn't ask again."""
    raised = await agent.client.patch(
        f"/v1/omni-agents/{agent.id}", json={"monthly_limit_micros": 10_000_000}, headers=HEADERS
    )
    assert raised.status_code == 200, raised.text
    worker = _session(agent.db_uri, agent.id, ALICE, role=True)[ORCHESTRATION_SOURCE_HEADER]
    _spend(agent, worker, 0.85)
    _turn_end(agent, worker)
    await _settle(agent)
    assert _items(agent) == []

    lowered = await agent.client.patch(
        f"/v1/omni-agents/{agent.id}", json={"monthly_limit_micros": LIMIT}, headers=HEADERS
    )
    assert lowered.status_code == 200, lowered.text
    await _settle(agent)
    (item,) = _items(agent)
    assert {
        "key": omni_budget.BUDGET_LABEL,
        "value": f"{time.strftime('%Y-%m', time.gmtime())}:{LIMIT}",
    } in item.labels
    rows = await _tasks(agent)
    assert rows[item.id]["needs_you"] is True
    _turn_end(agent, worker)
    await _settle(agent)
    assert len(_items(agent)) == 1


@pytest.mark.asyncio
async def test_a_limit_set_at_or_below_spend_asks_and_pauses(agent: Any) -> None:
    """Guards that a limit already used up still raises the one heads-up, and the
    agent's open tasks show paused."""
    raised = await agent.client.patch(
        f"/v1/omni-agents/{agent.id}", json={"monthly_limit_micros": 10_000_000}, headers=HEADERS
    )
    assert raised.status_code == 200, raised.text
    worker = _session(agent.db_uri, agent.id, ALICE, role=True)[ORCHESTRATION_SOURCE_HEADER]
    task = await _file(agent, "Ship the spring release")
    _spend(agent, worker, 1.5)
    _turn_end(agent, worker)
    await _settle(agent)
    assert _items(agent) == []

    lowered = await agent.client.patch(
        f"/v1/omni-agents/{agent.id}", json={"monthly_limit_micros": LIMIT}, headers=HEADERS
    )
    assert lowered.status_code == 200, lowered.text
    await _settle(agent)
    (item,) = _items(agent)
    rows = await _tasks(agent)
    assert rows[item.id]["needs_you"] is True
    assert rows[task]["paused"] == "budget"
    # Spend is already over the limit, so the heads-up says it's reached, not near.
    assert item.title == "Omni has reached its monthly spend limit"
    assert item.description.startswith("This agent has reached its monthly spend limit, so ")
    question = rows[item.id]["ask"]["question"]
    assert "has reached its monthly spend limit, so its new work is paused" in question
    assert "near" not in question and "near" not in item.title
    assert "close to" not in item.description
    assert "$" not in question


@pytest.mark.asyncio
async def test_a_new_month_resumes_what_last_months_limit_paused(
    agent: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Guards the periodic check: held while at the limit, and once the month turns, the
    work last month's limit paused resumes once."""
    project = agent.factory.project(agent.id, refresh_gate=False)
    calls: list[str] = []

    async def resume(_project: Any, _budget: Any, *, reason: str) -> list[str]:
        calls.append(reason)
        return []

    agent.watch.resume = resume
    worker = _session(agent.db_uri, agent.id, ALICE, role=True)[ORCHESTRATION_SOURCE_HEADER]
    _spend(agent, worker, 1.5)
    omni_budget.forget(agent.id)
    assert await agent.watch.check_project(project) is True

    # Next month: nothing spent yet, and last month reached the limit.
    monkeypatch.setattr(
        omni_budget, "read_budget", lambda *_a, **_k: omni_budget.Budget("2027-01", LIMIT, 0)
    )
    monkeypatch.setattr(omni_budget, "previous_month_at_limit", lambda *_a, **_k: True)
    assert await agent.watch.check_project(project) is False
    assert await agent.watch.check_project(project) is False
    assert calls == ["a new month started"]


@pytest.mark.asyncio
async def test_a_raised_limit_brings_back_a_stopped_worker(agent: Any) -> None:
    """Guards resume itself: each open ticket's worker is reconciled and told to carry on,
    with a stable id so a repeated resume doesn't repeat the message, and the heads-up
    isn't treated as work."""
    running = await _file(agent, "Ship the spring release")
    worker = _session(agent.db_uri, agent.id, ALICE, role=True)[ORCHESTRATION_SOURCE_HEADER]
    _spend(agent, worker, 1.5)
    _turn_end(agent, worker)
    await _settle(agent)

    class Workers:
        async def reconcile(self, _project_id: str, ticket_id: str) -> str | None:
            return worker if ticket_id == running else None

    sent: list[tuple[str, str, str]] = []

    class Delivery:
        async def deliver(self, session_id: str, request: TurnDeliveryRequest) -> bool:
            sent.append((session_id, request.stable_id, request.text))
            return True

    agent.app.state.ticket_workers = Workers()
    agent.app.state.turn_delivery = Delivery()
    project = agent.factory.project(agent.id, refresh_gate=False)
    freed = omni_budget.Budget("2026-12", 10_000_000, 1_500_000)
    order = await agent.watch.resume(project, freed, reason="the limit was raised")
    again = await agent.watch.resume(project, freed, reason="the limit was raised")
    assert order == again == [running]
    assert len(sent) == 2 and sent[0][:2] == sent[1][:2]
    assert sent[0][0] == worker and "carry on" in sent[0][2]


def _router(agent: Any) -> str:
    """A live router session on the agent's board, the one that gets its coordinator's turns."""
    project = agent.factory.project(agent.id, refresh_gate=False)
    identity_id = router_identity(agent.factory, project)
    if identity_id is None:
        identity_id = agent.factory.identities.create_identity(
            agent.id, actor_user_id=ALICE, name="Lead"
        ).id
    session = _session(agent.db_uri, agent.id, ALICE, role=True)[ORCHESTRATION_SOURCE_HEADER]
    SqlAlchemyConversationStore(agent.db_uri).set_labels(
        session, {PROJECT_IDENTITY_LABEL_KEY: identity_id}
    )
    assert agent.factory.identities.set_active_session(agent.id, identity_id, session)
    return session


class _Sent:
    """Records every turn the board sends: the notice path's and the budget's own."""

    def __init__(self, agent: Any) -> None:
        self.turns: list[tuple[str, str]] = []
        self._push = agent.app.state.factory_push
        self._real = self._push._deliver
        self._agent = agent

    def __enter__(self) -> _Sent:
        async def record(session_id: str, request: TurnDeliveryRequest) -> bool | None:
            self.turns.append((session_id, request.text))
            return await self._real(session_id, request)

        class Delivery:
            async def deliver(
                self_inner: Any, session_id: str, request: TurnDeliveryRequest
            ) -> bool:
                self.turns.append((session_id, request.text))
                return True

        self._push._deliver = record
        self._agent.app.state.turn_delivery = Delivery()
        return self

    def __exit__(self, *_exc: object) -> None:
        self._push._deliver = self._real


class _Workers:
    def __init__(self, sessions: dict[str, str]) -> None:
        self._sessions = sessions

    async def reconcile(self, _project_id: str, ticket_id: str) -> str | None:
        return self._sessions.get(ticket_id)


@pytest.mark.asyncio
async def test_setting_and_removing_a_limit_on_an_idle_agent_starts_no_turn(agent: Any) -> None:
    """Guards that the spend limit's notices are system items: a limit set just above an idle
    agent's spend files the heads-up for its Managers, and removing it closes that. With a
    live router, neither wakes it, and neither changes spend."""
    factory = agent.factory
    worker = _session(agent.db_uri, agent.id, ALICE, role=True)[ORCHESTRATION_SOURCE_HEADER]
    router = _router(agent)
    _spend(agent, worker, 0.85)
    project = factory.project(agent.id, refresh_gate=False)
    spent_before = omni_budget.read_budget(factory, project, fresh=True).spent_micros

    with _Sent(agent) as sent:
        set_low = await agent.client.patch(
            f"/v1/omni-agents/{agent.id}", json={"monthly_limit_micros": 900_000}, headers=HEADERS
        )
        assert set_low.status_code == 200, set_low.text
        await _settle(agent)
        await agent.app.state.factory_push.run_pass()
        (item,) = _items(agent)
        row = (await _tasks(agent))[item.id]
        assert row["needs_you"] is True
        assert set(row["ask"]["responders"]) == {ALICE, BOB}
        listed = factory.tickets.list_events(agent.id, item.id, limit=20).items
        assert {event.notification_state for event in listed} == {NOTIFICATION_SKIPPED}

        removed = await agent.client.patch(
            f"/v1/omni-agents/{agent.id}", json={"monthly_limit_micros": None}, headers=HEADERS
        )
        assert removed.status_code == 200, removed.text
        await _settle(agent)
        await agent.app.state.factory_push.run_pass()
        assert omni_budget._budget_items(factory, project, every_stage=False) == []

    assert router not in [session for session, _ in sent.turns]
    assert sent.turns == []
    assert omni_budget.read_budget(factory, project, fresh=True).spent_micros == spent_before


@pytest.mark.asyncio
async def test_removing_the_limit_resumes_workers_without_waking_the_router(agent: Any) -> None:
    """Guards resume when every held ticket has a worker: spend at the old limit, the
    removal brings the worker back, and the live router gets no turn."""
    running = await _file(agent, "Ship the spring release")
    worker = _session(agent.db_uri, agent.id, ALICE, role=True)[ORCHESTRATION_SOURCE_HEADER]
    router = _router(agent)
    _spend(agent, worker, 1.5)
    _turn_end(agent, worker)
    await _settle(agent)
    agent.app.state.ticket_workers = _Workers({running: worker})

    with _Sent(agent) as sent:
        removed = await agent.client.patch(
            f"/v1/omni-agents/{agent.id}", json={"monthly_limit_micros": None}, headers=HEADERS
        )
        assert removed.status_code == 200, removed.text
        await _settle(agent)

    assert [session for session, _ in sent.turns if session == router] == []
    assert [session for session, text in sent.turns if session == worker and "carry on" in text]


@pytest.mark.asyncio
async def test_removing_the_limit_tells_the_router_only_about_held_tickets(agent: Any) -> None:
    """Guards the triage turn: a resumed ticket with no worker is put to the live router
    once, by name, while a ticket that has a worker gets only its worker's turn."""
    running = await _file(agent, "Ship the spring release")
    held = await _file(agent, "Write the changelog")
    worker = _session(agent.db_uri, agent.id, ALICE, role=True)[ORCHESTRATION_SOURCE_HEADER]
    router = _router(agent)
    _spend(agent, worker, 1.5)
    _turn_end(agent, worker)
    await _settle(agent)
    agent.app.state.ticket_workers = _Workers({running: worker})

    with _Sent(agent) as sent:
        removed = await agent.client.patch(
            f"/v1/omni-agents/{agent.id}", json={"monthly_limit_micros": None}, headers=HEADERS
        )
        assert removed.status_code == 200, removed.text
        await _settle(agent)

    router_turns = [text for session, text in sent.turns if session == router]
    assert len(router_turns) == 1
    assert "triage" in router_turns[0]
    held_ticket = agent.factory.tickets.get_ticket(agent.id, held)
    assert held_ticket is not None
    assert f"T-{held_ticket.number}" in router_turns[0]
    assert f"T-{agent.factory.tickets.get_ticket(agent.id, running).number}" not in router_turns[0]


@pytest.mark.asyncio
async def test_removing_the_limit_leaves_a_task_held_until_the_persons_go(agent: Any) -> None:
    """Guards that the limit lifting doesn't start a task the person said not to start yet:
    it gets no worker and isn't put to the router to triage."""
    created = await agent.client.post(
        f"/v1/projects/{agent.id}/tickets",
        json={
            "title": "Write a haiku about tea",
            "labels": [{"key": TASK_LABEL_KEY}, {"key": "waiting", "value": "go"}],
        },
        headers=HEADERS,
    )
    assert created.status_code == 200, created.text
    held = created.json()["id"]
    worker = _session(agent.db_uri, agent.id, ALICE, role=True)[ORCHESTRATION_SOURCE_HEADER]
    router = _router(agent)
    _spend(agent, worker, 1.5)
    _turn_end(agent, worker)
    await _settle(agent)
    reconciled: list[str] = []

    class Workers:
        async def reconcile(self, _project_id: str, ticket_id: str) -> str | None:
            reconciled.append(ticket_id)
            return None

    agent.app.state.ticket_workers = Workers()

    with _Sent(agent) as sent:
        removed = await agent.client.patch(
            f"/v1/omni-agents/{agent.id}", json={"monthly_limit_micros": None}, headers=HEADERS
        )
        assert removed.status_code == 200, removed.text
        await _settle(agent)

    assert held not in reconciled
    assert [text for session, text in sent.turns if session == router] == []


@pytest.mark.asyncio
async def test_a_persons_answer_to_the_heads_up_wakes_no_router(agent: Any) -> None:
    """Guards that a person answering the heads-up below the limit closes it and starts no
    turn on the board's live router."""
    router = _router(agent)
    worker = _session(agent.db_uri, agent.id, ALICE, role=True)[ORCHESTRATION_SOURCE_HEADER]
    _spend(agent, worker, 0.85)
    raised = await agent.client.patch(
        f"/v1/omni-agents/{agent.id}", json={"monthly_limit_micros": 900_000}, headers=HEADERS
    )
    assert raised.status_code == 200, raised.text
    await _settle(agent)
    await agent.app.state.factory_push.run_pass()
    (item,) = _items(agent)

    with _Sent(agent) as sent:
        answered = await agent.client.post(
            f"/v1/projects/{agent.id}/tickets/{item.id}/comments",
            json={"text": omni_budget.WAIT_OPTION},
            headers=HEADERS,
        )
        assert answered.status_code == 200, answered.text
        await _settle(agent)
        await agent.app.state.factory_push.run_pass()

    closed = agent.factory.tickets.get_ticket(agent.id, item.id)
    assert closed is not None and closed.stage_id != item.stage_id
    # The answer is settled as skipped: it isn't left for the router's fallback.
    answers = [
        event
        for event in agent.factory.tickets.list_events(agent.id, item.id, limit=20).items
        if event.kind == "comment"
    ]
    assert answers and {event.notification_state for event in answers} == {NOTIFICATION_SKIPPED}
    assert [session for session, _ in sent.turns if session == router] == []


async def _held_hand_off(agent: Any, monkeypatch: pytest.MonkeyPatch) -> tuple[Any, ...]:
    """Alice's chat at the limit hands a task to her agent Deploys.

    No runner runs here to take the request, so sending it is recorded instead.
    """
    from omnigent.omni_agents import tools as omni_tools
    from tests.server.test_omni_task_record_repeats import _deploys

    sent: list[tuple[str, str]] = []

    async def send(_self: Any, *args: Any) -> None:
        _conversation, _project, ticket, _details, _priority, handed, *_rest = args
        sent.append((ticket["id"], handed["session_id"]))

    monkeypatch.setattr(omni_tools.OmniTaskTools, "_send_hand_off", send)
    chat = _session(agent.db_uri, agent.id, ALICE)
    deploys = await _deploys(agent.client, chat)
    _spend(agent, chat[ORCHESTRATION_SOURCE_HEADER], 1.5)
    omni_budget.forget(agent.id)
    failed, receipt = await _call(
        agent.client,
        chat,
        TASK_TOOL_NAME,
        title="Compare job queues for Python",
        handed_to=deploys,
    )
    assert not failed, receipt
    return chat, receipt, sent


@pytest.mark.asyncio
async def test_a_hand_off_at_the_limit_stays_unsent_and_goes_out_once_raised(
    agent: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Guards that an agent at its limit can't spend through another agent: the task it
    hands off is paused on its own board, its request isn't sent, and raising the limit
    sends it, as resuming starts the agent's own paused work."""
    from omnigent.omni_agents.failure_watch import FailureWatch
    from omnigent.omni_agents.guidance import BUDGET_PAUSED_NOTE
    from omnigent.omni_agents.hand_offs import (
        HAND_OFF_SENT_AT_LABEL,
        HAND_OFF_STALL_SECONDS,
        hand_off_held,
    )
    from tests.server.test_omni_failure_watch import _chat_lines, _RecordingDelivery

    chat, receipt, sent = await _held_hand_off(agent, monkeypatch)
    assert receipt["reply"] == (
        "It's paused: I've reached my monthly spend limit, so it goes to Deploys once the "
        "limit is raised or next month starts."
    )
    assert receipt["paused"] == BUDGET_PAUSED_NOTE
    assert "delivered" not in receipt
    assert sent == []
    ticket = agent.factory.tickets.get_ticket(agent.id, receipt["id"])
    assert ticket is not None and hand_off_held(ticket)
    row = (await _tasks(agent))[receipt["id"]]
    assert row["paused"] == "budget"
    assert row["stuck"] is False and row["hand_off"]["stalled"] is False
    conversations = SqlAlchemyConversationStore(agent.db_uri)
    chat_id = chat[ORCHESTRATION_SOURCE_HEADER]
    paused = [
        f"{receipt['reference']} is paused: Omni reached its $1 monthly limit. "
        "Raise the limit, or it waits until next month."
    ]
    assert _chat_lines(conversations, chat_id) == paused

    # Asking again gets the same paused task back and sends nothing.
    failed, again = await _call(
        agent.client,
        chat,
        TASK_TOOL_NAME,
        title="Compare job queues for Python",
        handed_to=receipt["handed_to"]["id"],
    )
    assert not failed, again
    assert again["existing"] is True and again["id"] == receipt["id"]
    assert again["reply"] == receipt["reply"] and again["paused"] == BUDGET_PAUSED_NOTE

    # Long past the stall wait, the failure watch keeps it paused: never sent or Stuck.
    watch = FailureWatch(
        agent.factory,
        conversations,
        _RecordingDelivery(),
        budget=agent.watch,
        clock=lambda: float(ticket.created_at + HAND_OFF_STALL_SECONDS + 240),
    )
    await watch.check_once()
    await watch.check_once()
    assert sent == []
    still = agent.factory.tickets.get_ticket(agent.id, receipt["id"])
    assert still is not None and hand_off_held(still)
    assert "stuck" not in {label["key"] for label in still.labels}
    assert _chat_lines(conversations, chat_id) == paused

    raised = await agent.client.patch(
        f"/v1/omni-agents/{agent.id}", json={"monthly_limit_micros": 10_000_000}, headers=HEADERS
    )
    assert raised.status_code == 200, raised.text
    await _settle(agent)
    assert sent == [(receipt["id"], receipt["handed_to"]["session_id"])]
    released = agent.factory.tickets.get_ticket(agent.id, receipt["id"])
    assert released is not None and not hand_off_held(released)
    assert HAND_OFF_SENT_AT_LABEL in {label["key"] for label in released.labels}
    lines = [
        event.payload.get("text")
        for event in agent.factory.tickets.list_events(agent.id, receipt["id"], limit=50).items
    ]
    assert "Sent to Deploys now that the spend limit allows it." in lines


@pytest.mark.asyncio
async def test_the_failure_watch_sends_a_held_hand_off_a_resume_missed(
    agent: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Guards that a held hand-off still goes out when budget frees up without a resume,
    and that its stall wait starts when it's sent, not when it was recorded."""
    from omnigent.omni_agents import tools as omni_tools
    from omnigent.omni_agents.failure_watch import FailureWatch
    from omnigent.omni_agents.hand_offs import HAND_OFF_STALL_SECONDS, hand_off_held
    from tests.server.test_omni_failure_watch import _RecordingDelivery

    _chat, receipt, sent = await _held_hand_off(agent, monkeypatch)

    async def missed(_project: Any, _budget: Any, *, reason: str) -> list[str]:
        return []

    agent.watch.resume = missed
    raised = await agent.client.patch(
        f"/v1/omni-agents/{agent.id}", json={"monthly_limit_micros": 10_000_000}, headers=HEADERS
    )
    assert raised.status_code == 200, raised.text
    await _settle(agent)
    assert sent == []

    ticket = agent.factory.tickets.get_ticket(agent.id, receipt["id"])
    assert ticket is not None
    # The pass runs long after the task was recorded.
    later = ticket.created_at + HAND_OFF_STALL_SECONDS + 240
    monkeypatch.setattr(omni_tools, "now_epoch", lambda: later)
    clock = [float(later)]
    watch = FailureWatch(
        agent.factory,
        SqlAlchemyConversationStore(agent.db_uri),
        _RecordingDelivery(),
        budget=agent.watch,
        clock=lambda: clock[0],
    )
    await watch.check_once()
    assert sent == [(receipt["id"], receipt["handed_to"]["session_id"])]
    released = agent.factory.tickets.get_ticket(agent.id, receipt["id"])
    assert released is not None and not hand_off_held(released)
    # Recorded long ago but only just sent, so it isn't flagged as not started yet.
    clock[0] = later + 60.0
    await watch.check_once()
    after = agent.factory.tickets.get_ticket(agent.id, receipt["id"])
    assert after is not None
    assert "stuck" not in {label["key"] for label in after.labels}
    assert sent == [(receipt["id"], receipt["handed_to"]["session_id"])]


class _Deliveries:
    """Stands in for the session plane: the turns a real hand-off send gives it.

    Nothing runs the receiving thread here, so what reaches the plane is the proof.
    *outcomes* answer the next deliveries in order, then each is taken.
    """

    def __init__(self, *outcomes: Any) -> None:
        self.turns: list[tuple[str, str]] = []
        self.outcomes = list(outcomes)

    async def deliver(self, session_id: str, request: TurnDeliveryRequest) -> bool | None:
        outcome = self.outcomes.pop(0) if self.outcomes else True
        if isinstance(outcome, BaseException):
            raise outcome
        self.turns.append((session_id, request.text))
        return True


async def _really_held(
    agent: Any, monkeypatch: pytest.MonkeyPatch, *outcomes: Any
) -> tuple[Any, ...]:
    """Alice's chat at the limit hands a task to Deploys, through the real send path."""
    from tests.server.test_omni_task_record_repeats import _deploys

    deliveries = _Deliveries(*outcomes)
    monkeypatch.setattr(agent.app.state, "turn_delivery", deliveries, raising=False)
    chat = _session(agent.db_uri, agent.id, ALICE)
    deploys = await _deploys(agent.client, chat)
    _spend(agent, chat[ORCHESTRATION_SOURCE_HEADER], 1.5)
    omni_budget.forget(agent.id)
    failed, receipt = await _call(
        agent.client,
        chat,
        TASK_TOOL_NAME,
        title="Compare job queues for Python",
        details="Rank three queues by cost.",
        handed_to=deploys,
    )
    assert not failed, receipt
    assert "paused" in receipt and deliveries.turns == []
    return chat, receipt, deliveries


async def _raise(agent: Any, limit: int | None = 10_000_000) -> None:
    raised = await agent.client.patch(
        f"/v1/omni-agents/{agent.id}", json={"monthly_limit_micros": limit}, headers=HEADERS
    )
    assert raised.status_code == 200, raised.text
    await _settle(agent)


def _edit_ticket(agent: Any, ticket_id: str, **change: Any) -> None:
    from omnigent.factory.ticket_store import TicketChange
    from omnigent.planes.project_records import EventActor

    def edit(_project: Any, locked: Ticket, _latest: Any) -> TicketChange:
        labels = change.pop("labels", None)
        return TicketChange(
            labels=labels(locked.labels) if labels else None, payload={"text": "edit"}, **change
        )

    agent.factory.tickets.edit_ticket(
        agent.id, ticket_id, actor=EventActor(user_id=ALICE), edit=edit
    )


def _ticket_lines(agent: Any, ticket_id: str) -> list[str]:
    return [
        event.payload.get("text")
        for event in agent.factory.tickets.list_events(agent.id, ticket_id, limit=50).items
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("limit", [10_000_000, None], ids=["raised", "removed"])
async def test_a_held_hand_off_goes_out_with_the_request_it_was_recorded_with(
    agent: Any, monkeypatch: pytest.MonkeyPatch, limit: int | None
) -> None:
    """Guards that raising or removing the limit sends a held hand-off once, to the thread
    the server held it for, with the person's request rather than the board description."""
    from omnigent.omni_agents.hand_offs import hand_off_held

    _chat, receipt, deliveries = await _really_held(agent, monkeypatch)
    await _raise(agent, limit)
    assert [session for session, _ in deliveries.turns] == [receipt["handed_to"]["session_id"]]
    assert "Rank three queues by cost." in deliveries.turns[0][1]
    released = agent.factory.tickets.get_ticket(agent.id, receipt["id"])
    assert released is not None and not hand_off_held(released)
    # Released already, so another pass sends nothing more.
    await agent.watch.release_hand_off(agent.factory.project(agent.id), receipt["id"])
    assert len(deliveries.turns) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "actor, reason",
    [
        ({"run_as": BOB}, "only the chat's owner can hand work on from it"),
        (
            {"run_as": ALICE, "level_cap": "2"},
            "this chat's turn is limited, so it can't start one there",
        ),
    ],
    ids=["not-the-owner", "capped"],
)
async def test_a_hand_off_its_caller_couldnt_send_is_refused_at_the_limit_not_held(
    agent: Any,
    monkeypatch: pytest.MonkeyPatch,
    actor: dict[str, str],
    reason: str,
) -> None:
    """Guards that holding a hand-off for the limit never lets it go out later for a caller
    who couldn't have sent it: it's refused at once, as under the limit."""
    from omnigent.factory.notifications import LEVEL_CAP_ACTOR_KEY
    from omnigent.factory.ticket_workers import _background_request
    from omnigent.omni_agents.hand_offs import hand_off_held, held_record
    from omnigent.omni_agents.tools import OmniTaskTools
    from tests.server.test_omni_task_record_repeats import _deploys

    actor = {LEVEL_CAP_ACTOR_KEY if key == "level_cap" else key: v for key, v in actor.items()}
    deliveries = _Deliveries()
    monkeypatch.setattr(agent.app.state, "turn_delivery", deliveries, raising=False)
    chat = _session(agent.db_uri, agent.id, ALICE)
    deploys = await _deploys(agent.client, chat)
    chat_id = chat[ORCHESTRATION_SOURCE_HEADER]
    _spend(agent, chat_id, 1.5)
    omni_budget.forget(agent.id)
    conversation = agent.factory.session_conversation(chat_id)
    result = await OmniTaskTools(agent.factory).call(
        conversation,
        TASK_TOOL_NAME,
        {"title": "Compare job queues for Python", "handed_to": deploys},
        actor,
        request=_background_request(agent.app),
    )
    assert not result.get("isError"), result
    receipt = json.loads(result["result"]["output"])
    assert receipt["delivered"] is False and reason in receipt["reply"]
    ticket = agent.factory.tickets.get_ticket(agent.id, receipt["id"])
    assert ticket is not None and not hand_off_held(ticket)
    store = SqlAlchemyConversationStore(agent.db_uri)
    assert held_record(store, chat_id, receipt["id"]) is None
    await _raise(agent)
    assert deliveries.turns == []


@pytest.mark.asyncio
@pytest.mark.parametrize("forgery", ["thread", "via", "no-record"])
async def test_a_held_hand_off_whose_labels_dont_match_the_hold_is_not_sent(
    agent: Any, monkeypatch: pytest.MonkeyPatch, forgery: str
) -> None:
    """Guards that a board edit can't aim a held hand-off at another session or make a
    hold the server never set: such a hold is dropped unsent and says why."""
    from omnigent.omni_agents.hand_offs import (
        HAND_OFF_CHAT_LABEL,
        HAND_OFF_HELD_LABEL,
        HAND_OFF_THREAD_LABEL,
        hand_off_held,
    )
    from omnigent.omni_agents.tools import VIA_LABEL_KEY

    chat, receipt, deliveries = await _really_held(agent, monkeypatch)
    chat_id = chat[ORCHESTRATION_SOURCE_HEADER]
    target = receipt["id"]
    other = _session(agent.db_uri, agent.id, ALICE)[ORCHESTRATION_SOURCE_HEADER]
    if forgery == "no-record":
        # A task of the agent's own, given every label of a held hand-off by a board edit.
        failed, own = await _call(agent.client, chat, TASK_TOOL_NAME, title="Tidy the docs")
        assert not failed, own
        target = own["id"]
        forged = [
            {"key": VIA_LABEL_KEY, "value": "Deploys"},
            {"key": HAND_OFF_THREAD_LABEL, "value": receipt["handed_to"]["session_id"]},
            {"key": HAND_OFF_CHAT_LABEL, "value": chat_id},
            {"key": HAND_OFF_HELD_LABEL, "value": "budget"},
        ]
        _edit_ticket(agent, target, labels=lambda labels: [*labels, *forged])
    else:
        key, value = (
            (HAND_OFF_THREAD_LABEL, other) if forgery == "thread" else (VIA_LABEL_KEY, "Other")
        )
        _edit_ticket(
            agent,
            target,
            labels=lambda labels: [
                {**label, "value": value} if label["key"] == key else label for label in labels
            ],
        )
    released = await agent.watch.release_hand_off(agent.factory.project(agent.id), target)
    assert released is False  # still at the limit
    await _raise(agent)
    await agent.watch.release_hand_off(agent.factory.project(agent.id), target)
    if forgery == "no-record":
        # The real hold, untouched, still goes out.
        assert [session for session, _ in deliveries.turns] == [receipt["handed_to"]["session_id"]]
    else:
        assert deliveries.turns == []
    dropped = agent.factory.tickets.get_ticket(agent.id, target)
    assert dropped is not None and not hand_off_held(dropped)
    assert any(line and line.startswith("Not sent to") for line in _ticket_lines(agent, target))


@pytest.mark.asyncio
async def test_a_held_hand_off_a_busy_thread_cant_take_stays_held_and_goes_next_pass(
    agent: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Guards that a passing delivery failure doesn't strand a released hand-off as Stuck
    with nobody told: it stays held and the next pass sends it."""
    from omnigent.omni_agents.hand_offs import hand_off_held
    from omnigent.stores.factory_delivery import FactoryDeliveryDeferred

    _chat, receipt, deliveries = await _really_held(agent, monkeypatch, FactoryDeliveryDeferred())
    await _raise(agent)
    assert deliveries.turns == []
    still = agent.factory.tickets.get_ticket(agent.id, receipt["id"])
    assert still is not None and hand_off_held(still)
    assert "stuck" not in {label["key"] for label in still.labels}
    released = await agent.watch.release_hand_off(agent.factory.project(agent.id), receipt["id"])
    assert released is True
    assert [session for session, _ in deliveries.turns] == [receipt["handed_to"]["session_id"]]


@pytest.mark.asyncio
async def test_a_held_hand_off_that_was_cancelled_is_not_sent(
    agent: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Guards that raising the limit doesn't send work the person already cancelled."""
    from omnigent.factory.stages import project_stages
    from omnigent.planes.project_records import factory_settings

    _chat, receipt, deliveries = await _really_held(agent, monkeypatch)
    project = agent.factory.project(agent.id)
    ended = next(
        stage.id
        for stage in project_stages(factory_settings(project.config)).stages
        if stage.is_complete
    )
    _edit_ticket(agent, receipt["id"], stage_id=ended)
    await _raise(agent)
    released = await agent.watch.release_hand_off(agent.factory.project(agent.id), receipt["id"])
    assert released is False and deliveries.turns == []
