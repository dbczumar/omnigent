"""An Omni Agent's skills reach the projects scaled up from its tasks, and worker saves land there.

Runs through the real server app: the Factory MCP gateway a session's tool bridge calls,
the skill routes a person answers through, and the session init the runner receives.
Alice owns the agent, Bob is an Editor, and the task for Bob is the one scaled up.
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

import pytest

from omnigent.factory.instructions import FactoryInstructionsProvider
from omnigent.factory.share_provider import SqlProjectShareProvider
from omnigent.omni_agents import skill_delivery as agent_skills_module
from omnigent.omni_agents.skill_delivery import AgentSkillsProvider, push_agent_skill_changes
from omnigent.omni_agents.skill_tools import OmniSkillsInstructionsProvider, OmniSkillTools
from omnigent.omni_agents.skills import read_skills
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from omnigent.runner.session_init_protocol import SESSION_INIT_PAYLOAD_KEY
from omnigent.server.auth import LEVEL_MANAGE
from omnigent.server.session_instructions import (
    register_session_instructions_provider,
    with_session_instructions,
)
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    HEADERS,
    client_for,  # noqa: F401
)
from tests.server.routes.test_factory_routes import BOB
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_scope import _session, _shared_agent, _task
from tests.server.test_omni_agent_sessions import _agent_project, _register
from tests.server.test_omni_agent_worker_scope import worker_for

pytestmark = pytest.mark.asyncio

CHECKLIST = "1. Every new column has a default.\n2. Indexes are added online.\n"
MIGRATIONS = {
    "description": "Checklist for reviewing database migrations",
    "instructions": CHECKLIST,
}


def _as(user: str) -> dict[str, str]:
    return {"X-Forwarded-Email": user}


def _setup(client: Any) -> list[Any]:
    """Register the providers as server startup does; these test apps skip startup."""
    factory = client._transport.app.state.factory
    return [
        *_register(client),
        register_session_instructions_provider(AgentSkillsProvider(factory)),
        register_session_instructions_provider(OmniSkillsInstructionsProvider(factory)),
        register_session_instructions_provider(FactoryInstructionsProvider(factory)),
        factory.register_tool_provider(OmniSkillTools(factory)),
    ]


async def _put_skill(client: Any, project_id: str, name: str, body: dict[str, str]) -> None:
    saved = await client.put(
        f"/v1/omni-agents/{project_id}/skills/{name}", json=body, headers=HEADERS
    )
    assert saved.status_code == 200, saved.text


async def _scale_up(client: Any, db_uri: str, board: str, task: str) -> str:
    """Scale *task* up as the agent's Manager, and return the project it became."""
    failed, made = await _call(
        client, _session(db_uri, board, ALICE), "omni_task_scale_up", task_id=task
    )
    assert not failed, made
    return str(made["project_id"])


async def _init(db_uri: str, project_id: str, *, role: bool = False) -> dict[str, Any]:
    """The init a session on *project_id* is launched with, as its runner receives it."""
    headers = _session(db_uri, project_id, ALICE, role=role)
    conversation = SqlAlchemyConversationStore(db_uri).get_conversation(
        headers[ORCHESTRATION_SOURCE_HEADER]
    )
    assert conversation is not None
    body = await with_session_instructions({SESSION_INIT_PAYLOAD_KEY: {}}, conversation)
    envelope = body[SESSION_INIT_PAYLOAD_KEY]
    assert isinstance(envelope, dict)
    return envelope


def _names(skills: Any) -> list[str]:
    return [skill["name"] for skill in skills]


@pytest.fixture
def app_client(client_for: Any) -> Any:  # noqa: F811
    client = client_for("factory")
    unregister = _setup(client)
    yield client
    for stop in unregister:
        stop()


async def test_a_scaled_up_project_gets_its_agents_skills(app_client: Any, db_uri: str) -> None:
    board = await _shared_agent(app_client, db_uri)
    activated = await app_client.post(f"/v1/omni-agents/{board}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    await _put_skill(app_client, board, "review-migrations", MIGRATIONS)
    bob_task = await _task(app_client, _session(db_uri, board, BOB), "Add the orders index")
    scaled = await _scale_up(app_client, db_uri, board, bob_task)

    # A lead or worker on the scaled-up project gets the agent's skill, not an empty set.
    init = await _init(db_uri, scaled, role=True)
    assert "review-migrations" in _names(init["agent_skills"])
    # The agent's index names it in the scaled-up project's startup text too.
    assert "review-migrations" in init["session_instructions"]
    # The project itself stores no skills: the agent's are the only copy.
    factory = app_client._transport.app.state.factory
    assert read_skills(factory, scaled) == []


async def test_a_skill_edit_reaches_the_scaled_up_project_live(
    app_client: Any,
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    board = await _shared_agent(app_client, db_uri)
    activated = await app_client.post(f"/v1/omni-agents/{board}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    bob_task = await _task(app_client, _session(db_uri, board, BOB), "Add the orders index")
    scaled = await _scale_up(app_client, db_uri, board, bob_task)

    pushed: list[str] = []
    done = asyncio.Event()

    def record(_app: Any, project: Any) -> None:
        pushed.append(project.id)
        if len(pushed) >= 2:
            done.set()

    monkeypatch.setattr(agent_skills_module, "agent_skills_changed", record)
    stop = push_agent_skill_changes(app_client._transport.app, asyncio.get_running_loop())
    try:
        await _put_skill(app_client, board, "review-migrations", MIGRATIONS)
        await asyncio.wait_for(done.wait(), timeout=5)
        assert pushed == [board, scaled]
    finally:
        stop()


async def test_a_team_members_own_skills_stay_its_own(app_client: Any, db_uri: str) -> None:
    board = await _shared_agent(app_client, db_uri)
    activated = await app_client.post(f"/v1/omni-agents/{board}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    await _put_skill(app_client, board, "review-migrations", MIGRATIONS)
    # Another agent on the team, with its own skill and no link to the board's tasks.
    member = _agent_project(db_uri, name="Triage")
    activated = await app_client.post(f"/v1/omni-agents/{member}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    await _put_skill(
        app_client,
        member,
        "triage-bugs",
        {"description": "Sort incoming bug reports", "instructions": "Label each one."},
    )

    names = _names((await _init(db_uri, member, role=True))["agent_skills"])
    assert "triage-bugs" in names
    assert "review-migrations" not in names


async def test_a_worker_save_on_a_scaled_up_project_waits_for_the_requesters_ok_on_the_agent(
    app_client: Any,
    db_uri: str,
) -> None:
    board = await _shared_agent(app_client, db_uri)
    activated = await app_client.post(f"/v1/omni-agents/{board}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    bob_task = await _task(app_client, _session(db_uri, board, BOB), "Add the orders index")
    scaled = await _scale_up(app_client, db_uri, board, bob_task)
    failed, ticket = await _call(
        app_client, _session(db_uri, scaled, ALICE, role=True), "ticket_create", title="Draft"
    )
    assert not failed, ticket
    worker = worker_for(db_uri, scaled, ticket["id"])

    failed, asked = await _call(
        app_client,
        worker,
        "omni_skill_write",
        name="migration-checklist",
        description="Checklist for schema migrations",
        instructions=CHECKLIST,
    )
    assert not failed and asked["status"] == "needs_ok", asked
    # The card names the agent the skill is saved on, not the scaled-up project.
    assert board in asked["ask"] and scaled not in asked["ask"]

    factory = app_client._transport.app.state.factory
    assert "migration-checklist" not in [skill.name for skill in read_skills(factory, board)]
    route = f"/v1/omni-agents/{board}/skill-saves/{asked['save']}"
    assert (
        await app_client.post(route, json={"choice": "everyone"}, headers=_as(ALICE))
    ).status_code == 404
    saved = await app_client.post(route, json={"choice": "everyone"}, headers=_as(BOB))
    assert saved.status_code == 200 and saved.json()["status"] == "saved", saved.text
    [skill] = [s for s in read_skills(factory, board) if s.name == "migration-checklist"]
    assert skill.updated_by == BOB
    assert read_skills(factory, scaled) == []


async def test_a_project_claiming_a_task_it_isnt_linked_to_gets_no_skills(
    app_client: Any,
    db_uri: str,
) -> None:
    board = await _shared_agent(app_client, db_uri)
    activated = await app_client.post(f"/v1/omni-agents/{board}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    await _put_skill(app_client, board, "review-migrations", MIGRATIONS)
    bob_task = await _task(app_client, _session(db_uri, board, BOB), "Add the orders index")
    # A project whose config names the task, which doesn't name the project back.
    claimed = SqlAlchemyProjectStore(db_uri).create(
        uuid.uuid4().hex,
        name="Claimed",
        user_id=ALICE,
        config={"omni_task": {"board": board, "ticket_id": bob_task}},
    )

    assert "agent_skills" not in await _init(db_uri, claimed.id, role=True)


async def _cited_save_on_scaled_up(
    app_client: Any, db_uri: str, board: str, scaled: str
) -> dict[str, Any]:
    """A worker on *scaled* saves a skill citing a ticket, as the requester is Bob's task."""
    failed, ticket = await _call(
        app_client, _session(db_uri, scaled, ALICE, role=True), "ticket_create", title="Draft"
    )
    assert not failed, ticket
    worker = worker_for(db_uri, scaled, ticket["id"])
    failed, asked = await _call(
        app_client,
        worker,
        "omni_skill_write",
        name="migration-checklist",
        description="Checklist for schema migrations",
        instructions=CHECKLIST,
        source={"kind": "ticket", "ref": "orders-index"},
    )
    assert not failed, asked
    return asked


async def test_an_editors_cited_save_on_a_scaled_up_task_waits_for_a_card(
    app_client: Any,
    db_uri: str,
) -> None:
    board = await _shared_agent(app_client, db_uri)
    activated = await app_client.post(f"/v1/omni-agents/{board}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    bob_task = await _task(app_client, _session(db_uri, board, BOB), "Add the orders index")
    scaled = await _scale_up(app_client, db_uri, board, bob_task)

    asked = await _cited_save_on_scaled_up(app_client, db_uri, board, scaled)
    # Bob is an Editor on the agent, so a ticket cite doesn't share the skill for everyone.
    assert asked["status"] == "needs_ok", asked
    factory = app_client._transport.app.state.factory
    assert "migration-checklist" not in [skill.name for skill in read_skills(factory, board)]
    assert read_skills(factory, scaled) == []


async def test_a_scaled_up_manager_who_is_an_editor_on_the_agent_still_gets_a_card(
    app_client: Any,
    db_uri: str,
) -> None:
    board = await _shared_agent(app_client, db_uri)
    activated = await app_client.post(f"/v1/omni-agents/{board}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    bob_task = await _task(app_client, _session(db_uri, board, BOB), "Add the orders index")
    scaled = await _scale_up(app_client, db_uri, board, bob_task)
    # Bob manages the scaled-up project, but his level is judged on the agent, where he edits.
    project = SqlAlchemyProjectStore(db_uri).get(scaled, user_id=ALICE)
    assert project is not None
    SqlProjectShareProvider(db_uri).grant(project, BOB, LEVEL_MANAGE, actor=ALICE)

    asked = await _cited_save_on_scaled_up(app_client, db_uri, board, scaled)
    assert asked["status"] == "needs_ok", asked
    factory = app_client._transport.app.state.factory
    assert "migration-checklist" not in [skill.name for skill in read_skills(factory, board)]
