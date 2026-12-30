"""A task filed from the Tasks page's New task opens in the agent's chat and gets picked up.

Runs through the real server app. The person creates an agent, files a task on it the way
the Tasks page does, and the task must be what an agent's own task is: the chat about it
opens, and the agent's back office starts a session on it.
"""

from __future__ import annotations

from typing import Any

import pytest

from omnigent.factory.assignees import identity_assignee
from omnigent.factory.identity_store import BACK_OFFICE_IDENTITY_UUID
from omnigent.factory.instructions import FactoryInstructionsProvider
from omnigent.factory.ticket_store import SqlAlchemyProjectTicketStore
from omnigent.factory.ticket_workers import TicketWorkers, open_ticket_worker
from omnigent.factory.tools import FactoryTools
from omnigent.omni_agents.back_office import BACK_OFFICE_SETUP_FAILED
from omnigent.omni_agents.tools import OmniTaskTools
from omnigent.server.routes import omni_agents as omni_agents_routes
from omnigent.server.session_instructions import register_session_instructions_provider
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    HEADERS,
    client_for,  # noqa: F401
)
from tests.server.test_factory_ticket_workers import _settled, _Turns
from tests.server.test_omni_agent_back_office import _stop

pytestmark = pytest.mark.asyncio

BOB = {"X-Forwarded-Email": "bob@example.com"}


async def _created_agent(client: Any) -> dict[str, Any]:
    created = await client.post("/v1/omni-agents", headers=HEADERS, json={"name": "Research"})
    assert created.status_code == 200, created.text
    return created.json()


async def test_a_task_filed_from_new_task_opens_in_the_agent_chat_and_is_picked_up(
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
    turns = _Turns()
    app.state.turn_delivery = turns
    workers = TicketWorkers(app, factory)
    workers.start()
    stops.append(workers.stop)
    try:
        agent = await _created_agent(client)
        agent_id = agent["id"]
        # The agent's sessions run on managed sandboxes, so the back office can start here
        # without a connected host.
        projects = SqlAlchemyProjectStore(db_uri)
        project = projects.get(agent["project_id"], user_id=ALICE)
        assert project is not None
        projects.update(
            agent["project_id"], config={**project.config, "host_type": "managed"}, user_id=ALICE
        )

        # New task, as the Tasks page files it for an agent.
        filed = await client.post(
            f"/v1/omni-agents/{agent_id}/tasks",
            headers=HEADERS,
            json={
                "title": "Summarize the release notes",
                "description": "Last two minor versions.",
                "target_date": "2027-01-08",
                "priority": "none",
            },
        )
        assert filed.status_code == 200, filed.text
        ticket = filed.json()
        ticket_id = ticket["id"]
        assert ticket["number"] is not None

        # The task is a real agent task: it's labeled as one and assigned to the back office.
        stored = SqlAlchemyProjectTicketStore(db_uri).get_ticket(agent["project_id"], ticket_id)
        assert stored is not None
        labels = {label["key"]: label["value"] for label in stored.labels}
        assert "omni-task" in labels
        assert labels["assignee"] == identity_assignee(BACK_OFFICE_IDENTITY_UUID)
        assert labels["target-date"] == "2027-01-08"

        # The chat about the task opens for the person who filed it, and not for anyone else.
        chat_url = f"/v1/omni-agents/{agent_id}/tasks/{ticket_id}/chat"
        opened = await client.get(chat_url, headers=HEADERS)
        assert opened.status_code == 200, opened.text
        assert opened.json()["ticket_id"] == ticket_id
        assert opened.json()["conversation_id"] is None
        assert (await client.get(chat_url, headers=BOB)).status_code == 404

        # The agent picks it up: its back office starts a session on the task.
        await _settled(workers)
        project = factory.project(agent["project_id"])
        back_office = open_ticket_worker(factory, project, ticket_id, BACK_OFFICE_IDENTITY_UUID)
        assert back_office is not None
        assert any(
            session_id == back_office.id and f"T-{ticket['number']}" in text
            for session_id, text in turns.sent
        )
    finally:
        await _stop(stops)


async def test_new_task_refuses_a_blank_title_and_someone_without_the_agent(
    client_for: Any,  # noqa: F811
) -> None:
    client = client_for("factory")
    agent_id = (await _created_agent(client))["id"]
    url = f"/v1/omni-agents/{agent_id}/tasks"

    blank = await client.post(url, headers=HEADERS, json={"title": "   "})
    assert blank.status_code == 422, blank.text
    # An agent that isn't the caller's, and isn't shared with them, isn't found.
    stranger = await client.post(url, headers=BOB, json={"title": "Sneak one in"})
    assert stranger.status_code == 404, stranger.text


async def test_new_task_refuses_a_target_date_that_isnt_a_day(
    client_for: Any,  # noqa: F811
) -> None:
    client = client_for("factory")
    agent_id = (await _created_agent(client))["id"]
    bad = await client.post(
        f"/v1/omni-agents/{agent_id}/tasks",
        headers=HEADERS,
        json={"title": "Ship it", "target_date": "tomorrow"},
    )
    assert bad.status_code == 422, bad.text


async def test_new_task_says_why_when_the_agent_has_no_back_office(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Stands in for a back office that couldn't be set up (retired, or its creation
    # failed), which a fresh test agent can't reach on its own.
    monkeypatch.setattr(omni_agents_routes, "ensure_back_office", lambda *_: False)
    client = client_for("factory")
    agent = await _created_agent(client)
    filed = await client.post(
        f"/v1/omni-agents/{agent['id']}/tasks", headers=HEADERS, json={"title": "Ship it"}
    )
    assert filed.status_code == 200, filed.text
    ticket = filed.json()
    back_office = identity_assignee(BACK_OFFICE_IDENTITY_UUID)
    assert not any(label.get("value") == back_office for label in ticket["labels"])
    events = (
        SqlAlchemyProjectTicketStore(db_uri).list_events(agent["project_id"], ticket["id"]).items
    )
    assert any(
        event.kind == "comment" and event.payload.get("text") == BACK_OFFICE_SETUP_FAILED
        for event in events
    )
