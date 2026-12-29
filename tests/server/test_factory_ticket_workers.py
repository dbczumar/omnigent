"""One worker session per ticket on an Omni Agent's board, through the real app.

Assigning two tickets to one role starts two sessions from it, each labeled with and
linked to its ticket and neither bound as the role's own session. A person's comment
goes to that ticket's session, Done archives it, and reopening brings it back. A
board that isn't an agent's keeps the role's one session.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from omnigent.factory import tickets
from omnigent.factory.access import FactoryCaller
from omnigent.factory.identity_store import SqlAlchemyProjectIdentityStore
from omnigent.factory.notifications import FactoryNotifications
from omnigent.factory.ticket_workers import (
    TICKET_WORKER_LABEL_KEY,
    TicketWorkers,
    open_ticket_worker,
)
from omnigent.server.auth import LEVEL_MANAGE
from omnigent.stores.conversation_store import PROJECT_IDENTITY_LABEL_KEY
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.server.routes.test_factory_identity_sessions import (  # noqa: F401
    ALICE,
    IDENTITY_AGENT_ID,
    _project_with_identity,
    client_for,
)

pytestmark = pytest.mark.asyncio


class _Turns:
    """The session plane's turn intake, recording what each session was sent."""

    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []

    async def deliver(self, session_id: str, request: Any) -> bool:
        self.sent.append((session_id, request.text))
        return True


async def _board(client: Any, db_uri: str, *, agent: bool) -> tuple[Any, str, str, _Turns]:
    app = client._transport.app
    project_id, role_id = await _project_with_identity(client, db_uri, factory_on=True)
    if agent:
        projects = SqlAlchemyProjectStore(db_uri)
        project = projects.get(project_id, user_id=ALICE)
        assert project is not None
        projects.update(
            project_id,
            config={**project.config, "omni_agent": {"v": 1, "instructions": "Help"}},
            user_id=ALICE,
        )
    turns = _Turns()
    app.state.turn_delivery = turns
    return app, project_id, role_id, turns


def _caller(app: Any, project_id: str) -> FactoryCaller:
    project = app.state.factory.project(project_id)
    assert project is not None
    return FactoryCaller(ALICE, project, LEVEL_MANAGE)


async def _settled(workers: TicketWorkers) -> None:
    # Writes hand tickets to the loop; let every reconcile they start finish.
    for _ in range(50):
        await asyncio.sleep(0)
        if not workers._tasks:
            return
        await asyncio.gather(*list(workers._tasks), return_exceptions=True)


async def test_each_assigned_ticket_gets_its_own_session_from_the_role(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    app, project_id, role_id, turns = await _board(client, db_uri, agent=True)
    factory = app.state.factory
    workers = TicketWorkers(app, factory)
    workers.start()
    conversations = SqlAlchemyConversationStore(db_uri)
    try:
        assigned = [{"key": "assignee", "value": role_id}]
        first = tickets.create_ticket(
            factory, _caller(app, project_id), title="Renew the cert", labels=assigned
        )
        second = tickets.create_ticket(
            factory, _caller(app, project_id), title="Book the room", labels=assigned
        )
        await _settled(workers)

        project = factory.project(project_id)
        sessions = {}
        for ticket in (first, second):
            worker = open_ticket_worker(factory, project, ticket["id"], role_id)
            assert worker is not None, ticket
            assert worker.labels[TICKET_WORKER_LABEL_KEY] == ticket["id"]
            assert worker.labels[PROJECT_IDENTITY_LABEL_KEY] == role_id
            assert f"T-{ticket['number']}" in worker.title
            sessions[ticket["id"]] = worker.id
        # Two at once, in parallel: no queue behind one role session.
        assert len(set(sessions.values())) == 2
        identity = SqlAlchemyProjectIdentityStore(db_uri).get_identity(project_id, role_id)
        assert identity is not None and identity.active_session_id is None
        # Each got its kickoff once, naming its own ticket.
        kickoffs = dict(turns.sent)
        assert len(turns.sent) == 2
        for ticket in (first, second):
            assert f"T-{ticket['number']}" in kickoffs[sessions[ticket["id"]]]

        # A later write to the ticket keeps the same session.
        tickets.update_ticket(
            factory, _caller(app, project_id), first["id"], stage_id="in_progress"
        )
        await _settled(workers)
        again = open_ticket_worker(factory, factory.project(project_id), first["id"], role_id)
        assert again is not None and again.id == sessions[first["id"]]

        # Done ends the first ticket's session; the second keeps working. The write
        # runs under a bounded label projection, as the ticket-write plane's do, which
        # must not hide the worker from the reconcile it sets off.
        with factory.bounded_session_reads((PROJECT_IDENTITY_LABEL_KEY,)):
            tickets.update_ticket(
                factory,
                _caller(app, project_id),
                first["id"],
                stage_id="done",
                comment=(
                    "Renewed the cert for another year, so the site keeps serving without "
                    "warnings. Nothing else changes for you. The new expiry date is on the "
                    "ticket, and the renewal log is attached as evidence."
                ),
                final=True,
            )
        await _settled(workers)
        ended = conversations.get_conversation(sessions[first["id"]])
        assert ended is not None and ended.archived
        kept = conversations.get_conversation(sessions[second["id"]])
        assert kept is not None and not kept.archived

        # A person's comment on the second ticket goes to its own session.
        sent: list[tuple[str, str]] = []

        async def deliver(session: Any, text: str, **_options: Any) -> bool:
            sent.append((session.id, text))
            return True

        notifications = FactoryNotifications(
            factory, deliver, elect_scanner=lambda: False, batch_writes_enabled=lambda: True
        )
        tickets.update_ticket(
            factory, _caller(app, project_id), second["id"], comment="Room 4 please."
        )
        await notifications.run_pass()
        assert any(
            session == sessions[second["id"]] and "Room 4 please." in text
            for session, text in sent
        ), sent

        # Reopening the first ticket brings its session back rather than starting another.
        tickets.update_ticket(
            factory, _caller(app, project_id), first["id"], stage_id="in_progress"
        )
        await _settled(workers)
        back = conversations.get_conversation(sessions[first["id"]])
        assert back is not None and not back.archived
        assert turns.sent[-1][0] == sessions[first["id"]]
        assert "reopened" in turns.sent[-1][1]
    finally:
        await workers.stop()


async def test_a_handed_off_ticket_ends_the_old_workers_session(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    app, project_id, role_id, turns = await _board(client, db_uri, agent=True)
    factory = app.state.factory
    other_id = (
        SqlAlchemyProjectIdentityStore(db_uri)
        .create_identity(
            project_id,
            actor_user_id=ALICE,
            name="Writer",
            agent_id=IDENTITY_AGENT_ID,
            session_overrides={"workspace": "/work/writer"},
        )
        .id
    )
    workers = TicketWorkers(app, factory)
    workers.start()
    conversations = SqlAlchemyConversationStore(db_uri)
    try:
        ticket = tickets.create_ticket(
            factory,
            _caller(app, project_id),
            title="Renew the cert",
            labels=[{"key": "assignee", "value": role_id}],
        )
        await _settled(workers)
        first = open_ticket_worker(factory, factory.project(project_id), ticket["id"], role_id)
        assert first is not None

        tickets.update_ticket(
            factory,
            _caller(app, project_id),
            ticket["id"],
            add_labels=[{"key": "assignee", "value": other_id}],
        )
        await _settled(workers)
        handed = conversations.get_conversation(first.id)
        assert handed is not None and handed.archived
        second = open_ticket_worker(factory, factory.project(project_id), ticket["id"], other_id)
        assert second is not None and second.id != first.id

        # A worker a person archived by hand stays archived; nothing restarts or revives it.
        conversations.update_conversation(second.id, archived=True)
        sent = len(turns.sent)
        tickets.update_ticket(factory, _caller(app, project_id), ticket["id"], comment="Any news?")
        await _settled(workers)
        kept = conversations.get_conversation(second.id)
        assert kept is not None and kept.archived
        assert len(turns.sent) == sent
        assert (
            open_ticket_worker(factory, factory.project(project_id), ticket["id"], other_id)
            is None
        )
    finally:
        await workers.stop()


async def test_other_boards_keep_the_roles_one_session(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    app, project_id, role_id, turns = await _board(client, db_uri, agent=False)
    factory = app.state.factory
    workers = TicketWorkers(app, factory)
    workers.start()
    try:
        ticket = tickets.create_ticket(
            factory,
            _caller(app, project_id),
            title="Renew the cert",
            labels=[{"key": "assignee", "value": role_id}],
        )
        await _settled(workers)
        assert (
            open_ticket_worker(factory, factory.project(project_id), ticket["id"], role_id) is None
        )
        assert turns.sent == []
        assert factory.tickets.ticket_sessions(project_id, ticket["id"]).items == []
    finally:
        await workers.stop()
