"""A task on an agent whose router has no session is a stalled question under Needs you.

Runs through the real server app. The person files a task on an agent before its router
has a session, so nothing picks the task up. The Tasks list must ask about it once, and
its answers must start the router or cancel the task, for every task the question covers.
"""

from __future__ import annotations

from typing import Any

import pytest

from omnigent.factory import recovery_asks
from omnigent.factory.assignees import project_roles
from omnigent.factory.instructions import FactoryInstructionsProvider
from omnigent.factory.recovery_asks import not_started_ask_id
from omnigent.factory.ticket_workers import TicketWorkers
from omnigent.factory.tools import FactoryTools
from omnigent.omni_agents.tools import OmniTaskTools
from omnigent.server.session_instructions import register_session_instructions_provider
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    HEADERS,
    client_for,  # noqa: F401
)
from tests.server.test_factory_ticket_workers import _Turns
from tests.server.test_omni_agent_back_office import _stop

pytestmark = pytest.mark.asyncio

BOB = {"X-Forwarded-Email": "bob@example.com"}


async def _stalled_agent(client: Any, db_uri: str, name: str) -> tuple[Any, dict[str, Any]]:
    """An agent with one task filed on it, and no router session to start it.

    The agent's workers are built but never started, so nothing reconciles its tasks, the
    way a board whose router is down sees them.
    """
    app = client._transport.app
    factory = app.state.factory
    app.state.turn_delivery = _Turns()
    app.state.ticket_workers = TicketWorkers(app, factory)
    created = await client.post("/v1/omni-agents", headers=HEADERS, json={"name": name})
    assert created.status_code == 200, created.text
    agent = created.json()
    # The agent's sessions run on managed sandboxes, so a session can start without a host.
    projects = SqlAlchemyProjectStore(db_uri)
    project = projects.get(agent["project_id"], user_id=ALICE)
    assert project is not None
    projects.update(
        agent["project_id"], config={**project.config, "host_type": "managed"}, user_id=ALICE
    )
    filed = await client.post(
        f"/v1/omni-agents/{agent['id']}/tasks",
        headers=HEADERS,
        json={"title": f"Summarize for {name}", "priority": "none"},
    )
    assert filed.status_code == 200, filed.text
    return agent, filed.json()


@pytest.fixture(autouse=True)
def _no_grace(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Tasks here count as stalled at once, except in the test of the grace itself."""
    if (
        request.node.name
        != "test_a_task_filed_moments_ago_is_not_asked_about_while_its_router_starts"
    ):
        monkeypatch.setattr(recovery_asks, "NOT_STARTED_GRACE_SECONDS", 0)


async def _listed(client: Any, headers: dict[str, str]) -> dict[str, Any]:
    listed = await client.get("/v1/factory/tasks", headers=headers)
    assert listed.status_code == 200, listed.text
    return listed.json()


def _ask_for(listed: dict[str, Any], agent: dict[str, Any]) -> dict[str, Any] | None:
    return next(
        (
            ask
            for ask in listed["recovery_asks"]
            if ask["id"] == not_started_ask_id(agent["project_id"])
        ),
        None,
    )


async def test_a_task_its_router_cant_start_is_asked_about_once_and_starting_it_starts_the_router(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    app = client._transport.app
    factory = app.state.factory
    stops = [
        register_session_instructions_provider(FactoryInstructionsProvider(factory)),
        factory.register_tool_provider(FactoryTools(factory)),
        factory.register_tool_provider(OmniTaskTools(factory)),
    ]
    try:
        agent, task = await _stalled_agent(client, db_uri, "Scout")
        listed = await _listed(client, HEADERS)
        row = next(row for row in listed["data"] if row["id"] == task["id"])
        assert row["started"] is False
        assert row["needs_you"] is False

        ask = _ask_for(listed, agent)
        assert ask is not None
        assert [option["label"] for option in ask["options"]] == [
            "Start it now",
            "Cancel the task",
        ]
        assert ask["ticket_ids"] == [{"project_id": agent["project_id"], "ticket_id": task["id"]}]
        assert ask["question"] == "Scout isn't running, so 1 task can't start."
        # Stable across reads, so the row's answers don't flicker.
        again = _ask_for(await _listed(client, HEADERS), agent)
        assert again == ask

        # Another person sees no question about someone else's agent.
        assert _ask_for(await _listed(client, BOB), agent) is None
        foreign = await client.post(
            f"/v1/omni-agents/recovery-asks/{ask['id']}/answer",
            headers=BOB,
            json={"option": "start"},
        )
        assert foreign.status_code == 404, foreign.text

        answered = await client.post(
            f"/v1/omni-agents/recovery-asks/{ask['id']}/answer",
            headers=HEADERS,
            json={"option": "start"},
        )
        assert answered.status_code == 200, answered.text

        # The router has a session now, so the question is gone and a second answer says so.
        listed = await _listed(client, HEADERS)
        assert _ask_for(listed, agent) is None
        roles = project_roles(factory.identities, factory.project(agent["project_id"]))
        assert roles.router is not None and roles.sessions[roles.router] is not None
        again = await client.post(
            f"/v1/omni-agents/recovery-asks/{ask['id']}/answer",
            headers=HEADERS,
            json={"option": "start"},
        )
        assert again.status_code == 409, again.text
    finally:
        await _stop(stops)


async def test_cancelling_a_stalled_task_cancels_it_and_a_second_answer_conflicts(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    agent, task = await _stalled_agent(client, db_uri, "Archivist")
    ask = _ask_for(await _listed(client, HEADERS), agent)
    assert ask is not None

    cancelled = await client.post(
        f"/v1/omni-agents/recovery-asks/{ask['id']}/answer",
        headers=HEADERS,
        json={"option": "cancel"},
    )
    assert cancelled.status_code == 200, cancelled.text

    listed = await _listed(client, HEADERS)
    row = next(row for row in listed["data"] if row["id"] == task["id"])
    assert row["state"] == "done"
    assert row["canceled"] is True
    assert _ask_for(listed, agent) is None

    again = await client.post(
        f"/v1/omni-agents/recovery-asks/{ask['id']}/answer",
        headers=HEADERS,
        json={"option": "cancel"},
    )
    assert again.status_code == 409, again.text


async def test_an_answer_the_question_doesnt_offer_is_refused(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    agent, _task = await _stalled_agent(client, db_uri, "Clerk")
    ask = _ask_for(await _listed(client, HEADERS), agent)
    assert ask is not None
    bad = await client.post(
        f"/v1/omni-agents/recovery-asks/{ask['id']}/answer",
        headers=HEADERS,
        json={"option": "restart"},
    )
    assert bad.status_code == 422, bad.text
    unknown = await client.post(
        "/v1/omni-agents/recovery-asks/not-started:missing/answer",
        headers=HEADERS,
        json={"option": "start"},
    )
    assert unknown.status_code == 404, unknown.text


async def test_a_task_filed_moments_ago_is_not_asked_about_while_its_router_starts(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    agent, _ = await _stalled_agent(client, db_uri, "Fresh")
    assert _ask_for(await _listed(client, HEADERS), agent) is None


async def test_an_editor_is_asked_only_about_their_own_stalled_tasks(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    agent, alices = await _stalled_agent(client, db_uri, "Scribe")
    granted = await client.put(
        f"/v1/projects/{agent['project_id']}/factory/shares/bob@example.com",
        headers=HEADERS,
        json={"level": "editor"},
    )
    assert granted.status_code == 200, granted.text

    # Alice's task isn't Bob's to see, so he has nothing to answer and can't cancel it.
    assert _ask_for(await _listed(client, BOB), agent) is None
    refused = await client.post(
        f"/v1/omni-agents/recovery-asks/{not_started_ask_id(agent['project_id'])}/answer",
        headers=BOB,
        json={"option": "cancel"},
    )
    assert refused.status_code == 409, refused.text

    bobs = await client.post(
        f"/v1/omni-agents/{agent['id']}/tasks",
        headers=BOB,
        json={"title": "Bob's summary", "priority": "none"},
    )
    assert bobs.status_code == 200, bobs.text
    ask = _ask_for(await _listed(client, BOB), agent)
    assert ask is not None
    assert [ref["ticket_id"] for ref in ask["ticket_ids"]] == [bobs.json()["id"]]

    cancelled = await client.post(
        f"/v1/omni-agents/recovery-asks/{ask['id']}/answer", headers=BOB, json={"option": "cancel"}
    )
    assert cancelled.status_code == 200, cancelled.text
    rows = {row["id"]: row for row in (await _listed(client, HEADERS))["data"]}
    assert rows[bobs.json()["id"]]["canceled"] is True
    assert rows[alices["id"]]["state"] != "done"
    # The owner still sees their own stalled task.
    owners = _ask_for(await _listed(client, HEADERS), agent)
    assert owners is not None
    assert [ref["ticket_id"] for ref in owners["ticket_ids"]] == [alices["id"]]
