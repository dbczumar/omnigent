"""Work any agent might ask for goes to one reusable specialist agent, not a role per board.

Through the real server app: an agent's back office lists the owner's agents with whether
its board may file on each, reuses a fitting one (picking it first when it can't file there
yet) or makes one, and files the work on it. A role becomes an agent with its instructions
and memory. Every one of these tools is on the Factory MCP service, which the coordinator's
allowlist admits.
"""

from __future__ import annotations

from typing import Any

import pytest

from omnigent.factory.beta.memory import ProjectMemory, working_state_path
from omnigent.factory.coordinator_tools import COORDINATOR_TOOLS_PARAMS
from omnigent.factory.identity_store import (
    BACK_OFFICE_IDENTITY_UUID,
    LEAD_IDENTITY_ID,
    SqlAlchemyProjectIdentityStore,
)
from omnigent.factory.project_settings import factory_settings
from omnigent.factory.ticket_store import SqlAlchemyProjectTicketStore
from omnigent.factory.ticket_workers import open_ticket_worker
from omnigent.omni_agents.back_office import BACK_OFFICE_SECTION
from omnigent.omni_agents.guidance import (
    AGENT_CREATE_TOOL_NAME,
    AGENT_LIST_TOOL_NAME,
    AGENT_USE_TOOL_NAME,
)
from omnigent.omni_agents.tools import OmniTaskTools, specialty_kind
from omnigent.policies.builtins.tool_allowlist import allow_only_tools
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from omnigent.stores.conversation_store import PROJECT_IDENTITY_LABEL_KEY
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    _agent_in,
    client_for,  # noqa: F401
)
from tests.server.test_factory_ticket_workers import _settled
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_back_office import _activated, _as_session, _stop
from tests.server.test_omni_agent_create import _plain_board
from tests.server.test_omni_agent_scope import _session

pytestmark = pytest.mark.asyncio

REVIEWER = "Omnigent code reviewer"


def _back_office(db_uri: str, project_id: str) -> dict[str, str]:
    """Headers of a back-office session on *project_id*."""
    conversations = SqlAlchemyConversationStore(db_uri)
    session = _agent_in(db_uri, project_id)
    session_id = session[ORCHESTRATION_SOURCE_HEADER]
    conversations.set_labels(session_id, {PROJECT_IDENTITY_LABEL_KEY: BACK_OFFICE_IDENTITY_UUID})
    assert SqlAlchemyProjectIdentityStore(db_uri).set_active_session(
        project_id, BACK_OFFICE_IDENTITY_UUID, session_id
    )
    return session


async def _listed(client: Any, headers: dict[str, str]) -> dict[str, dict[str, Any]]:
    failed, listing = await _call(client, headers, AGENT_LIST_TOOL_NAME)
    assert not failed, listing
    return {row["name"]: row for row in listing["data"]}


def _readers(db_uri: str, project_id: str) -> list[str]:
    project = SqlAlchemyProjectStore(db_uri).get(project_id, user_id=ALICE)
    assert project is not None
    return factory_settings(project.config).get("board_readers") or []


async def test_the_back_office_makes_a_reviewer_when_none_fits_then_files_the_review_there(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    omni_id, _workers, _turns, stops = await _activated(client, db_uri)
    try:
        office = _back_office(db_uri, omni_id)
        # A role session lists agents for filing, so none has a thread to message.
        assert REVIEWER not in await _listed(client, office)

        failed, made = await _call(
            client,
            office,
            AGENT_CREATE_TOOL_NAME,
            name=REVIEWER,
            description="Reviews code changes before they merge",
            kind="code-review",
        )
        assert not failed, made
        assert (made["name"], made["kind"]) == (REVIEWER, "code-review")
        assert made["parent_id"] == omni_id

        row = (await _listed(client, office))[REVIEWER]
        assert row["id"] == made["id"]
        assert row["can_file"] is True
        assert row["session_id"] is None
        assert "project_ticket_file" in row["intake"]
    finally:
        await _stop(stops)


async def test_a_second_agent_reuses_the_reviewer_instead_of_making_its_own(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    omni_id, _workers, _turns, stops = await _activated(client, db_uri)
    try:
        front = _agent_in(db_uri, omni_id)
        made = {}
        for name in (REVIEWER, "Docs"):
            failed, made[name] = await _call(client, front, AGENT_CREATE_TOOL_NAME, name=name)
            assert not failed, made[name]
        reviewer_id, docs_id = made[REVIEWER]["id"], made["Docs"]["id"]
        assert made[REVIEWER]["kind"] == specialty_kind(REVIEWER) == "omnigent-code-reviewer"

        # Docs' back office finds the reviewer Omni made, which it can't file on yet.
        office = _back_office(db_uri, docs_id)
        listed = await _listed(client, office)
        assert listed[REVIEWER]["can_file"] is False
        assert "Docs" not in listed

        failed, picked = await _call(
            client, office, AGENT_USE_TOOL_NAME, agent_id=reviewer_id, kind="code-review"
        )
        assert not failed, picked
        assert picked == {
            "id": reviewer_id,
            "name": REVIEWER,
            "kind": "code-review",
            "can_file": True,
        }
        assert _readers(db_uri, reviewer_id) == [omni_id, docs_id]
        assert (await _listed(client, office))[REVIEWER]["can_file"] is True
        # Picking again changes nothing, and one reviewer serves both agents.
        failed, again = await _call(client, office, AGENT_USE_TOOL_NAME, agent_id=reviewer_id)
        assert not failed, again
        assert again["kind"] == "omnigent-code-reviewer"
        assert _readers(db_uri, reviewer_id) == [omni_id, docs_id]
        owned = [
            p.name
            for p in SqlAlchemyProjectStore(db_uri).list(user_id=ALICE)
            if p.name == REVIEWER
        ]
        assert owned == [REVIEWER]

        # Never itself, and never an agent its owner doesn't own.
        failed, refused = await _call(client, office, AGENT_USE_TOOL_NAME, agent_id=docs_id)
        assert failed and "not found" in refused
        bobs = SqlAlchemyProjectStore(db_uri).create(
            "b" * 32,
            name="Bob's reviewer",
            user_id="bob@example.com",
            config={"omni_agent": {"v": 1, "instructions": ""}},
        )
        failed, refused = await _call(client, office, AGENT_USE_TOOL_NAME, agent_id=bobs.id)
        assert failed and "not found" in refused
    finally:
        await _stop(stops)


async def test_picking_a_specialist_needs_manager_access_and_an_agents_board(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    omni_id, _workers, _turns, stops = await _activated(client, db_uri)
    try:
        failed, made = await _call(
            client, _agent_in(db_uri, omni_id), AGENT_CREATE_TOOL_NAME, name=REVIEWER
        )
        assert not failed, made
        plain = _plain_board(db_uri)
        failed, refused = await _call(
            client, _session(db_uri, plain, ALICE), AGENT_USE_TOOL_NAME, agent_id=made["id"]
        )
        assert failed and "only works in an Omni Agent" in refused
        failed, refused = await _call(
            client, _back_office(db_uri, omni_id), AGENT_USE_TOOL_NAME, agent_id="x" * 65
        )
        assert failed and "Invalid arguments" in refused
    finally:
        await _stop(stops)


async def test_a_role_becomes_an_agent_with_its_instructions_and_memory(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    omni_id, _workers, _turns, stops = await _activated(client, db_uri)
    factory = client._transport.app.state.factory
    try:
        office = _back_office(db_uri, omni_id)
        instructions = "Review each change for bugs and missing tests."
        failed, role = await _call(
            client, office, "identity_create", name="Reviewer", instructions=instructions
        )
        assert not failed, role
        memory = ProjectMemory(factory.beta, omni_id)
        learned = f"/identities/{role['id']}/gotchas/flaky-tests"
        memory.write(learned, "The sharing tests are flaky under load; rerun once.")
        memory.write(working_state_path(role["id"]), "Halfway through a review")
        memory.write(working_state_path(role["id"], "t1"), "On ticket t1")

        failed, made = await _call(
            client,
            office,
            AGENT_CREATE_TOOL_NAME,
            name=REVIEWER,
            from_role=role["id"],
            kind="code-review",
        )
        assert not failed, made
        assert made["kind"] == "code-review"
        assert made["from_role"] == {"id": role["id"], "name": "Reviewer", "memory_copied": 1}
        project = SqlAlchemyProjectStore(db_uri).get(made["id"], user_id=ALICE)
        assert project is not None
        assert factory_settings(project.config).get("mandate") == instructions

        # What the role learned is the new agent's shared memory; its checkpoints stay.
        copied = ProjectMemory(factory.beta, made["id"])
        entry = copied.read("/project/gotchas/flaky-tests")
        assert entry is not None and "rerun once" in entry["text"]
        assert copied.read("/project/working-state") is None
        assert copied.read("/project/tickets/t1/working-state") is None
        # The role stays on the board until a person retires it.
        identities = SqlAlchemyProjectIdentityStore(db_uri)
        assert identities.identity_exists(omni_id, role["id"])

        # The roles that run the board, and unknown ones, never convert.
        for role_id in (LEAD_IDENTITY_ID, BACK_OFFICE_IDENTITY_UUID, "f" * 32):
            failed, refused = await _call(
                client, office, AGENT_CREATE_TOOL_NAME, name="Board copy", from_role=role_id
            )
            assert failed, refused
        assert "Board copy" not in {
            p.name for p in SqlAlchemyProjectStore(db_uri).list(user_id=ALICE)
        }
    finally:
        await _stop(stops)


async def test_the_back_office_files_a_tasks_review_on_the_reviewer_it_picked(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    omni_id, workers, _turns, stops = await _activated(client, db_uri)
    factory = client._transport.app.state.factory
    try:
        front = _agent_in(db_uri, omni_id)
        failed, task = await _call(
            client, front, "omni_task_record", title="Review the deploy fix"
        )
        assert not failed, task
        await _settled(workers)
        worker = open_ticket_worker(
            factory, factory.project(omni_id), task["id"], BACK_OFFICE_IDENTITY_UUID
        )
        assert worker is not None
        office = _as_session(db_uri, worker.id)

        failed, made = await _call(client, office, AGENT_CREATE_TOOL_NAME, name=REVIEWER)
        assert not failed, made
        failed, filed = await _call(
            client,
            office,
            "project_ticket_file",
            project_id=made["id"],
            title="Review the fix",
            description=f"For task T-{task['number']}.",
        )
        assert not failed, filed
        ticket = SqlAlchemyProjectTicketStore(db_uri).get_ticket(made["id"], filed["id"])
        assert ticket is not None and ticket.title == "Review the fix"

        # Another role's session on the board still can't file across boards.
        other = _agent_in(db_uri, omni_id)
        SqlAlchemyConversationStore(db_uri).set_labels(
            other[ORCHESTRATION_SOURCE_HEADER], {PROJECT_IDENTITY_LABEL_KEY: "e" * 32}
        )
        failed, refused = await _call(
            client, other, "project_ticket_file", project_id=made["id"], title="Sneak in"
        )
        assert failed and "Lead" in refused
    finally:
        await _stop(stops)


def test_the_coordinators_allowlist_admits_the_specialist_tools() -> None:
    evaluate = allow_only_tools(**COORDINATOR_TOOLS_PARAMS)
    names = {schema["name"] for schema in OmniTaskTools.__new__(OmniTaskTools).tools()}
    for tool in (AGENT_LIST_TOOL_NAME, AGENT_CREATE_TOOL_NAME, AGENT_USE_TOOL_NAME):
        assert tool in names
        for name in (
            f"omnigent_factory__{tool}",
            f"_omnigent_factory__{tool}",
            f"mcp__omnigent___omnigent_factory__{tool}",
        ):
            decision = evaluate({"type": "tool_call", "data": {"name": name, "arguments": {}}})
            assert decision is None, name


def test_the_back_office_sends_shared_work_to_a_specialist_and_keeps_roles_for_its_own_steps() -> (
    None
):
    step = BACK_OFFICE_SECTION.split("2. Decide who does it:")[1].split("\n3. ")[0]
    specialist, role, conversion = step.split("\n   - ")[1:]
    # Code review is a specialist's: reuse one, pick it when it can't file yet, else make one.
    assert "code\n     review" in specialist or "code review" in specialist
    for tool in (AGENT_LIST_TOOL_NAME, AGENT_USE_TOOL_NAME, AGENT_CREATE_TOOL_NAME):
        assert f"`{tool}`" in specialist
    assert specialist.index(AGENT_LIST_TOOL_NAME) < specialist.index(AGENT_CREATE_TOOL_NAME)
    # A one-board step such as a weekly report stays a role; doubt favors an agent.
    assert "weekly report" in role and "identity_create" in role
    assert "When in doubt, make an agent." in role
    # A role another agent needs becomes an agent with its memory.
    assert "`from_role`" in conversion and "memory" in conversion
