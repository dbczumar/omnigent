"""Each person's chat with an Omni Agent reads only that person's tasks.

Runs through the real server app: the Factory MCP gateway a native harness reaches
over its tool bridge, and the session events route a peer message goes through. Two
people share one agent: Alice owns it and Bob is an Editor.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from omnigent.factory.share_provider import SqlProjectShareProvider
from omnigent.factory.ticket_store import SqlAlchemyProjectTicketStore
from omnigent.omni_agents.scope import (
    NOT_YOUR_THREAD,
    OUT_OF_SCOPE,
    SUMMARY_REFUSED,
    WORKER_NOT_REQUESTER,
)
from omnigent.runner.identity import (
    ORCHESTRATION_SOURCE_HEADER,
    RUNNER_TUNNEL_TOKEN_HEADER,
    token_bound_runner_id,
)
from omnigent.server.auth import LEVEL_EDIT, LEVEL_OWNER
from omnigent.stores.conversation_store import PROJECT_IDENTITY_LABEL_KEY
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.permission_store.sqlalchemy_store import SqlAlchemyPermissionStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    HEADERS,
    IDENTITY_AGENT_ID,
    client_for,  # noqa: F401
)
from tests.server.routes.test_factory_routes import BOB
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_sessions import _agent_project, _register

pytestmark = pytest.mark.asyncio


def _session(
    db_uri: str,
    project_id: str,
    owner: str,
    *,
    parent: str | None = None,
    role: bool = False,
) -> dict[str, str]:
    """Headers of a verified request from *owner*'s session on *project_id*.

    *parent* makes it a helper of that session; *role* makes it a Factory role session.
    """
    conversations = SqlAlchemyConversationStore(db_uri)
    session = conversations.create_conversation(
        title=f"{owner}'s session",
        agent_id=IDENTITY_AGENT_ID,
        project_id=project_id,
        parent_conversation_id=parent,
    )
    permissions = SqlAlchemyPermissionStore(db_uri)
    permissions.ensure_user(owner)
    permissions.grant(owner, session.id, LEVEL_OWNER)
    if role:
        conversations.set_labels(session.id, {PROJECT_IDENTITY_LABEL_KEY: uuid.uuid4().hex})
    token = f"runner-{uuid.uuid4().hex}"
    conversations.set_runner_id(session.id, token_bound_runner_id(token))
    return {
        "X-Forwarded-Email": owner,
        ORCHESTRATION_SOURCE_HEADER: session.id,
        RUNNER_TUNNEL_TOKEN_HEADER: token,
    }


def _share(db_uri: str, who: str, session: dict[str, str]) -> None:
    """Give *who* edit access to *session*, so only the scope rule can refuse a message."""
    SqlAlchemyPermissionStore(db_uri).grant(who, session[ORCHESTRATION_SOURCE_HEADER], LEVEL_EDIT)


async def _shared_agent(client: Any, db_uri: str) -> str:
    project_id = _agent_project(db_uri)
    activated = await client.post(f"/v1/omni-agents/{project_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    project = SqlAlchemyProjectStore(db_uri).get(project_id, user_id=ALICE)
    assert project is not None
    SqlProjectShareProvider(db_uri).grant(project, BOB, LEVEL_EDIT, actor=ALICE)
    return project_id


async def _task(client: Any, thread: dict[str, str], title: str) -> str:
    failed, receipt = await _call(client, thread, "omni_task_record", title=title)
    assert not failed, receipt
    return str(receipt["id"])


async def _ids(client: Any, thread: dict[str, str], tool: str, **arguments: Any) -> set[str]:
    failed, page = await _call(client, thread, tool, **arguments)
    assert not failed, page
    return {item["id"] for item in page["data"]}


async def test_a_persons_chat_reads_only_their_tasks_and_milestones(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        project_id = await _shared_agent(client, db_uri)
        alice = _session(db_uri, project_id, ALICE)
        bob = _session(db_uri, project_id, BOB)

        alice_task = await _task(client, alice, "Release notes for the spring launch")
        bob_task = await _task(client, bob, "Release checklist for the beta")
        # A milestone of Alice's task, and one of Bob's.
        failed, milestone = await _call(
            client, alice, "ticket_create", title="Draft merged", related_ids=[alice_task]
        )
        assert not failed, milestone
        failed, bob_milestone = await _call(
            client, bob, "ticket_create", title="Checklist reviewed", related_ids=[bob_task]
        )
        assert not failed, bob_milestone
        tickets = SqlAlchemyProjectTicketStore(db_uri)
        stored = tickets.get_ticket(project_id, alice_task)
        assert stored is not None and stored.requested_by == ALICE

        # Bob's chat can't get, read events for, or reach Alice's task or its milestone.
        for tool, arguments in [
            ("ticket_get", {"ticket_id": alice_task}),
            ("ticket_get", {"ticket_id": milestone["id"]}),
            ("ticket_events", {"ticket_id": alice_task}),
            ("ticket_sessions", {"ticket_id": alice_task}),
            ("ticket_related", {"ticket_id": alice_task}),
            ("ticket_comment", {"ticket_id": alice_task, "text": "Status?"}),
            ("ticket_link_session", {"ticket_id": alice_task}),
            ("ticket_create", {"title": "Peek", "related_ids": [alice_task]}),
            ("ticket_create", {"title": "Peek", "source_ticket_id": alice_task}),
        ]:
            failed, text = await _call(client, bob, tool, parse_json=False, **arguments)
            assert failed and text == OUT_OF_SCOPE, (tool, text)

        # Listing and searching show Bob only his own work.
        assert await _ids(client, bob, "ticket_list") == {bob_task, bob_milestone["id"]}
        assert await _ids(client, bob, "ticket_search", query="release") == {bob_task}
        failed, text = await _call(client, bob, "ticket_summary", parse_json=False)
        assert failed and text == SUMMARY_REFUSED
        failed, text = await _call(client, bob, "artifact_list", parse_json=False)
        assert failed and "ticket_id" in text

        # A helper Bob's chat starts is scoped to Bob too.
        helper = _session(db_uri, project_id, BOB, parent=bob[ORCHESTRATION_SOURCE_HEADER])
        failed, text = await _call(
            client, helper, "ticket_get", parse_json=False, ticket_id=alice_task
        )
        assert failed and text == OUT_OF_SCOPE

        # Alice's chat reads her task and its milestone, and not Bob's.
        failed, got = await _call(client, alice, "ticket_get", ticket_id=milestone["id"])
        assert not failed and got["title"] == "Draft merged"
        assert await _ids(client, alice, "ticket_list") == {alice_task, milestone["id"]}
        # Relations are stored on the milestone, pointing at its task.
        assert await _ids(client, alice, "ticket_related", ticket_id=milestone["id"]) == {
            alice_task
        }
        failed, text = await _call(
            client, alice, "ticket_get", parse_json=False, ticket_id=bob_task
        )
        assert failed and text == OUT_OF_SCOPE

        # The agent's team isn't scoped: a role session reads every ticket.
        worker = _session(db_uri, project_id, ALICE, role=True)
        failed, page = await _call(client, worker, "ticket_list")
        assert not failed, page
        assert {item["id"] for item in page["data"]} >= {alice_task, bob_task}
    finally:
        for stop in unregister:
            stop()


async def _message(client: Any, source: dict[str, str], target: dict[str, str]) -> Any:
    return await client.post(
        f"/v1/sessions/{target[ORCHESTRATION_SOURCE_HEADER]}/events",
        headers=source,
        json={"type": "session_message", "data": {"message": "Any news?"}},
    )


def _authorized(response: Any) -> bool:
    # Tests bind no runner, so an authorized message stops at delivery (503), not 403.
    return response.status_code != 403


def _refused_with(response: Any, text: str) -> bool:
    return response.status_code == 403 and text in response.text


async def test_threads_are_messaged_only_by_their_person_and_their_workers(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        project_id = await _shared_agent(client, db_uri)
        alice = _session(db_uri, project_id, ALICE)
        bob = _session(db_uri, project_id, BOB)
        bob_other = _session(db_uri, project_id, BOB)
        alice_task = await _task(client, alice, "Renew the staging certificate")

        # Even with access to Alice's thread, Bob's chat can't message it.
        _share(db_uri, BOB, alice)
        assert _refused_with(await _message(client, bob, alice), NOT_YOUR_THREAD)
        assert _authorized(await _message(client, bob, bob_other))

        # A worker on Alice's task reports to Alice's thread, never to Bob's.
        worker = _session(db_uri, project_id, ALICE, role=True)
        SqlAlchemyProjectTicketStore(db_uri).link_session(
            project_id, alice_task, worker[ORCHESTRATION_SOURCE_HEADER]
        )
        _share(db_uri, ALICE, bob)
        assert _refused_with(await _message(client, worker, bob), WORKER_NOT_REQUESTER)
        assert _authorized(await _message(client, worker, alice))
        # A worker linked to no one's task reaches no person's thread.
        idle = _session(db_uri, project_id, ALICE, role=True)
        assert _refused_with(await _message(client, idle, alice), WORKER_NOT_REQUESTER)
        # Messaging the team itself is unaffected.
        _share(db_uri, BOB, worker)
        assert _authorized(await _message(client, bob, worker))
    finally:
        for stop in unregister:
            stop()
