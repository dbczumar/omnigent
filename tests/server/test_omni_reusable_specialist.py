"""Work any agent might ask for goes to one reusable specialist agent, not a role per board.

Through the real server app: an agent's back office lists the owner's agents with whether
its board may file on each, reuses a fitting one (picking it first when it can't file there
yet) or makes one, and files the work on it. A role becomes an agent with its instructions
and memory. Every one of these tools is on the Factory MCP service, which the coordinator's
allowlist admits.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from omnigent.errors import OmnigentError
from omnigent.factory.access import FactoryCaller
from omnigent.factory.beta.memory import MemorySource, ProjectMemory, working_state_path
from omnigent.factory.coordinator_tools import COORDINATOR_TOOLS_PARAMS
from omnigent.factory.identity_store import (
    BACK_OFFICE_IDENTITY_UUID,
    LEAD_IDENTITY_ID,
    LEAD_IDENTITY_UUID,
    SqlAlchemyProjectIdentityStore,
)
from omnigent.factory.project_settings import factory_settings
from omnigent.factory.share_provider import SqlProjectShareProvider
from omnigent.factory.ticket_store import SqlAlchemyProjectTicketStore
from omnigent.factory.ticket_workers import open_ticket_worker
from omnigent.omni_agents.back_office import BACK_OFFICE_SECTION
from omnigent.omni_agents.guidance import (
    AGENT_CREATE_TOOL_NAME,
    AGENT_LIST_TOOL_NAME,
    AGENT_USE_TOOL_NAME,
)
from omnigent.omni_agents.tools import (
    USE_NEEDS_LEAD_OR_BACK_OFFICE,
    AgentUse,
    OmniTaskTools,
    specialty_kind,
)
from omnigent.policies.builtins.tool_allowlist import allow_only_tools
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from omnigent.server.auth import LEVEL_EDIT, LEVEL_MANAGE
from omnigent.stores.conversation_store import PROJECT_IDENTITY_LABEL_KEY
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.memory_store import ACTOR_TYPE_USER, MemoryActor, create_memory_store
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    _agent_in,
    client_for,  # noqa: F401
)
from tests.server.test_factory_ticket_workers import _settled
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_back_office import (
    PROJECT_AGENT_ID,
    _activated,
    _as_session,
    _stop,
)
from tests.server.test_omni_agent_create import BOB, _plain_board
from tests.server.test_omni_agent_scope import _session

pytestmark = pytest.mark.asyncio

REVIEWER = "Omnigent code reviewer"


def _role_session(db_uri: str, project_id: str, identity_id: str) -> dict[str, str]:
    """Headers of *identity_id*'s live session on *project_id*, working no task."""
    conversations = SqlAlchemyConversationStore(db_uri)
    session = _agent_in(db_uri, project_id)
    session_id = session[ORCHESTRATION_SOURCE_HEADER]
    conversations.set_labels(session_id, {PROJECT_IDENTITY_LABEL_KEY: identity_id})
    assert SqlAlchemyProjectIdentityStore(db_uri).set_active_session(
        project_id, identity_id, session_id
    )
    return session


def _back_office(db_uri: str, project_id: str) -> dict[str, str]:
    """Headers of a back-office session on *project_id*, working no task."""
    return _role_session(db_uri, project_id, BACK_OFFICE_IDENTITY_UUID)


async def _office_on_task(
    client: Any, db_uri: str, workers: Any, agent_id: str, title: str
) -> tuple[dict[str, str], dict[str, Any]]:
    """The back-office worker the server starts on a task *agent_id*'s chat records."""
    factory = client._transport.app.state.factory
    # A workspace on this server, as Omni has, so the agent's roles' sessions can start.
    projects = SqlAlchemyProjectStore(db_uri)
    project = projects.get(agent_id, user_id=ALICE)
    assert project is not None
    config = {"agent_id": PROJECT_AGENT_ID, "workspace": f"/work/{agent_id}"}
    projects.update(agent_id, user_id=ALICE, config={**project.config, **config})
    failed, task = await _call(
        client, _agent_in(db_uri, agent_id), "omni_task_record", title=title
    )
    assert not failed, task
    await _settled(workers)
    worker = open_ticket_worker(
        factory, factory.project(agent_id), task["id"], BACK_OFFICE_IDENTITY_UUID
    )
    assert worker is not None
    return _as_session(db_uri, worker.id), task


def _grant(db_uri: str, agent_id: str, who: str, level: int) -> None:
    project = SqlAlchemyProjectStore(db_uri).get(agent_id, user_id=ALICE)
    assert project is not None
    SqlProjectShareProvider(db_uri).grant(project, who, level, actor=ALICE)


def _let_file(client: Any, target_id: str, owner: str, *readers: str) -> None:
    """Let *readers* file on *target_id*, as its owner's settings do."""
    factory = client._transport.app.state.factory
    factory.settings.update(
        target_id, actor_user_id=owner, changes={"board_readers": list(readers)}
    )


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
    omni_id, workers, _turns, stops = await _activated(client, db_uri)
    try:
        front = _agent_in(db_uri, omni_id)
        made = {}
        for name in (REVIEWER, "Docs"):
            failed, made[name] = await _call(client, front, AGENT_CREATE_TOOL_NAME, name=name)
            assert not failed, made[name]
        reviewer_id, docs_id = made[REVIEWER]["id"], made["Docs"]["id"]
        assert made[REVIEWER]["kind"] == specialty_kind(REVIEWER) == "omnigent-code-reviewer"

        # Docs' back office finds the reviewer Omni made, which it can't file on yet.
        office, _task = await _office_on_task(client, db_uri, workers, docs_id, "Review docs")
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


async def test_picking_a_specialist_needs_its_lead_or_back_office_on_a_task(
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
        reviewer_id = made[REVIEWER]["id"]
        plain = _plain_board(db_uri)
        failed, refused = await _call(
            client, _session(db_uri, plain, ALICE), AGENT_USE_TOOL_NAME, agent_id=reviewer_id
        )
        assert failed and "only works in an Omni Agent" in refused
        failed, refused = await _call(
            client, _back_office(db_uri, omni_id), AGENT_USE_TOOL_NAME, agent_id="x" * 65
        )
        assert failed and "Invalid arguments" in refused

        # Another role, a person's chat, and a back office working no task can't pick.
        other = _agent_in(db_uri, made["Docs"]["id"])
        SqlAlchemyConversationStore(db_uri).set_labels(
            other[ORCHESTRATION_SOURCE_HEADER], {PROJECT_IDENTITY_LABEL_KEY: "e" * 32}
        )
        for headers in (
            other,
            _agent_in(db_uri, made["Docs"]["id"]),
            _back_office(db_uri, made["Docs"]["id"]),
        ):
            failed, refused = await _call(
                client, headers, AGENT_USE_TOOL_NAME, agent_id=reviewer_id
            )
            assert failed and refused == USE_NEEDS_LEAD_OR_BACK_OFFICE
        assert _readers(db_uri, reviewer_id) == [omni_id]
        # Its live Lead can.
        lead = _role_session(db_uri, made["Docs"]["id"], LEAD_IDENTITY_UUID)
        failed, picked = await _call(client, lead, AGENT_USE_TOOL_NAME, agent_id=reviewer_id)
        assert not failed, picked
        assert _readers(db_uri, reviewer_id) == [omni_id, made["Docs"]["id"]]
    finally:
        await _stop(stops)


async def test_picking_a_specialist_checks_the_turns_person_manages_it(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    omni_id, _workers, _turns, stops = await _activated(client, db_uri)
    factory = client._transport.app.state.factory
    try:
        front = _agent_in(db_uri, omni_id)
        made = {}
        for name in (REVIEWER, "Docs"):
            failed, made[name] = await _call(client, front, AGENT_CREATE_TOOL_NAME, name=name)
            assert not failed, made[name]
        reviewer_id, docs = made[REVIEWER]["id"], factory.project(made["Docs"]["id"])
        tools = OmniTaskTools(factory)
        spec = AgentUse(agent_id=reviewer_id)
        _grant(db_uri, docs.id, BOB, LEVEL_MANAGE)

        # No person behind the turn, or a Manager here who doesn't manage the reviewer.
        for person in (None, BOB):
            caller = FactoryCaller(user_id=person, project=docs, level=LEVEL_MANAGE)
            with pytest.raises(OmnigentError, match="needs Manager access"):
                tools._use_blocking(caller, spec)
        _grant(db_uri, reviewer_id, BOB, LEVEL_EDIT)
        with pytest.raises(OmnigentError, match="needs Manager access"):
            tools._use_blocking(FactoryCaller(user_id=BOB, project=docs, level=LEVEL_MANAGE), spec)
        assert _readers(db_uri, reviewer_id) == [omni_id]

        _grant(db_uri, reviewer_id, BOB, LEVEL_MANAGE)
        picked = tools._use_blocking(
            FactoryCaller(user_id=BOB, project=docs, level=LEVEL_MANAGE), spec
        )
        assert picked["id"] == reviewer_id
        assert _readers(db_uri, reviewer_id) == [omni_id, docs.id]
    finally:
        await _stop(stops)


async def test_a_role_session_lists_only_agents_its_person_holds(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    omni_id, _workers, _turns, stops = await _activated(client, db_uri)
    factory = client._transport.app.state.factory
    try:
        front = _agent_in(db_uri, omni_id)
        made = {}
        for name in (REVIEWER, "Alice's private notes"):
            failed, made[name] = await _call(client, front, AGENT_CREATE_TOOL_NAME, name=name)
            assert not failed, made[name]
        office = _back_office(db_uri, omni_id)
        rows = await _listed(client, office)
        assert set(rows) >= {REVIEWER, "Alice's private notes"}
        # Rows say what the agent takes on and whether to file, not who owns or manages it.
        assert not {"owner", "managers"} & set(rows[REVIEWER])

        # A turn for Bob, an Editor here, sees only the agents Bob holds at Editor or above.
        _grant(db_uri, omni_id, BOB, LEVEL_EDIT)
        _grant(db_uri, made[REVIEWER]["id"], BOB, LEVEL_EDIT)
        caller = FactoryCaller(user_id=BOB, project=factory.project(omni_id), level=LEVEL_EDIT)
        tools = OmniTaskTools(factory)
        listed = tools._team_listing(caller, None, None)["data"]
        assert [row["name"] for row in listed] == [REVIEWER]
        # Naming a hidden agent finds nothing, and the error names no agent.
        with pytest.raises(OmnigentError) as missing:
            tools._team_listing(caller, None, "Alice's private notes")
        assert REVIEWER not in missing.value.message
        failed, refused = await _call(client, office, AGENT_LIST_TOOL_NAME, name="Nobody")
        assert failed and REVIEWER not in refused and "private notes" not in refused
    finally:
        await _stop(stops)


async def test_a_role_becomes_an_agent_with_its_instructions_and_memory(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    omni_id, _workers, _turns, stops = await _activated(client, db_uri)
    factory = client._transport.app.state.factory
    personal = create_memory_store("sqlalchemy", db_uri, None)
    factory.personal_memory = lambda person: personal
    try:
        office = _back_office(db_uri, omni_id)
        instructions = "Review each change for bugs and missing tests."
        failed, role = await _call(
            client, office, "identity_create", name="Reviewer", instructions=instructions
        )
        assert not failed, role
        memory = ProjectMemory(factory.beta, omni_id)
        notes = f"/identities/{role['id']}"
        memory.write(
            f"{notes}/gotchas/flaky-tests",
            "The sharing tests are flaky under load; rerun once.",
            MemorySource(kind="ci_run", ref="run 7").model_dump(),
        )
        memory.write(f"{notes}/gotchas/uncited", "Ask before reviewing generated files.")
        memory.write(
            f"{notes}/gotchas/from-a-task",
            "The requester wants terse reviews.",
            MemorySource(kind="ticket", ref="7").model_dump(),
        )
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
        assert made["from_role"] == {
            "id": role["id"],
            "name": "Reviewer",
            "memory_shared": 1,
            "memory_kept_personal": 2,
        }
        project = SqlAlchemyProjectStore(db_uri).get(made["id"], user_id=ALICE)
        assert project is not None
        assert factory_settings(project.config).get("mandate") == instructions

        # A cited entry is shared, from the person who converted it, so they may delete it.
        copied = ProjectMemory(factory.beta, made["id"])
        entry = copied.read("/project/gotchas/flaky-tests")
        assert entry is not None and "rerun once" in entry["text"]
        assert {k: entry["source"][k] for k in ("kind", "ref", "by", "from")} == {
            "kind": "ci_run",
            "ref": "run 7",
            "by": "Reviewer",
            "from": ALICE,
        }
        # Uncited or task-sourced entries go only to that person's own memory.
        for rest, text in (("uncited", "generated files"), ("from-a-task", "terse")):
            assert copied.read(f"/project/gotchas/{rest}") is None
            mine = personal.get(
                MemoryActor(ACTOR_TYPE_USER, ALICE), f"/agents/{made['id']}/gotchas/{rest}"
            )
            assert mine is not None and text in mine.content
        # Its checkpoints stay.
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
        tickets = SqlAlchemyProjectTicketStore(db_uri)
        ticket = tickets.get_ticket(made["id"], filed["id"])
        assert ticket is not None and ticket.title == "Review the fix"
        # Both boards name the hand-off: the request its source task and agent, the task
        # the agent and ticket its work went to.
        assert f"Request from project {omni_id}, task {task['id']}" in ticket.description
        created = tickets.list_events(made["id"], filed["id"]).items[0]
        assert created.payload["source"]["ticket_id"] == task["id"]
        assert created.payload["source"]["agent_name"] == factory.project(omni_id).name
        lines = [
            {k: v for k, v in event.payload.items() if k != "ticket_owner_id"}
            for event in tickets.list_events(omni_id, task["id"]).items
            if event.kind == "comment" and event.payload.get("filed")
        ]
        assert lines == [
            {
                "text": f"Filed on agent {REVIEWER} as ticket {filed['id']}.",
                "audience": "human",
                "system_actor": "back-office",
                "filed": {"project_id": made["id"], "ticket_id": filed["id"]},
            }
        ]

        # It may place what it filed under its own task, and nothing under another ticket.
        failed, other = await _call(client, office, "ticket_create", title="Another step")
        assert not failed, other
        failed, refused = await _call(
            client,
            office,
            "ticket_child_place",
            ticket_id=other["id"],
            child_ticket_id=filed["id"],
            child_project_id=made["id"],
        )
        assert failed and "only the tickets it filed for its task" in refused, refused
        failed, placed = await _call(
            client,
            office,
            "ticket_child_place",
            ticket_id=task["id"],
            child_ticket_id=filed["id"],
            child_project_id=made["id"],
        )
        assert not failed, placed
        assert any(link["ticket_id"] == filed["id"] for link in placed["children"]), placed

        # Only on another agent of the same owner: not another user's agent, even one
        # shared with the owner that lets this board file, nor a board that isn't an agent.
        bobs = SqlAlchemyProjectStore(db_uri).create(
            uuid.uuid4().hex,
            name="Bob's reviewer",
            user_id=BOB,
            config={"omni_agent": {"v": 1, "instructions": ""}},
        )
        factory.settings.update(bobs.id, actor_user_id=BOB, changes={"enabled": True})
        SqlProjectShareProvider(db_uri).grant(bobs, ALICE, LEVEL_EDIT, actor=BOB)
        _let_file(client, bobs.id, BOB, omni_id)
        plain = _plain_board(db_uri)
        _let_file(client, plain, ALICE, omni_id)
        for target in (bobs.id, plain):
            failed, refused = await _call(
                client, office, "project_ticket_file", project_id=target, title="Elsewhere"
            )
            assert failed and "same owner" in refused, refused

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
