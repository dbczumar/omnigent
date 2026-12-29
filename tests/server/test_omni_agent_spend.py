"""An agent's spend: sessions on its project add up to its month's spend and its tasks' costs."""

from __future__ import annotations

import time
from typing import Any

import pytest

from omnigent.omni_agents import spend as agent_spend
from omnigent.omni_agents.guidance import BUDGET_TOOL_NAME
from omnigent.omni_agents.scope import TASK_LABEL_KEY
from omnigent.server.omni_agents import OmniAgentService
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    HEADERS,
    IDENTITY_AGENT_ID,
    client_for,  # noqa: F401
)
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_create import CAROL, _omni_with_team
from tests.server.test_omni_agent_scope import _session
from tests.server.test_omni_agent_sessions import _register

pytestmark = pytest.mark.asyncio


async def _file(client: Any, project_id: str, title: str, **fields: Any) -> str:
    created = await client.post(
        f"/v1/projects/{project_id}/tickets", json={"title": title, **fields}, headers=HEADERS
    )
    assert created.status_code == 200, created.text
    return created.json()["id"]


async def _spend(client: Any, agent_id: str) -> dict[str, Any]:
    read = await client.get(f"/v1/omni-agents/{agent_id}/spend", headers=HEADERS)
    assert read.status_code == 200, read.text
    return read.json()


async def _active_agent(client: Any, db_uri: str, name: str) -> str:
    agent_id = OmniAgentService(SqlAlchemyProjectStore(db_uri)).create(ALICE, name=name).id
    activated = await client.post(f"/v1/omni-agents/{agent_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    return agent_id


async def test_sessions_on_the_agent_add_up_to_its_month_and_its_tasks(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Guards that every session on an agent's project counts toward its monthly spend, and
    that a task's cost is its own sessions' plus those of the tickets working on it."""
    # The test builds the attribution itself, so reads don't start a rebuild of their own.
    monkeypatch.setattr(agent_spend, "refresh_if_stale", lambda *_args, **_kwargs: False)
    client = client_for("factory")
    factory = client._transport.app.state.factory
    factory.start_beta_hooks()
    agent_id = await _active_agent(client, db_uri, "Release helper")

    task = await _file(
        client, agent_id, "Ship the spring release", labels=[{"key": TASK_LABEL_KEY}]
    )
    work = await _file(client, agent_id, "Cut the release branch", related_ids=[task])
    other = await _file(
        client, agent_id, "Answer a quick question", labels=[{"key": TASK_LABEL_KEY}]
    )

    conversations = SqlAlchemyConversationStore(db_uri)

    def session(title: str) -> Any:
        return conversations.create_conversation(
            title=title, agent_id=IDENTITY_AGENT_ID, project_id=agent_id
        )

    lead, worker, helper, chat = (session(t) for t in ("lead", "worker", "helper", "chat"))
    factory.tickets.link_session(agent_id, task, lead.id)
    factory.tickets.link_session(agent_id, work, worker.id)
    factory.tickets.link_session(agent_id, other, helper.id)
    for conversation, usd in ((lead, 0.75), (worker, 2.5), (helper, 1.0), (chat, 0.25)):
        factory.cost_delta(conversation, None, usd)
    factory._stores["cost_buffer"].flush()

    body = await _spend(client, agent_id)
    assert body["tracked"] is True
    # Every session counts toward the month, the chat that no ticket links too.
    assert body["spent_micros"] == 4_500_000
    assert body["month"] == time.strftime("%Y-%m", time.gmtime())
    assert body["limit_micros"] is None and body["remaining_micros"] is None
    assert body["tasks"]["status"] == "not_calculated"

    assert agent_spend.refresh_task_costs(factory, agent_id)
    tasks = (await _spend(client, agent_id))["tasks"]
    assert tasks["status"] == "ready"
    # The task carries its lead's cost and its work ticket's worker; the unlinked chat
    # belongs to no task.
    assert tasks["by_task"] == {task: 3_250_000, other: 1_000_000}


async def test_the_owner_sets_and_removes_the_monthly_limit(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Guards that the limit is optional, set in micro-dollars, kept across other edits, and
    compared with this month's spend."""
    monkeypatch.setattr(agent_spend, "refresh_if_stale", lambda *_args, **_kwargs: False)
    client = client_for("factory")
    factory = client._transport.app.state.factory
    factory.start_beta_hooks()
    agent_id = await _active_agent(client, db_uri, "Budgeted")

    read = await client.get(f"/v1/omni-agents/{agent_id}", headers=HEADERS)
    assert read.json()["monthly_limit_micros"] is None

    set_limit = await client.patch(
        f"/v1/omni-agents/{agent_id}", json={"monthly_limit_micros": 5_000_000}, headers=HEADERS
    )
    assert set_limit.status_code == 200, set_limit.text
    assert set_limit.json()["monthly_limit_micros"] == 5_000_000

    renamed = await client.patch(
        f"/v1/omni-agents/{agent_id}", json={"description": "ships"}, headers=HEADERS
    )
    assert renamed.json()["monthly_limit_micros"] == 5_000_000

    conversation = SqlAlchemyConversationStore(db_uri).create_conversation(
        title="chat", agent_id=IDENTITY_AGENT_ID, project_id=agent_id
    )
    factory.cost_delta(conversation, None, 6.0)
    factory._stores["cost_buffer"].flush()
    body = await _spend(client, agent_id)
    assert body["limit_micros"] == 5_000_000
    assert body["remaining_micros"] == 0
    assert body["over_limit"] is True

    for bad in (0, -1, 2 * 10**12):
        refused = await client.patch(
            f"/v1/omni-agents/{agent_id}", json={"monthly_limit_micros": bad}, headers=HEADERS
        )
        assert refused.status_code in (400, 422), refused.text

    cleared = await client.patch(
        f"/v1/omni-agents/{agent_id}", json={"monthly_limit_micros": None}, headers=HEADERS
    )
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["monthly_limit_micros"] is None
    assert (await _spend(client, agent_id))["over_limit"] is False


async def test_reading_spend_rebuilds_a_missing_task_cost_snapshot(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that the owner's first look at spend starts the task-cost rebuild, once."""
    import threading

    client = client_for("factory")
    factory = client._transport.app.state.factory
    factory.start_beta_hooks()
    agent_id = await _active_agent(client, db_uri, "Rebuilds")
    task = await _file(client, agent_id, "A task", labels=[{"key": TASK_LABEL_KEY}])
    worker = SqlAlchemyConversationStore(db_uri).create_conversation(
        title="worker", agent_id=IDENTITY_AGENT_ID, project_id=agent_id
    )
    factory.tickets.link_session(agent_id, task, worker.id)
    factory.cost_delta(worker, None, 0.5)
    factory._stores["cost_buffer"].flush()

    assert (await _spend(client, agent_id))["tasks"]["refreshing"] is True
    for thread in threading.enumerate():
        if thread.name == "omni-agent-task-costs":
            thread.join(timeout=30)
    tasks = (await _spend(client, agent_id))["tasks"]
    assert tasks["by_task"] == {task: 500_000}
    # A fresh snapshot isn't rebuilt on the next read.
    assert tasks["refreshing"] is False


async def test_the_chat_shows_spend_and_sets_the_limit_for_managers_only(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Guards that an agent's chat sets the same limit the Settings page shows, and that
    an Editor can neither see spend nor change the limit."""
    monkeypatch.setattr(agent_spend, "refresh_if_stale", lambda *_args, **_kwargs: False)
    client = client_for("factory")
    factory = client._transport.app.state.factory
    factory.start_beta_hooks()
    omni_id = await _omni_with_team(client, db_uri)
    unregister = _register(client)
    try:
        alices = _session(db_uri, omni_id, ALICE)
        worker = SqlAlchemyConversationStore(db_uri).create_conversation(
            title="worker", agent_id=IDENTITY_AGENT_ID, project_id=omni_id
        )
        factory.cost_delta(worker, None, 312.4)
        factory._stores["cost_buffer"].flush()

        failed, shown = await _call(client, alices, BUDGET_TOOL_NAME)
        assert not failed, shown
        assert shown["summary"] == "$312 this month"
        assert shown["limit_micros"] is None

        failed, set_ = await _call(client, alices, BUDGET_TOOL_NAME, action="set", limit_usd=500)
        assert not failed, set_
        assert set_["summary"] == "$312 of $500 this month"
        assert set_["remaining_micros"] == 187_600_000
        # The Settings page reads the limit the chat set.
        assert (await _spend(client, omni_id))["limit_micros"] == 500_000_000

        carols = _session(db_uri, omni_id, CAROL)
        for arguments in ({}, {"action": "remove"}):
            failed, text = await _call(
                client, carols, BUDGET_TOOL_NAME, parse_json=False, **arguments
            )
            assert failed and "needs Manager access" in text
        failed, text = await _call(
            client, alices, BUDGET_TOOL_NAME, parse_json=False, action="set"
        )
        assert failed and "limit_usd is required" in text

        failed, removed = await _call(client, alices, BUDGET_TOOL_NAME, action="remove")
        assert not failed, removed
        assert removed["limit_micros"] is None
        assert (await _spend(client, omni_id))["limit_micros"] is None
    finally:
        for undo in unregister:
            undo()


async def test_spend_is_untracked_where_factory_is_off(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that an agent whose board never turned on reads as untracked, not as $0 spent."""
    client = client_for("")
    agent_id = OmniAgentService(SqlAlchemyProjectStore(db_uri)).create(ALICE, name="Idle").id
    body = await _spend(client, agent_id)
    assert body["tracked"] is False
    assert body["spent_micros"] == 0
    assert body["tasks"]["status"] == "untracked"


async def test_month_window_starts_on_the_first_utc_day() -> None:
    # 2026-12-29T12:00:00Z.
    month, first, today = agent_spend.month_window(1_798_545_600)
    assert month == "2026-12"
    assert today - first == 28
