"""Transferring an agent to another person, through the real server app.

Alice owns the agent; Bob is an Editor on it; Carol is the person it goes to; Dave
has no access. Until Carol sets its identity the agent keeps running as Alice;
after, new work runs as Carol and ticket workers Alice's identity had already
started finish as Alice.
"""

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy import create_engine, update

from omnigent.db.db_models import SqlConversation
from omnigent.errors import ErrorCode, OmnigentError
from omnigent.factory.access import agent_caller
from omnigent.factory.ticket_store import SqlAlchemyProjectTicketStore
from omnigent.factory.ticket_workers import _workers
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from omnigent.server.auth import LEVEL_EDIT, LEVEL_MANAGE
from omnigent.server.omni_agents import EARLIER_IDENTITY_GRACE_SECONDS, OmniAgentService
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    HEADERS,
    client_for,  # noqa: F401
)
from tests.server.routes.test_factory_routes import BOB
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_scope import _session, _task
from tests.server.test_omni_agent_sessions import _register
from tests.server.test_omni_agent_worker_scope import worker_for

pytestmark = pytest.mark.asyncio

CAROL = "carol@example.com"
DAVE = "dave@example.com"


def _as(user: str) -> dict[str, str]:
    return {"X-Forwarded-Email": user}


async def _agent(client: Any) -> dict[str, Any]:
    """Alice's agent, its board on, with Bob as an Editor."""
    created = await client.post(
        "/v1/omni-agents",
        json={"name": "Release desk", "instructions": "Keep releases moving."},
        headers=HEADERS,
    )
    assert created.status_code == 200, created.text
    agent = created.json()
    opened = await client.get(f"/v1/omni-agents/{agent['id']}/thread", headers=HEADERS)
    assert opened.status_code == 200, opened.text
    granted = await client.put(
        f"/v1/projects/{agent['project_id']}/factory/shares/{BOB}",
        headers=HEADERS,
        json={"level": "editor"},
    )
    assert granted.status_code == 200, granted.text
    return agent


async def _transfer(client: Any, agent_id: str, user: str, to: str, **extra: Any) -> Any:
    return await client.post(
        f"/v1/omni-agents/{agent_id}/transfer", json={"to": to, **extra}, headers=_as(user)
    )


async def test_only_the_owner_can_transfer_and_omni_never_moves(
    client_for: Any,  # noqa: F811
) -> None:
    client = client_for("factory")
    agent = await _agent(client)

    # An Editor is refused; someone without access doesn't see it at all.
    refused = await _transfer(client, agent["id"], BOB, CAROL)
    assert refused.status_code == 403, refused.text
    assert "owner" in refused.json()["error"]["message"]
    hidden = await _transfer(client, agent["id"], DAVE, CAROL)
    assert hidden.status_code == 404, hidden.text

    omni = (await client.get("/v1/omni-agents/omni", headers=HEADERS)).json()
    for target, body in (
        (omni["id"], {"to": CAROL}),
        (agent["id"], {"to": ALICE}),
        (agent["id"], {"to": "   "}),
        (agent["id"], {"to": CAROL, "kind": "service_principal"}),
    ):
        bad = await client.post(f"/v1/omni-agents/{target}/transfer", json=body, headers=HEADERS)
        assert bad.status_code == 400, (body, bad.text)

    # None of that left a transfer behind.
    got = (await client.get(f"/v1/omni-agents/{agent['id']}", headers=HEADERS)).json()
    assert got["transfer"] is None and got["transfers"] == []
    # And a recipient can't take over an agent nobody offered them.
    early = await client.post(f"/v1/omni-agents/{agent['id']}/identity", headers=_as(BOB))
    assert early.status_code == 403, early.text


async def test_a_transfer_waits_for_the_recipient_then_moves_ownership(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    agent = await _agent(client)
    projects = SqlAlchemyProjectStore(db_uri)
    # Launch defaults that name Alice's machine, and one that doesn't.
    stored = projects.get(agent["id"], user_id=ALICE)
    assert stored is not None
    projects.update(
        agent["id"],
        user_id=ALICE,
        config={
            **stored.config,
            "host_id": "alices-laptop",
            "workspace": "/w",
            "base_branch": "dev",
        },
    )

    offered = await _transfer(client, agent["id"], ALICE, CAROL)
    assert offered.status_code == 200, offered.text
    pending = offered.json()
    assert pending["transfer"]["to"] == CAROL and pending["transfer"]["by"] == ALICE
    assert isinstance(pending["transfer"]["at"], int)
    # Nothing about how it runs has changed yet.
    assert pending["owner"] == ALICE and pending["identity"] == ALICE

    # Carol can see it, as a Viewer, until she takes it over.
    seen = await client.get(f"/v1/omni-agents/{agent['id']}", headers=_as(CAROL))
    assert seen.status_code == 200, seen.text
    assert seen.json()["access"] == "viewer"
    assert seen.json()["transfer"]["to"] == CAROL

    # Only Carol can set the identity.
    for user in (ALICE, BOB):
        refused = await client.post(f"/v1/omni-agents/{agent['id']}/identity", headers=_as(user))
        assert refused.status_code == 403, (user, refused.text)

    taken = await client.post(f"/v1/omni-agents/{agent['id']}/identity", headers=_as(CAROL))
    assert taken.status_code == 200, taken.text
    moved = taken.json()
    assert moved["owner"] == CAROL and moved["identity"] == CAROL
    assert moved["access"] == "owner" and moved["transfer"] is None
    [record] = moved["transfers"]
    assert record["from"] == ALICE and record["to"] == CAROL and record["by"] == ALICE
    assert record["at"] == pending["transfer"]["at"]
    assert record["identity_set_at"] >= record["at"]
    assert moved["name"] == "Release desk"
    assert moved["instructions"] == "Keep releases moving."

    # Carol lists it once, as hers; Alice keeps it as an Editor and Bob stays an Editor.
    carols = (await client.get("/v1/omni-agents", headers=_as(CAROL))).json()["data"]
    assert [row["access"] for row in carols if row["id"] == agent["id"]] == ["owner"]
    for user in (ALICE, BOB):
        got = await client.get(f"/v1/omni-agents/{agent['id']}", headers=_as(user))
        assert got.status_code == 200, (user, got.text)
        assert got.json()["access"] == "editor"
    # Alice no longer owns it, so she can't transfer it again.
    again = await _transfer(client, agent["id"], ALICE, DAVE)
    assert again.status_code == 403, again.text

    after = projects.get(agent["id"], user_id=CAROL)
    assert after is not None
    assert "host_id" not in after.config and "workspace" not in after.config
    assert after.config["base_branch"] == "dev"


async def test_the_owner_can_cancel_before_the_recipient_acts(
    client_for: Any,  # noqa: F811
) -> None:
    client = client_for("factory")
    agent = await _agent(client)
    assert (await _transfer(client, agent["id"], ALICE, CAROL)).status_code == 200

    # Bob, an Editor, can't withdraw it.
    refused = await client.delete(f"/v1/omni-agents/{agent['id']}/transfer", headers=_as(BOB))
    assert refused.status_code == 403, refused.text

    cancelled = await client.delete(f"/v1/omni-agents/{agent['id']}/transfer", headers=HEADERS)
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["transfer"] is None
    # The Viewer share the offer gave Carol goes with it, and so does her takeover.
    gone = await client.get(f"/v1/omni-agents/{agent['id']}", headers=_as(CAROL))
    assert gone.status_code == 404, gone.text
    late = await client.post(f"/v1/omni-agents/{agent['id']}/identity", headers=_as(CAROL))
    assert late.status_code == 404, late.text

    # Offering it to Bob keeps his Editor access: the offer only adds a share when none exists.
    assert (await _transfer(client, agent["id"], ALICE, BOB)).status_code == 200
    bobs = await client.get(f"/v1/omni-agents/{agent['id']}", headers=_as(BOB))
    assert bobs.json()["access"] == "editor"


async def test_running_workers_finish_as_the_old_identity_and_new_work_runs_as_the_new(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        agent = await _agent(client)
        project_id = agent["id"]
        bob = _session(db_uri, project_id, BOB)
        task = await _task(client, bob, "Book the offsite venue")
        # Alice's identity is working Bob's task when the agent changes hands.
        running = worker_for(db_uri, project_id, task)
        alices_thread = _session(db_uri, project_id, ALICE)

        assert (await _transfer(client, project_id, ALICE, CAROL)).status_code == 200
        taken = await client.post(f"/v1/omni-agents/{project_id}/identity", headers=_as(CAROL))
        assert taken.status_code == 200, taken.text
        until = taken.json()["transfers"][0]["identity_set_at"] + EARLIER_IDENTITY_GRACE_SECONDS

        # A worker Alice's identity started after the switch, made so by its timestamp.
        late = worker_for(db_uri, project_id, task)
        conversations = SqlAlchemyConversationStore(db_uri)
        engine = create_engine(db_uri)
        try:
            with engine.begin() as connection:
                connection.execute(
                    update(SqlConversation)
                    .where(SqlConversation.id == late[ORCHESTRATION_SOURCE_HEADER])
                    .values(created_at=until + 60)
                )
        finally:
            engine.dispose()

        factory = client._transport.app.state.factory
        project = factory.project(project_id, refresh_gate=False)
        assert project is not None and project.user_id == CAROL

        def conv(headers: dict[str, str]) -> Any:
            found = conversations.get_conversation(headers[ORCHESTRATION_SOURCE_HEADER])
            assert found is not None
            return found

        # The running worker still works for the board, with the authority it began with.
        assert factory.works_for_project(project, ALICE, conv(running))
        caller = agent_caller(factory, project, running[ORCHESTRATION_SOURCE_HEADER], ALICE)
        assert caller.level == LEVEL_MANAGE and caller.principal_id == ALICE
        # It reads as working its ticket, and its writes still land.
        listed = {session.id for session, _ in _workers(factory, project, task)}
        assert running[ORCHESTRATION_SOURCE_HEADER] in listed
        failed, receipt = await _call(
            client, running, "ticket_comment", ticket_id=task, text="Venue booked"
        )
        assert not failed, receipt

        # Alice's later worker and her own chat get no such allowance: she's an Editor now.
        for headers in (late, alices_thread):
            assert not factory.works_for_project(project, ALICE, conv(headers))
            assert (
                agent_caller(factory, project, headers[ORCHESTRATION_SOURCE_HEADER], ALICE).level
                == LEVEL_EDIT
            )
        assert late[ORCHESTRATION_SOURCE_HEADER] not in {
            session.id for session, _ in _workers(factory, project, task)
        }

        # New work runs as Carol: the board's owner, whose sessions work for it.
        carols = worker_for_owner(db_uri, project_id, task, CAROL)
        assert factory.works_for_project(project, CAROL, conv(carols))
        assert factory.project_level(project, CAROL) == LEVEL_MANAGE
        assert factory.project_level(project, BOB) == LEVEL_EDIT
        assert factory.project_level(project, DAVE) is None
    finally:
        for stop in unregister:
            stop()


async def test_stale_reads_and_agents_cannot_move_ownership(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        agent = await _agent(client)
        project_id = agent["id"]
        alices = _session(db_uri, project_id, ALICE)
        # An agent session can't start, withdraw or take up a transfer, even its owner's.
        for method, path, body in (
            ("POST", "transfer", {"to": CAROL}),
            ("DELETE", "transfer", None),
            ("POST", "identity", None),
        ):
            refused = await client.request(
                method,
                f"/v1/omni-agents/{project_id}/{path}",
                json=body,
                headers={**HEADERS, **alices},
            )
            assert refused.status_code == 403, refused.text

        assert (await _transfer(client, project_id, ALICE, CAROL)).status_code == 200
        service = OmniAgentService(SqlAlchemyProjectStore(db_uri))
        stale = service.get(ALICE, project_id)
        assert stale is not None and stale.transfer is not None
        # Alice edits the agent after this read; taking it over keeps the edit.
        edited = await client.patch(
            f"/v1/omni-agents/{project_id}",
            json={"instructions": "Ship on Thursdays."},
            headers=HEADERS,
        )
        assert edited.status_code == 200, edited.text
        moved = service.set_identity(CAROL, stale)
        assert moved.project.user_id == CAROL
        assert moved.instructions == "Ship on Thursdays."

        # Alice's read from before the switch can't withdraw or retarget it any more.
        for write in (
            lambda: service.cancel_transfer(None, ALICE, stale),
            lambda: service.transfer(None, ALICE, stale, DAVE),
        ):
            with pytest.raises(OmnigentError) as refused_write:
                write()
            assert refused_write.value.code == ErrorCode.CONFLICT
        after = service.get(CAROL, project_id)
        assert after is not None and after.project.user_id == CAROL and after.transfer is None
    finally:
        for stop in unregister:
            stop()


async def test_old_workers_lose_the_allowance_once_archived_or_their_owner_is_removed(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        agent = await _agent(client)
        project_id = agent["id"]
        bob = _session(db_uri, project_id, BOB)
        task = await _task(client, bob, "Book the offsite venue")
        running = worker_for(db_uri, project_id, task)
        finished = worker_for(db_uri, project_id, task)
        assert (await _transfer(client, project_id, ALICE, CAROL)).status_code == 200
        taken = await client.post(f"/v1/omni-agents/{project_id}/identity", headers=_as(CAROL))
        assert taken.status_code == 200, taken.text

        conversations = SqlAlchemyConversationStore(db_uri)
        engine = create_engine(db_uri)
        try:
            with engine.begin() as connection:
                connection.execute(
                    update(SqlConversation)
                    .where(SqlConversation.id == finished[ORCHESTRATION_SOURCE_HEADER])
                    .values(archived=True)
                )
        finally:
            engine.dispose()
        factory = client._transport.app.state.factory
        project = factory.project(project_id, refresh_gate=False)
        assert project is not None

        def conv(headers: dict[str, str]) -> Any:
            found = conversations.get_conversation(headers[ORCHESTRATION_SOURCE_HEADER])
            assert found is not None
            return found

        # Reopening its ticket mustn't bring an archived worker back as Alice.
        assert factory.works_for_project(project, ALICE, conv(running))
        assert not factory.works_for_project(project, ALICE, conv(finished))

        # Once Carol removes Alice, Alice's running worker can't act on the board.
        removed = await client.delete(
            f"/v1/projects/{project_id}/factory/shares/{ALICE}", headers=_as(CAROL)
        )
        assert removed.status_code in (200, 204), removed.text
        project = factory.project(project_id, refresh_gate=False)
        with pytest.raises(OmnigentError) as refused:
            agent_caller(factory, project, running[ORCHESTRATION_SOURCE_HEADER], ALICE)
        assert refused.value.code == ErrorCode.NOT_FOUND
    finally:
        for stop in unregister:
            stop()


def worker_for_owner(db_uri: str, project_id: str, ticket_id: str, owner: str) -> dict[str, str]:
    """A worker session *owner* runs on *ticket_id*, as the board's launches make them."""
    from omnigent.factory.ticket_workers import TICKET_WORKER_LABEL_KEY

    worker = _session(db_uri, project_id, owner, role=True)
    conversations = SqlAlchemyConversationStore(db_uri)
    session_id = worker[ORCHESTRATION_SOURCE_HEADER]
    stored = conversations.get_conversation(session_id)
    assert stored is not None
    conversations.set_labels(session_id, {**stored.labels, TICKET_WORKER_LABEL_KEY: ticket_id})
    SqlAlchemyProjectTicketStore(db_uri).link_session(project_id, ticket_id, session_id)
    return worker
