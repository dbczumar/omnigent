"""An agent's spend: sessions on its project add up to its month's spend and its tasks' costs."""

from __future__ import annotations

import time
from types import SimpleNamespace
from typing import Any

import pytest

from omnigent.factory import agent_spend
from omnigent.factory.beta import attribution_snapshot
from omnigent.factory.share_provider import SqlProjectShareProvider
from omnigent.omni_agents.guidance import BUDGET_TOOL_NAME
from omnigent.omni_agents.scope import TASK_LABEL_KEY
from omnigent.server.auth import LEVEL_EDIT, LEVEL_MANAGE
from omnigent.server.omni_agents import THREAD_LABEL_KEY, OmniAgentService
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    HEADERS,
    IDENTITY_AGENT_ID,
    NATIVE_AGENT_ID,
    client_for,  # noqa: F401
)
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_create import BOB, CAROL, _omni_with_team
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


async def test_a_new_agents_first_chat_counts_toward_its_month(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that a chat opened straight into a new agent's project, as the composer does
    right after the agent is made, turns its board on, so its cost shows against the limit."""
    client = client_for("factory")
    factory = client._transport.app.state.factory
    factory.start_beta_hooks()
    created = await client.post("/v1/omni-agents", json={"name": "Budget desk"}, headers=HEADERS)
    assert created.status_code == 200, created.text
    agent_id = created.json()["id"]
    limited = await client.patch(
        f"/v1/omni-agents/{agent_id}", json={"monthly_limit_micros": 3_000_000}, headers=HEADERS
    )
    assert limited.status_code == 200, limited.text
    assert (await _spend(client, agent_id))["tracked"] is False

    chat = await client.post(
        "/v1/sessions",
        json={
            "project_id": agent_id,
            "agent_id": NATIVE_AGENT_ID,
            "labels": {THREAD_LABEL_KEY: agent_id},
        },
        headers=HEADERS,
    )
    assert chat.status_code == 201, chat.text
    conversation = SqlAlchemyConversationStore(db_uri).get_conversation(chat.json()["id"])
    assert conversation is not None
    factory.cost_delta(conversation, ALICE, 0.25)
    factory._stores["cost_buffer"].flush()

    body = await _spend(client, agent_id)
    assert body["tracked"] is True
    assert body["spent_micros"] == 250_000
    assert body["remaining_micros"] == 2_750_000


async def test_a_sub_agents_cost_counts_toward_its_parent_chats_agent(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that a sub-agent a chat starts, as a native harness's Task tool does, charges
    the agent whose chat it is: the child row carries no project of its own, while Usage
    rolls its cost into the chat's."""
    client = client_for("factory")
    factory = client._transport.app.state.factory
    factory.start_beta_hooks()
    agent_id = await _active_agent(client, db_uri, "Research desk")
    conversations = SqlAlchemyConversationStore(db_uri)
    chat = conversations.create_conversation(
        title="chat", agent_id=IDENTITY_AGENT_ID, project_id=agent_id
    )
    child = conversations.create_conversation(
        kind="sub_agent",
        title="general-purpose:abc",
        parent_conversation_id=chat.id,
        agent_id=IDENTITY_AGENT_ID,
        sub_agent_name="general-purpose",
    )
    stored = conversations.get_conversation(child.id)
    assert stored is not None
    factory.cost_delta(chat, None, 0.25)
    factory.cost_delta(stored, None, 0.5)
    factory._stores["cost_buffer"].flush()

    assert (await _spend(client, agent_id))["spent_micros"] == 750_000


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

    too_high = await client.patch(
        f"/v1/omni-agents/{agent_id}",
        json={"description": "half saved", "monthly_limit_micros": 2 * 10**12},
        headers=HEADERS,
    )
    assert too_high.status_code == 422, too_high.text
    read = await client.get(f"/v1/omni-agents/{agent_id}", headers=HEADERS)
    assert read.json()["description"] == "ships"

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


async def test_spend_and_its_limit_are_for_the_owner_and_managers_only(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Guards that a Manager reads the agent's spend and limit, and an Editor, who still
    reads the agent, gets neither."""
    monkeypatch.setattr(agent_spend, "refresh_if_stale", lambda *_args, **_kwargs: False)
    client = client_for("factory")
    client._transport.app.state.factory.start_beta_hooks()
    agent_id = await _active_agent(client, db_uri, "Shared desk")
    project = SqlAlchemyProjectStore(db_uri).get(agent_id, user_id=ALICE)
    assert project is not None
    shares = SqlProjectShareProvider(db_uri)
    shares.grant(project, BOB, LEVEL_MANAGE, actor=ALICE)
    shares.grant(project, CAROL, LEVEL_EDIT, actor=ALICE)
    limited = await client.patch(
        f"/v1/omni-agents/{agent_id}", json={"monthly_limit_micros": 500_000_000}, headers=HEADERS
    )
    assert limited.status_code == 200, limited.text

    as_bob = {"X-Forwarded-Email": BOB}
    managed = await client.get(f"/v1/omni-agents/{agent_id}", headers=as_bob)
    assert managed.status_code == 200, managed.text
    assert managed.json()["monthly_limit_micros"] == 500_000_000
    bobs_spend = await client.get(f"/v1/omni-agents/{agent_id}/spend", headers=as_bob)
    assert bobs_spend.status_code == 200, bobs_spend.text
    assert bobs_spend.json()["limit_micros"] == 500_000_000

    as_carol = {"X-Forwarded-Email": CAROL}
    edited = await client.get(f"/v1/omni-agents/{agent_id}", headers=as_carol)
    assert edited.status_code == 200, edited.text
    assert edited.json()["access"] == "editor"
    assert "monthly_limit_micros" not in edited.json()
    listed = await client.get("/v1/omni-agents", headers=as_carol)
    assert listed.status_code == 200, listed.text
    shown = [agent for agent in listed.json()["data"] if agent["id"] == agent_id]
    assert shown and all("monthly_limit_micros" not in agent for agent in shown)
    carols_spend = await client.get(f"/v1/omni-agents/{agent_id}/spend", headers=as_carol)
    assert carols_spend.status_code == 403, carols_spend.text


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


def test_task_costs_restart_once_when_the_snapshot_changes_mid_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Guards that a rebuild swapping the snapshot between pages doesn't hide task costs."""
    task = SimpleNamespace(labels=[{"key": TASK_LABEL_KEY}], related_ids=[])
    factory = SimpleNamespace(
        beta_open=lambda _project_id: True,
        tickets=SimpleNamespace(get_tickets=lambda _project_id, ids: dict.fromkeys(ids, task)),
    )
    pages = {
        None: {"items": [{"ticket_id": "a", "micros": 1}], "next_cursor": "a", "as_of": 1},
        "a": {"items": [{"ticket_id": "b", "micros": 2}], "next_cursor": None, "as_of": 1},
    }
    failures = iter([True])

    def read(*_args: Any, after: str | None, **_kwargs: Any) -> dict[str, Any]:
        if after is not None and next(failures, False):
            raise attribution_snapshot.SnapshotUnavailable("changed; restart from page 1")
        return pages[after]

    monkeypatch.setattr(attribution_snapshot, "read_snapshot", read)
    costs = agent_spend.task_costs(factory, "p")
    assert costs["status"] == "ready"
    assert costs["by_task"] == {"a": 1, "b": 2}


def test_format_usd_matches_the_web_ui() -> None:
    """Guards that the chat and the web UI print the same amount."""
    assert agent_spend.format_usd(99_999_999) == "$100"
    assert agent_spend.format_usd(100_500_000) == "$101"
    assert agent_spend.format_usd(4_505_000) == "$4.51"
