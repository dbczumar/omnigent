"""Work one agent does for another is charged to the agent doing it, and shown on the task."""

from __future__ import annotations

from typing import Any

import pytest

from omnigent.omni_agents import spend as agent_spend
from omnigent.omni_agents.scope import TASK_LABEL_KEY
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from tests.server.routes.test_factory_identity_sessions import (
    HEADERS,
    IDENTITY_AGENT_ID,
    client_for,  # noqa: F401
)
from tests.server.test_omni_agent_spend import _active_agent, _file, _spend

pytestmark = pytest.mark.asyncio


async def _hand_to(client: Any, project_id: str, task_id: str, board_id: str, title: str) -> str:
    """File a task on *board_id* and make it a milestone of *task_id*, as an agent would."""
    child = await _file(client, board_id, title, labels=[{"key": TASK_LABEL_KEY}])
    placed = await client.put(
        f"/v1/projects/{project_id}/tickets/{task_id}/children",
        json={"child_ticket_id": child, "child_project_id": board_id},
        headers=HEADERS,
    )
    assert placed.status_code == 200, placed.text
    return child


async def test_the_agent_doing_the_work_pays_and_the_requesters_task_shows_it(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Guards that a task handed to another agent counts against that agent's month only, and
    that each requesting task lists what it cost there, by the agent that paid."""
    refreshed: list[str] = []

    def record(_factory: Any, project_id: str, **_kwargs: Any) -> bool:
        refreshed.append(project_id)
        return False

    monkeypatch.setattr(agent_spend, "refresh_if_stale", record)
    client = client_for("factory")
    factory = client._transport.app.state.factory
    factory.start_beta_hooks()
    omni = await _active_agent(client, db_uri, "Omni")
    authoring = await _active_agent(client, db_uri, "Authoring PRs")

    fix = await _file(client, omni, "Fix the flaky login test", labels=[{"key": TASK_LABEL_KEY}])
    docs = await _file(client, omni, "Update the setup docs", labels=[{"key": TASK_LABEL_KEY}])
    fix_pr = await _hand_to(client, omni, fix, authoring, "Open a PR fixing the login test")
    docs_pr = await _hand_to(client, omni, docs, authoring, "Open a PR for the setup docs")

    conversations = SqlAlchemyConversationStore(db_uri)

    def session(project_id: str, ticket_id: str, usd: float) -> None:
        conversation = conversations.create_conversation(
            title="work", agent_id=IDENTITY_AGENT_ID, project_id=project_id
        )
        factory.tickets.link_session(project_id, ticket_id, conversation.id)
        factory.cost_delta(conversation, None, usd)

    session(omni, fix, 0.5)
    session(authoring, fix_pr, 2.5)
    session(authoring, docs_pr, 1.25)
    factory._stores["cost_buffer"].flush()

    # The sessions doing the handed-off work count against the agent doing it.
    requester = await _spend(client, omni)
    assert requester["spent_micros"] == 500_000
    assert (await _spend(client, authoring))["spent_micros"] == 3_750_000
    # Before the doing agent's task costs are calculated, the task still says who pays.
    assert requester["tasks"]["via"] == {
        fix: [{"agent_id": authoring, "agent_name": "Authoring PRs", "micros": None}],
        docs: [{"agent_id": authoring, "agent_name": "Authoring PRs", "micros": None}],
    }
    # Reading the requester's spend starts rebuilding the paying agent's costs too.
    assert authoring in refreshed

    assert agent_spend.refresh_task_costs(factory, omni)
    assert agent_spend.refresh_task_costs(factory, authoring)
    requester = await _spend(client, omni)
    assert requester["spent_micros"] == 500_000
    assert requester["tasks"]["by_task"] == {fix: 500_000}
    # Each requesting task shows its own share of the doing agent's work.
    assert requester["tasks"]["via"] == {
        fix: [{"agent_id": authoring, "agent_name": "Authoring PRs", "micros": 2_500_000}],
        docs: [{"agent_id": authoring, "agent_name": "Authoring PRs", "micros": 1_250_000}],
    }
    # The doing agent's Managers see one total, with each task's cost on its own board.
    doer = await _spend(client, authoring)
    assert doer["spent_micros"] == 3_750_000
    assert doer["tasks"]["by_task"] == {fix_pr: 2_500_000, docs_pr: 1_250_000}
    assert doer["tasks"]["via"] == {}


async def test_two_milestones_on_one_agent_add_up_under_that_agent(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Guards that a task's work on one other agent is one entry, summed, and that a
    milestone on the task's own board isn't listed as paid by anyone else."""
    monkeypatch.setattr(agent_spend, "refresh_if_stale", lambda *_args, **_kwargs: False)
    client = client_for("factory")
    factory = client._transport.app.state.factory
    factory.start_beta_hooks()
    omni = await _active_agent(client, db_uri, "Omni")
    authoring = await _active_agent(client, db_uri, "Authoring PRs")

    task = await _file(client, omni, "Ship the release", labels=[{"key": TASK_LABEL_KEY}])
    first = await _hand_to(client, omni, task, authoring, "Bump the version")
    second = await _hand_to(client, omni, task, authoring, "Write the changelog")
    await _hand_to(client, omni, task, omni, "Announce it")

    conversations = SqlAlchemyConversationStore(db_uri)
    for ticket_id, usd in ((first, 1.0), (second, 0.5)):
        conversation = conversations.create_conversation(
            title="work", agent_id=IDENTITY_AGENT_ID, project_id=authoring
        )
        factory.tickets.link_session(authoring, ticket_id, conversation.id)
        factory.cost_delta(conversation, None, usd)
    factory._stores["cost_buffer"].flush()
    assert agent_spend.refresh_task_costs(factory, authoring)

    via = (await _spend(client, omni))["tasks"]["via"]
    assert via == {
        task: [{"agent_id": authoring, "agent_name": "Authoring PRs", "micros": 1_500_000}]
    }
