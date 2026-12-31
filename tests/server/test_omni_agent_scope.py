"""Each person's chat with an Omni Agent reads only that person's tasks.

Runs through the real server app: the Factory MCP gateway a native harness reaches
over its tool bridge, and the session events route a peer message goes through. Two
people share one agent: Alice owns it and Bob is an Editor.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from omnigent.factory.runtime import FactoryRuntime
from omnigent.factory.share_provider import SqlProjectShareProvider
from omnigent.factory.ticket_store import EventActor, SqlAlchemyProjectTicketStore
from omnigent.omni_agents.notice import (
    TASK_VISIBILITY_NOTICE_EVENT_TYPE,
    TASK_VISIBILITY_NOTICE_TEXT,
    task_visibility_notice_text,
)
from omnigent.omni_agents.scope import (
    LINK_OTHER_SESSION,
    OUT_OF_SCOPE,
    OUT_OF_SCOPE_FILE,
    SUMMARY_REFUSED,
    UNRELATED_CREATE,
    WORKER_NOT_REQUESTER,
)
from omnigent.runner.identity import (
    ORCHESTRATION_SOURCE_HEADER,
    RUNNER_TUNNEL_TOKEN_HEADER,
    token_bound_runner_id,
)
from omnigent.server.auth import LEVEL_EDIT, LEVEL_MANAGE, LEVEL_OWNER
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


def _make_manager(db_uri: str, who: str, project_id: str) -> None:
    """Make *who* a Manager of Alice's agent: an Editor reaches only their own threads."""
    project = SqlAlchemyProjectStore(db_uri).get(project_id, user_id=ALICE)
    assert project is not None
    SqlProjectShareProvider(db_uri).grant(project, who, LEVEL_MANAGE, actor=ALICE)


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


async def test_a_persons_chat_reads_only_their_tasks_and_sub_tasks(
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
        # A sub-task of Alice's task, and one of Bob's.
        failed, sub_task = await _call(
            client, alice, "ticket_create", title="Draft merged", related_ids=[alice_task]
        )
        assert not failed, sub_task
        failed, bob_sub_task = await _call(
            client, bob, "ticket_create", title="Checklist reviewed", related_ids=[bob_task]
        )
        assert not failed, bob_sub_task
        tickets = SqlAlchemyProjectTicketStore(db_uri)
        stored = tickets.get_ticket(project_id, alice_task)
        assert stored is not None and stored.requested_by == ALICE

        # Bob's chat can't get, read events for, or reach Alice's task or its sub-task.
        for tool, arguments in [
            ("ticket_get", {"ticket_id": alice_task}),
            ("ticket_get", {"ticket_id": sub_task["id"]}),
            ("ticket_events", {"ticket_id": alice_task}),
            ("ticket_sessions", {"ticket_id": alice_task}),
            ("ticket_related", {"ticket_id": alice_task}),
            ("ticket_comment", {"ticket_id": alice_task, "text": "Status?"}),
            ("ticket_link_session", {"ticket_id": alice_task}),
            ("ticket_create", {"title": "Peek", "related_ids": [alice_task]}),
            ("ticket_create", {"title": "Peek", "source_ticket_id": alice_task}),
            (
                "ticket_create",
                {"title": "Peek", "related_ids": [bob_task], "parent_ticket_id": alice_task},
            ),
        ]:
            failed, text = await _call(client, bob, tool, parse_json=False, **arguments)
            assert failed and text == OUT_OF_SCOPE, (tool, text)

        # Listing and searching show Bob only his own work.
        assert await _ids(client, bob, "ticket_list") == {bob_task, bob_sub_task["id"]}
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

        # Alice's chat reads her task and its sub-task, and not Bob's.
        failed, got = await _call(client, alice, "ticket_get", ticket_id=sub_task["id"])
        assert not failed and got["title"] == "Draft merged"
        assert await _ids(client, alice, "ticket_list") == {alice_task, sub_task["id"]}
        # Relations are stored on the sub-task, pointing at its task.
        assert await _ids(client, alice, "ticket_related", ticket_id=sub_task["id"]) == {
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

        # A ticket related only from a task's side is in no one's scope, even the chat
        # of the worker's owner: its requester is the session owner, not the person.
        failed, loose = await _call(client, worker, "ticket_create", title="Badge vendor")
        assert not failed, loose
        failed, _ = await _call(
            client, worker, "ticket_update", ticket_id=bob_task, related_ids=[loose["id"]]
        )
        assert not failed
        for thread in (alice, bob):
            failed, text = await _call(
                client, thread, "ticket_get", parse_json=False, ticket_id=loose["id"]
            )
            assert failed and text == OUT_OF_SCOPE
        assert loose["id"] not in await _ids(client, alice, "ticket_list")
        # So a person's chat files new work as a task, or relates it to one.
        failed, text = await _call(client, bob, "ticket_create", parse_json=False, title="Loose")
        assert failed and text == UNRELATED_CREATE

        # Files follow their ticket; a file on no ticket belongs to the chat that saved it.
        failed, report = await _call(
            client, worker, "artifact_save", filename="r.md", content="x", ticket_id=alice_task
        )
        assert not failed, report
        for tool, arguments in [
            ("file_view", {"file_id": report["id"]}),
            ("artifact_save", {"filename": "r.md", "content": "y", "replace_id": report["id"]}),
        ]:
            failed, text = await _call(client, bob, tool, parse_json=False, **arguments)
            assert failed and text == OUT_OF_SCOPE_FILE, (tool, text)
        failed, notes = await _call(client, bob, "artifact_save", filename="n.md", content="z")
        assert not failed, notes
        failed, _ = await _call(client, bob, "file_view", parse_json=False, file_id=notes["id"])
        assert not failed
        failed, text = await _call(
            client, alice, "file_view", parse_json=False, file_id=notes["id"]
        )
        assert failed and text == OUT_OF_SCOPE_FILE

        # A chat can't link the agent's team, or anyone else's session, to its tickets.
        for other in (worker, alice):
            failed, text = await _call(
                client,
                bob,
                "ticket_link_session",
                parse_json=False,
                ticket_id=bob_task,
                session_id=other[ORCHESTRATION_SOURCE_HEADER],
            )
            assert failed and text == LINK_OTHER_SESSION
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
    # Tests bind no runner, so an authorized message gets as far as delivery and stops there.
    return response.status_code == 503 and "runner_unavailable" in response.text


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

        # Bob can't reach Alice's thread, as an Editor or as a Manager.
        _share(db_uri, BOB, alice)
        assert (await _message(client, bob, alice)).status_code == 404
        _make_manager(db_uri, BOB, project_id)
        assert (await _message(client, bob, alice)).status_code == 404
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


async def test_linked_tickets_page_in_id_order_and_read_in_bulk(db_uri: str) -> None:
    project_id = _agent_project(db_uri)
    tickets = SqlAlchemyProjectTicketStore(db_uri)
    session = _session(db_uri, project_id, ALICE, role=True)[ORCHESTRATION_SOURCE_HEADER]
    created = [
        tickets.create_ticket(
            project_id, title=f"T{n}", description="", stage_id="open", actor=EventActor()
        ).id
        for n in range(3)
    ]
    for ticket_id in created:
        tickets.link_session(project_id, ticket_id, session)

    pages: list[str] = []
    after: str | None = None
    while page := tickets.tickets_linked_to_sessions(project_id, [session], after=after, limit=2):
        pages.extend(page)
        after = page[-1]
    assert pages == sorted(created)
    found = tickets.get_tickets(project_id, [*created, uuid.uuid4().hex])
    assert sorted(found) == sorted(created)


def _notices(db_uri: str, thread: dict[str, str]) -> list[Any]:
    items = SqlAlchemyConversationStore(db_uri).list_items(
        thread[ORCHESTRATION_SOURCE_HEADER], type="resource_event"
    )
    return [
        item
        for item in items.data
        if getattr(item.data, "event_type", None) == TASK_VISIBILITY_NOTICE_EVENT_TYPE
    ]


async def test_a_persons_first_task_names_who_else_manages_the_agent(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        project_id = await _shared_agent(client, db_uri)
        alice = _session(db_uri, project_id, ALICE)
        bob = _session(db_uri, project_id, BOB)

        # Alice owns the agent and nobody else manages it, so her task is hers alone.
        failed, first = await _call(client, alice, "omni_task_record", title="Book the venue")
        assert not failed and "notice" not in first
        assert _notices(db_uri, alice) == []

        # Bob, an Editor, is told that Alice, the agent's owner, sees his tasks.
        failed, bobs = await _call(client, bob, "omni_task_record", title="Print badges")
        assert not failed and bobs["notice"] == task_visibility_notice_text([ALICE])
        [notice] = _notices(db_uri, bob)
        assert notice.data.resource == {"text": task_visibility_notice_text([ALICE])}
        assert notice.data.resource_id == bobs["id"]

        # Once Bob manages it too, Alice's next task names him, once.
        _make_manager(db_uri, BOB, project_id)
        failed, named = await _call(client, alice, "omni_task_record", title="Order lunch")
        assert not failed and named["notice"] == task_visibility_notice_text([BOB])
        helper = _session(db_uri, project_id, ALICE, parent=alice[ORCHESTRATION_SOURCE_HEADER])
        for thread in (alice, helper, bob):
            failed, later = await _call(client, thread, "omni_task_record", title="Print menus")
            assert not failed and "notice" not in later
        assert len(_notices(db_uri, alice)) == 1
        assert len(_notices(db_uri, bob)) == 1
        assert _notices(db_uri, helper) == []

        # The agent's team doesn't talk to people, so it gets no notice.
        worker = _session(db_uri, project_id, ALICE, role=True)
        failed, filed = await _call(client, worker, "omni_task_record", title="Follow up")
        assert not failed and "notice" not in filed
        assert _notices(db_uri, worker) == []
    finally:
        for stop in unregister:
            stop()


async def test_omni_private_to_its_person_gives_no_notice(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        project_id = _agent_project(db_uri)
        activated = await client.post(f"/v1/omni-agents/{project_id}/activate", headers=HEADERS)
        assert activated.status_code == 200, activated.text
        alice = _session(db_uri, project_id, ALICE)
        for title in ("Book the venue", "Order lunch"):
            failed, receipt = await _call(client, alice, "omni_task_record", title=title)
            assert not failed and "notice" not in receipt
        assert _notices(db_uri, alice) == []
    finally:
        for stop in unregister:
            stop()


async def test_unreadable_managers_give_the_unnamed_notice_and_the_task_still_records(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        project_id = await _shared_agent(client, db_uri)
        bob = _session(db_uri, project_id, BOB)

        # A share store outage is hard to cause on demand, so fail only the grants read.
        def unreadable(*_args: Any, **_kwargs: Any) -> Any:
            raise RuntimeError("share store down")

        monkeypatch.setattr(FactoryRuntime, "project_grants", unreadable)
        failed, receipt = await _call(client, bob, "omni_task_record", title="Print badges")
        assert not failed and receipt["notice"] == TASK_VISIBILITY_NOTICE_TEXT
        assert len(_notices(db_uri, bob)) == 1
    finally:
        for stop in unregister:
            stop()


async def test_the_notice_names_up_to_three_people_and_counts_the_rest() -> None:
    def names(text: str) -> str:
        return text.split(" but ", 1)[1].split(", who ", 1)[0]

    assert names(task_visibility_notice_text(["ann.lee@example.com"])) == "Ann Lee"
    assert "who manages this agent" in task_visibility_notice_text(["ann.lee@example.com"])
    two = task_visibility_notice_text(["ann@example.com", "bo@example.com"])
    assert names(two) == "Ann and Bo" and "who manage this agent" in two
    five = [f"{name}@example.com" for name in ("ann", "bo", "cy", "di", "ed")]
    assert names(task_visibility_notice_text(five)) == "Ann, Bo, Cy and 2 others"
    assert names(task_visibility_notice_text(five[:4])) == "Ann, Bo, Cy and 1 other"


async def test_a_notice_that_fails_to_save_shows_on_the_next_task(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        project_id = await _shared_agent(client, db_uri)
        _make_manager(db_uri, BOB, project_id)
        alice = _session(db_uri, project_id, ALICE)
        # A real store failure is hard to cause on demand, so fail only the notice's append.
        append = SqlAlchemyConversationStore.append

        def failing_append(self: Any, conversation_id: str, items: Any, **kwargs: Any) -> Any:
            if any(item.type == "resource_event" for item in items):
                raise RuntimeError("store down")
            return append(self, conversation_id, items, **kwargs)

        monkeypatch.setattr(SqlAlchemyConversationStore, "append", failing_append)
        failed, first = await _call(client, alice, "omni_task_record", title="Book the venue")
        assert not failed and "notice" not in first
        monkeypatch.setattr(SqlAlchemyConversationStore, "append", append)

        failed, second = await _call(client, alice, "omni_task_record", title="Order lunch")
        assert not failed and second["notice"] == task_visibility_notice_text([BOB])
        assert len(_notices(db_uri, alice)) == 1
    finally:
        for stop in unregister:
            stop()


async def test_a_persons_chat_sees_and_moves_only_children_in_their_scope(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        project_id = await _shared_agent(client, db_uri)
        alice = _session(db_uri, project_id, ALICE)
        bob = _session(db_uri, project_id, BOB)
        alice_task = await _task(client, alice, "Spring launch")
        bob_task = await _task(client, bob, "Beta checklist")
        failed, mine = await _call(
            client, alice, "ticket_create", title="Draft merged", related_ids=[alice_task]
        )
        assert not failed, mine
        failed, theirs = await _call(
            client, bob, "ticket_create", title="Checklist reviewed", related_ids=[bob_task]
        )
        assert not failed, theirs
        # The agent's team orders children across everyone's work.
        worker = _session(db_uri, project_id, ALICE, role=True)
        for child in (mine["id"], theirs["id"]):
            failed, output = await _call(
                client, worker, "ticket_child_place", ticket_id=alice_task, child_ticket_id=child
            )
            assert not failed, output

        # Alice's chat sees the whole order but only her own child's ticket.
        failed, family = await _call(client, alice, "ticket_children", ticket_id=alice_task)
        assert not failed, family
        assert [link["ticket_id"] for link in family["children"]] == [mine["id"], theirs["id"]]
        assert [bool(link["ticket"]) for link in family["children"]] == [True, False]
        failed, got = await _call(client, alice, "ticket_get", ticket_id=alice_task)
        assert not failed and [bool(link["ticket"]) for link in got["children"]] == [True, False]

        # Neither chat can move a ticket outside its scope, as parent or as child.
        for thread, arguments in [
            (alice, {"ticket_id": alice_task, "child_ticket_id": theirs["id"], "position": 0}),
            (alice, {"ticket_id": bob_task, "child_ticket_id": mine["id"]}),
            (bob, {"ticket_id": alice_task, "child_ticket_id": theirs["id"]}),
            # Another spelling of the same ids doesn't get around the scope.
            (
                alice,
                {
                    "ticket_id": alice_task,
                    "child_ticket_id": theirs["id"].upper(),
                    "child_project_id": str(uuid.UUID(project_id)),
                },
            ),
        ]:
            failed, text = await _call(
                client, thread, "ticket_child_place", parse_json=False, **arguments
            )
            assert failed and text == OUT_OF_SCOPE, (arguments, text)
        failed, text = await _call(
            client, bob, "ticket_children", parse_json=False, ticket_id=alice_task
        )
        assert failed and text == OUT_OF_SCOPE
    finally:
        for stop in unregister:
            stop()
