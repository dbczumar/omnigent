"""A board's team of Omni Agents: recording, listing and removing members, and routing a
later ticket of a kind to the member recorded for it, through the real server app."""

import uuid
from typing import Any

import pytest

from omnigent.factory.board_team import TEAM_MAX_MEMBERS, TEAM_SETTING
from omnigent.factory.coordinator_tools import COORDINATOR_TOOLS_PARAMS
from omnigent.factory.identity_store import BACK_OFFICE_IDENTITY_UUID
from omnigent.factory.project_settings import SqlAlchemyFactorySettingsStore, factory_settings
from omnigent.factory.role_guidance import COORDINATION_SECTION
from omnigent.factory.share_provider import SqlProjectShareProvider
from omnigent.factory.ticket_store import EventActor, SqlAlchemyProjectTicketStore
from omnigent.factory.ticket_workers import TICKET_WORKER_LABEL_KEY, open_ticket_worker
from omnigent.mcp_selection import FACTORY_MCP_SERVICE
from omnigent.omni_agents.back_office import BACK_OFFICE_SECTION
from omnigent.policies.builtins.tool_allowlist import allow_only_tools
from omnigent.runner.identity import (
    ORCHESTRATION_SOURCE_HEADER,
    RUNNER_TUNNEL_TOKEN_HEADER,
    token_bound_runner_id,
)
from omnigent.server.auth import LEVEL_EDIT, LEVEL_OWNER, LEVEL_READ
from omnigent.server.session_instructions import current_session_instructions
from omnigent.stores.conversation_store import PROJECT_IDENTITY_LABEL_KEY
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.permission_store.sqlalchemy_store import SqlAlchemyPermissionStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    HEADERS,
    IDENTITY_AGENT_ID,
    _agent_in,
    client_for,  # noqa: F401
)
from tests.server.test_factory_lead_reviewer_set import _team
from tests.server.test_factory_ticket_workers import _settled
from tests.server.test_factory_tools import _as, _call
from tests.server.test_omni_agent_back_office import _activated, _as_session, _stop
from tests.server.test_project_access_provider import BOB


def _omni_agent(db_uri: str, name: str, *, owner: str = ALICE, readers: list[str] = ()) -> str:
    """An Omni Agent's board owned by *owner*, which lists *readers* as its board readers."""
    project = SqlAlchemyProjectStore(db_uri).create(
        uuid.uuid4().hex,
        name=name,
        user_id=owner,
        config={"omni_agent": {"v": 1, "instructions": f"{name} work."}},
    )
    SqlAlchemyFactorySettingsStore(db_uri).update(
        project.id,
        actor_user_id=owner,
        changes={"enabled": True, "board_readers": list(readers)},
    )
    return project.id


def _stored_team(client: Any, project: str) -> object:
    stored = client._transport.app.state.factory.project(project)
    return factory_settings(stored.config).get(TEAM_SETTING)


@pytest.mark.asyncio
async def test_the_lead_records_lists_and_removes_members(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client, project, _role, lead = await _team(client_for, db_uri)
    reviewer = _omni_agent(db_uri, "Code Reviewer", readers=[project])
    writer = _omni_agent(db_uri, "Docs Writer")

    failed, added = await _call(client, lead, "team_add", agent_id=reviewer, kind="Code-Review")
    assert not failed, added
    assert added["recorded"] is True
    assert (added["kind"], added["agent_id"], added["name"]) == (
        "code-review",
        reviewer,
        "Code Reviewer",
    )
    assert added["available"] is True and added["can_file"] is True
    failed, added = await _call(client, lead, "team_add", agent_id=writer, kind="docs")
    assert not failed, added
    # Not a board reader of the writer's yet, so the board can't file there.
    assert added["can_file"] is False

    failed, listed = await _call(client, lead, "team_list")
    assert not failed, listed
    assert [(m["kind"], m["agent_id"]) for m in listed["data"]] == [
        ("code-review", reviewer),
        ("docs", writer),
    ]

    failed, removed = await _call(client, lead, "team_remove", kind="docs")
    assert not failed and removed["removed"] is True, removed
    failed, removed = await _call(client, lead, "team_remove", kind="docs")
    assert not failed and removed["removed"] is False, removed
    failed, listed = await _call(client, lead, "team_list")
    assert [m["kind"] for m in listed["data"]] == ["code-review"]
    stored = _stored_team(client, project)
    assert isinstance(stored, list) and [entry["agent_id"] for entry in stored] == [reviewer]


@pytest.mark.asyncio
async def test_a_second_ticket_of_a_kind_goes_to_the_recorded_member(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Once a kind has a member, recording another agent for it keeps the first, and the
    Lead's lookup names it, so each ticket of that kind is filed on the same agent's board
    and placed under the Lead's ticket as a child."""
    client, project, _role, lead = await _team(client_for, db_uri)
    _as(db_uri, lead, ALICE)
    first = _omni_agent(db_uri, "Code Reviewer", readers=[project])
    other = _omni_agent(db_uri, "Another Reviewer", readers=[project])
    failed, added = await _call(client, lead, "team_add", agent_id=first, kind="code-review")
    assert not failed and added["recorded"] is True, added

    filed_on: list[str] = []
    for title in ("Review the parser change", "Review the cache change"):
        failed, again = await _call(client, lead, "team_add", agent_id=other, kind="code-review")
        assert not failed, again
        assert again["recorded"] is False and again["agent_id"] == first
        failed, member = await _call(client, lead, "team_list", kind="code-review")
        assert not failed, member
        [target] = member["data"]
        failed, own = await _call(client, lead, "ticket_create", title=title)
        assert not failed, own
        failed, filed = await _call(
            client,
            lead,
            "project_ticket_file",
            project_id=target["agent_id"],
            title=title,
            description="Please review.",
        )
        assert not failed, filed
        failed, placed = await _call(
            client,
            lead,
            "ticket_child_place",
            ticket_id=own["id"],
            child_ticket_id=filed["id"],
            child_project_id=target["agent_id"],
        )
        assert not failed, placed
        [child] = placed["children"]
        assert child["project_id"] == first and child["ticket"]["is_complete"] is False
        filed_on.append(target["agent_id"])
    assert filed_on == [first, first]


@pytest.mark.asyncio
async def test_adding_refuses_what_the_team_cant_hold(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client, project, _role, lead = await _team(client_for, db_uri)
    bobs = _omni_agent(db_uri, "Bob's Agent", owner=BOB)
    reviewer = _omni_agent(db_uri, "Code Reviewer")
    plain = SqlAlchemyProjectStore(db_uri).create(uuid.uuid4().hex, name="Plain", user_id=ALICE)
    for arguments, refusal in (
        ({"agent_id": uuid.uuid4().hex, "kind": "code-review"}, "Agent not found"),
        # Another person's agent, not shared with the board's owner.
        ({"agent_id": bobs, "kind": "code-review"}, "Agent not found"),
        # A plain project isn't an Omni Agent.
        ({"agent_id": plain.id, "kind": "code-review"}, "Agent not found"),
        ({"agent_id": project, "kind": "code-review"}, "own agent"),
        ({"agent_id": "not-an-id", "kind": "code-review"}, "Agent not found"),
        ({"agent_id": reviewer, "kind": "Code Review!"}, "short lowercase slug"),
    ):
        failed, message = await _call(client, lead, "team_add", parse_json=False, **arguments)
        assert failed and refusal in message, (arguments, message)
    assert _stored_team(client, project) is None


@pytest.mark.asyncio
async def test_the_team_routes_serve_the_project_page(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client, project, _role, _lead = await _team(client_for, db_uri)
    reviewer = _omni_agent(db_uri, "Code Reviewer", readers=[project])
    path = f"/v1/projects/{project}/team"
    added = await client.post(
        path, json={"agent_id": reviewer, "kind": "code-review"}, headers=HEADERS
    )
    assert added.status_code == 200, added.text
    assert added.json()["recorded"] is True
    listed = await client.get(path, headers=HEADERS)
    assert listed.status_code == 200, listed.text
    assert [(m["kind"], m["name"]) for m in listed.json()["data"]] == [
        ("code-review", "Code Reviewer")
    ]
    # Someone with no access to the board reads nothing.
    hidden = await client.get(path, headers={"X-Forwarded-Email": BOB})
    assert hidden.status_code == 404, hidden.text
    refused = await client.post(
        path, json={"agent_id": reviewer, "kind": "docs"}, headers={"X-Forwarded-Email": BOB}
    )
    assert refused.status_code == 404, refused.text
    removed = await client.delete(f"{path}/code-review", headers=HEADERS)
    assert removed.status_code == 200 and removed.json()["removed"] is True, removed.text
    assert (await client.get(path, headers=HEADERS)).json()["data"] == []


def test_the_leads_allowlist_admits_the_team_tools() -> None:
    evaluate = allow_only_tools(**COORDINATOR_TOOLS_PARAMS)
    for name in ("team_add", "team_list", "team_remove"):
        for served in (
            f"{FACTORY_MCP_SERVICE}__{name}",
            f"mcp__omnigent__{FACTORY_MCP_SERVICE}__{name}",
        ):
            decision = evaluate({"type": "tool_call", "data": {"name": served, "arguments": {}}})
            assert decision is None, served


def test_coordinators_are_told_to_check_the_team_first() -> None:
    for text in (COORDINATION_SECTION, BACK_OFFICE_SECTION):
        assert "omnigent_factory__team_list" in text
        assert "omnigent_factory__team_add" in text
        assert text.index("team_list") < text.index("team_add")
        assert "omnigent_factory__ticket_child_place" in text
        # One place says where the work goes, inside the existing sections.
        assert "### This board's team" not in text
    # The project's own reviews stay with its Reviewer role.
    team = COORDINATION_SECTION[COORDINATION_SECTION.index("### The team") :]
    assert "Reviewer role" in team[: team.index("### Review")]


@pytest.mark.asyncio
async def test_the_back_office_assembles_its_agents_team_and_hands_work_to_it(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """On an agent's own board, the back office records an existing specialist for a kind
    and files the task's work there as a child; the next task of that kind finds it."""
    client = client_for("factory")
    project_id, workers, _turns, stops = await _activated(client, db_uri)
    factory = client._transport.app.state.factory
    try:
        reviewer = _omni_agent(db_uri, "Code Reviewer", readers=[project_id])
        front = _agent_in(db_uri, project_id)
        failed, receipt = await _call(client, front, "omni_task_record", title="Review PR 12")
        assert not failed, receipt
        await _settled(workers)
        back_office = open_ticket_worker(
            factory, factory.project(project_id), receipt["id"], BACK_OFFICE_IDENTITY_UUID
        )
        assert back_office is not None
        text = current_session_instructions(back_office)
        assert text is not None and BACK_OFFICE_SECTION in text
        office = _as_session(db_uri, back_office.id)

        failed, member = await _call(client, office, "team_list", kind="code-review")
        assert not failed and member["data"] == [], member
        failed, added = await _call(
            client, office, "team_add", agent_id=reviewer, kind="code-review"
        )
        assert not failed and added["recorded"] is True, added
        failed, filed = await _call(
            client,
            office,
            "project_ticket_file",
            project_id=reviewer,
            title="Review PR 12",
            description="Please review.",
        )
        assert not failed, filed
        failed, placed = await _call(
            client,
            office,
            "ticket_child_place",
            ticket_id=receipt["id"],
            child_ticket_id=filed["id"],
            child_project_id=reviewer,
        )
        assert not failed, placed
        failed, family = await _call(client, office, "ticket_children", ticket_id=receipt["id"])
        assert not failed, family
        [child] = family["children"]
        assert child["project_id"] == reviewer and child["ticket"]["stage_id"]

        failed, member = await _call(client, office, "team_list", kind="code-review")
        assert not failed, member
        assert [m["agent_id"] for m in member["data"]] == [reviewer]

        # It places only what it filed for its own task, under that task.
        failed, other = await _call(client, front, "omni_task_record", title="Write notes")
        assert not failed, other
        failed, refused = await _call(
            client,
            office,
            "ticket_child_place",
            parse_json=False,
            ticket_id=other["id"],
            child_ticket_id=filed["id"],
            child_project_id=reviewer,
        )
        assert failed and "only the tickets it filed for its task" in refused, refused
        tickets = SqlAlchemyProjectTicketStore(db_uri)
        unfiled = tickets.create_ticket(
            reviewer,
            title="Someone else's",
            description="",
            actor=EventActor(user_id=ALICE),
            stage_id="todo",
        )
        failed, refused = await _call(
            client,
            office,
            "ticket_child_place",
            parse_json=False,
            ticket_id=receipt["id"],
            child_ticket_id=unfiled.id,
            child_project_id=reviewer,
        )
        assert failed and "only the tickets it filed for its task" in refused, refused

        # Another owner's agent, even one shared with this agent's owner and naming the task.
        bobs = _omni_agent(db_uri, "Bob's Reviewer", owner=BOB, readers=[project_id])
        _grant(db_uri, bobs, BOB, ALICE, LEVEL_EDIT)
        theirs = tickets.create_ticket_recording(
            bobs,
            title="Named for the task",
            description="",
            stage_id="todo",
            actor=EventActor(user_id=ALICE),
            payload={"source": {"project_id": project_id, "ticket_id": receipt["id"]}},
        )[0]
        failed, refused = await _call(
            client,
            office,
            "ticket_child_place",
            parse_json=False,
            ticket_id=receipt["id"],
            child_ticket_id=theirs.id,
            child_project_id=bobs,
        )
        assert failed and "same owner" in refused, refused

        # A back-office session that isn't the task's open worker is no back office here.
        stale = SqlAlchemyConversationStore(db_uri).create_conversation(
            title="Old back office", agent_id=IDENTITY_AGENT_ID, project_id=project_id
        )
        SqlAlchemyPermissionStore(db_uri).grant(ALICE, stale.id, LEVEL_OWNER)
        SqlAlchemyConversationStore(db_uri).set_labels(
            stale.id,
            {
                PROJECT_IDENTITY_LABEL_KEY: BACK_OFFICE_IDENTITY_UUID,
                TICKET_WORKER_LABEL_KEY: receipt["id"],
            },
        )
        failed, refused = await _call(
            client,
            _as_session(db_uri, stale.id),
            "ticket_child_place",
            parse_json=False,
            ticket_id=receipt["id"],
            child_ticket_id=filed["id"],
            child_project_id=reviewer,
        )
        assert failed and "active Lead" in refused, refused
    finally:
        await _stop(stops)


@pytest.mark.asyncio
async def test_the_team_holds_at_most_its_cap(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client, project, _role, lead = await _team(client_for, db_uri)
    settings = client._transport.app.state.factory.settings
    for number in range(TEAM_MAX_MEMBERS):
        _, recorded = settings.set_team_member(
            project, f"kind-{number}", uuid.uuid4().hex, actor_user_id=ALICE
        )
        assert recorded
    reviewer = _omni_agent(db_uri, "Code Reviewer")
    failed, message = await _call(
        client, lead, "team_add", parse_json=False, agent_id=reviewer, kind="code-review"
    )
    assert failed and f"at most {TEAM_MAX_MEMBERS} members" in message, message
    stored = _stored_team(client, project)
    assert isinstance(stored, list) and len(stored) == TEAM_MAX_MEMBERS


def _grant(db_uri: str, project_id: str, owner: str, person: str, level: int) -> None:
    project = SqlAlchemyProjectStore(db_uri).get(project_id, user_id=owner)
    assert project is not None
    SqlProjectShareProvider(db_uri).grant(project, person, level, actor=owner)


@pytest.mark.asyncio
async def test_only_managers_and_the_coordinators_edit_the_team(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Viewers and Editors are refused through the routes and the tools; from a session,
    only the Lead (or an agent's back office) edits it, never another role or a side chat."""
    client, project, _role, lead = await _team(client_for, db_uri)
    reviewer = _omni_agent(db_uri, "Code Reviewer", readers=[project])
    failed, added = await _call(client, lead, "team_add", agent_id=reviewer, kind="code-review")
    assert not failed, added
    path = f"/v1/projects/{project}/team"
    bob = {"X-Forwarded-Email": BOB}
    for level in (LEVEL_READ, LEVEL_EDIT):
        _grant(db_uri, project, ALICE, BOB, level)
        assert (await client.get(path, headers=bob)).status_code == 200
        posted = await client.post(path, json={"agent_id": reviewer, "kind": "docs"}, headers=bob)
        assert posted.status_code == 403, posted.text
        deleted = await client.delete(f"{path}/code-review", headers=bob)
        assert deleted.status_code == 403, deleted.text
        # The Lead acting for Bob's turn has only Bob's access.
        _as(db_uri, lead, BOB)
        for name, arguments in (
            ("team_add", {"agent_id": reviewer, "kind": "docs"}),
            ("team_remove", {"kind": "code-review"}),
        ):
            failed, message = await _call(client, lead, name, parse_json=False, **arguments)
            assert failed and "needs Manager access" in message, (level, name, message)
    _as(db_uri, lead, ALICE)

    # Another session on the board, and a side chat of the Lead, may read but not edit.
    conversations = SqlAlchemyConversationStore(db_uri)
    other = _agent_in(db_uri, project)
    side = conversations.create_conversation(
        title="Side chat",
        agent_id=IDENTITY_AGENT_ID,
        project_id=project,
        side_chat_parent_id=lead[ORCHESTRATION_SOURCE_HEADER],
    )
    token = f"runner-{uuid.uuid4().hex}"
    SqlAlchemyPermissionStore(db_uri).grant(ALICE, side.id, LEVEL_OWNER)
    conversations.set_runner_id(side.id, token_bound_runner_id(token))
    side_chat = {**lead, ORCHESTRATION_SOURCE_HEADER: side.id, RUNNER_TUNNEL_TOKEN_HEADER: token}
    for session, refusal in (
        (other, "project's Lead or its back office"),
        (side_chat, "a side chat of it can read and comment"),
    ):
        failed, listed = await _call(client, session, "team_list")
        assert not failed and [m["kind"] for m in listed["data"]] == ["code-review"], listed
        failed, message = await _call(
            client, session, "team_remove", parse_json=False, kind="code-review"
        )
        assert failed and refusal in message, message
    assert [entry["kind"] for entry in _stored_team(client, project)] == ["code-review"]


@pytest.mark.asyncio
async def test_a_viewer_who_cant_see_a_member_sees_only_its_kind(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client, project, _role, lead = await _team(client_for, db_uri)
    reviewer = _omni_agent(db_uri, "Code Reviewer", readers=[project])
    failed, added = await _call(client, lead, "team_add", agent_id=reviewer, kind="code-review")
    assert not failed, added
    _grant(db_uri, project, ALICE, BOB, LEVEL_READ)
    listed = await client.get(f"/v1/projects/{project}/team", headers={"X-Forwarded-Email": BOB})
    assert listed.status_code == 200, listed.text
    [member] = listed.json()["data"]
    assert member["kind"] == "code-review"
    assert (member["agent_id"], member["name"], member["description"]) == (None, None, None)
