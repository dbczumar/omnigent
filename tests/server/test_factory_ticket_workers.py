"""One worker session per ticket on an Omni Agent's board, through the real app.

Assigning two tickets to one role starts two sessions from it, each labeled with and
linked to its ticket and neither bound as the role's own session. A person's comment
goes to that ticket's session, Done archives it, and reopening brings it back. Reviews
work the same way: each ticket in review gets its own session from the reviewer role,
which signs off on that ticket only and resumes for a re-review. A board that isn't an
agent's keeps the roles' one session.

The board's coordinator stays one session: routine news reaches it in one digest at
most every ten minutes, a question wakes it at once, and a killed coordinator is started
again and told to rebuild from the board.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from omnigent.errors import OmnigentError
from omnigent.factory import notifications as notifications_module
from omnigent.factory import ticket_store, tickets
from omnigent.factory.access import FactoryCaller
from omnigent.factory.identity_store import LEAD_IDENTITY_UUID, SqlAlchemyProjectIdentityStore
from omnigent.factory.notifications import FactoryNotifications
from omnigent.factory.runtime import collect_ticket_writes
from omnigent.factory.ticket_workers import (
    COORDINATOR_RESTART_TEXT,
    TICKET_WORKER_LABEL_KEY,
    NoConnectedHostForRole,
    TicketWorkers,
    open_ticket_worker,
    review_kickoff_text,
)
from omnigent.omni_agents.scope import TASK_LABEL_KEY
from omnigent.server.auth import LEVEL_MANAGE
from omnigent.stores.conversation_store import PROJECT_IDENTITY_LABEL_KEY
from omnigent.stores.conversation_store.activity_error import LATEST_ACTIVITY_ERROR_LABEL_KEY
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from omnigent.util.session_lifecycle import CLOSED_LABEL_KEY
from tests.server.routes.test_factory_identity_sessions import (  # noqa: F401
    ALICE,
    IDENTITY_AGENT_ID,
    _online_host,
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
    if agent:
        # An agent's board keeps its coordinator running; start it before the test's writes.
        project = app.state.factory.project(project_id)
        await TicketWorkers(app, app.state.factory).keep_coordinator(project)
        turns.sent.clear()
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


async def test_a_worker_names_the_category_its_ticket_was_filed_without(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    app, project_id, role_id, turns = await _board(client, db_uri, agent=True)
    factory = app.state.factory
    workers = TicketWorkers(app, factory)
    workers.start()
    try:
        assigned = [{"key": "assignee", "value": role_id}]
        task = [*assigned, {"key": TASK_LABEL_KEY, "value": ""}]
        filed = tickets.create_ticket(
            factory,
            _caller(app, project_id),
            title="Renew the cert",
            labels=[*task, {"key": "category", "value": "Certificates"}],
        )
        bare = tickets.create_ticket(
            factory, _caller(app, project_id), title="Book the room", labels=task
        )
        # A worker's own sub-ticket isn't a task: it's never shown with a category.
        step = tickets.create_ticket(
            factory, _caller(app, project_id), title="Check the room's size", labels=assigned
        )
        await _settled(workers)

        project = factory.project(project_id)
        kickoffs = dict(turns.sent)
        for ticket in (filed, bare, step):
            worker = open_ticket_worker(factory, project, ticket["id"], role_id)
            assert worker is not None, ticket
            ticket["kickoff"] = kickoffs[worker.id]
        assert "category" not in filed["kickoff"]
        assert "category" not in step["kickoff"]
        assert f"T-{bare['number']} has no category yet" in bare["kickoff"]
        assert "one or two words" in bare["kickoff"]
        assert "at most 14 characters" in bare["kickoff"]
        assert "`add_labels` with key `category`" in bare["kickoff"]
        assert bare["kickoff"].endswith(
            "Reuse one of the board's when it covers the work: Certificates; never add one "
            "that overlaps them."
        )
    finally:
        await workers.stop()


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


async def _reviewer_board(
    client: Any, db_uri: str, *, agent: bool
) -> tuple[Any, str, str, str, _Turns]:
    """A board whose first role builds and a second, Checker, is its reviewer."""
    from omnigent.factory.project_settings import SqlAlchemyFactorySettingsStore

    app, project_id, role_id, turns = await _board(client, db_uri, agent=agent)
    reviewer_id = (
        SqlAlchemyProjectIdentityStore(db_uri)
        .create_identity(
            project_id,
            actor_user_id=ALICE,
            name="Checker",
            agent_id=IDENTITY_AGENT_ID,
            session_overrides={"workspace": "/work/checker"},
        )
        .id
    )
    SqlAlchemyFactorySettingsStore(db_uri).update(
        project_id, actor_user_id=ALICE, changes={"reviewer_identity": reviewer_id}
    )
    return app, project_id, role_id, reviewer_id, turns


def _recording_notifications(factory: Any) -> tuple[FactoryNotifications, list[tuple[str, str]]]:
    sent: list[tuple[str, str]] = []

    async def deliver(session: Any, text: str, **_options: Any) -> bool:
        sent.append((session.id, text))
        return True

    notifications = FactoryNotifications(
        factory, deliver, elect_scanner=lambda: False, batch_writes_enabled=lambda: True
    )
    return notifications, sent


async def test_each_review_is_the_tickets_own_session_and_a_rereview_resumes_it(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    app, project_id, role_id, reviewer_id, turns = await _reviewer_board(
        client, db_uri, agent=True
    )
    factory = app.state.factory
    workers = TicketWorkers(app, factory)
    workers.start()
    conversations = SqlAlchemyConversationStore(db_uri)
    notifications, sent = _recording_notifications(factory)
    try:
        assigned = [{"key": "assignee", "value": role_id}]
        first, second = (
            tickets.create_ticket(factory, _caller(app, project_id), title=title, labels=assigned)
            for title in ("Renew the cert", "Book the room")
        )
        await _settled(workers)
        project = factory.project(project_id)
        # Building starts no review session.
        for ticket in (first, second):
            assert (
                open_ticket_worker(factory, project, ticket["id"], reviewer_id, review=True)
                is None
            )

        for ticket in (first, second):
            tickets.update_ticket(
                factory, _caller(app, project_id), ticket["id"], stage_id="review"
            )
        await _settled(workers)
        reviews = {}
        for ticket in (first, second):
            review = open_ticket_worker(factory, project, ticket["id"], reviewer_id, review=True)
            assert review is not None, ticket
            assert review.labels[TICKET_WORKER_LABEL_KEY] == ticket["id"]
            assert review.labels[PROJECT_IDENTITY_LABEL_KEY] == reviewer_id
            reviews[ticket["id"]] = review.id
            # The builder's worker keeps going beside it.
            worker = open_ticket_worker(factory, project, ticket["id"], role_id)
            assert worker is not None and worker.id != review.id
        # Two reviews at once, in parallel, and not bound as the role's own session.
        assert len(set(reviews.values())) == 2
        identity = SqlAlchemyProjectIdentityStore(db_uri).get_identity(project_id, reviewer_id)
        assert identity is not None and identity.active_session_id is None
        for ticket in (first, second):
            kickoff = [text for session, text in turns.sent if session == reviews[ticket["id"]]]
            assert len(kickoff) == 1 and f"T-{ticket['number']}" in kickoff[0]

        # Each move into review goes to that ticket's own review session.
        await notifications.run_pass()
        for ticket in (first, second):
            assert [
                session
                for session, text in sent
                if "entered the review stage" in text and ticket["id"] in text
            ] == [reviews[ticket["id"]]], sent

        # Its sign-off counts for its own ticket, as the reviewer role's does, and for no other.
        review_caller = FactoryCaller(
            ALICE, project, LEVEL_MANAGE, source_session_id=reviews[first["id"]]
        )
        approval = [{"key": "approved", "value": "a" * 40}]
        with pytest.raises(OmnigentError, match="reviewer"):
            tickets.update_ticket(factory, review_caller, second["id"], add_labels=approval)
        approved = tickets.update_ticket(factory, review_caller, first["id"], add_labels=approval)
        assert {"key": "approved", "value": "a" * 40} in [
            {"key": label["key"], "value": label["value"]} for label in approved["labels"]
        ]

        # Sent back to build, the review session waits; back in review, the same one resumes.
        tickets.update_ticket(
            factory, _caller(app, project_id), second["id"], stage_id="in_progress"
        )
        await _settled(workers)
        waiting = conversations.get_conversation(reviews[second["id"]])
        assert waiting is not None and not waiting.archived
        sent.clear()
        tickets.update_ticket(factory, _caller(app, project_id), second["id"], stage_id="review")
        await _settled(workers)
        await notifications.run_pass()
        again = open_ticket_worker(factory, project, second["id"], reviewer_id, review=True)
        assert again is not None and again.id == reviews[second["id"]]
        assert [session for session, text in sent if "entered the review stage" in text] == [
            reviews[second["id"]]
        ], sent

        # Done ends the ticket's review session with its worker.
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
        ended = conversations.get_conversation(reviews[first["id"]])
        assert ended is not None and ended.archived
        # An ended review session signs off nothing.
        with pytest.raises(OmnigentError):
            tickets.update_ticket(
                factory,
                review_caller,
                first["id"],
                add_labels=[{"key": "approved", "value": "b" * 40}],
            )
    finally:
        await workers.stop()


async def test_other_boards_keep_the_reviewer_roles_one_session(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    app, project_id, role_id, reviewer_id, turns = await _reviewer_board(
        client, db_uri, agent=False
    )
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
        tickets.update_ticket(factory, _caller(app, project_id), ticket["id"], stage_id="review")
        await _settled(workers)
        project = factory.project(project_id)
        assert open_ticket_worker(factory, project, ticket["id"], reviewer_id, review=True) is None
        assert turns.sent == []
        assert factory.tickets.ticket_sessions(project_id, ticket["id"]).items == []
    finally:
        await workers.stop()


def test_the_ticket_worker_label_is_server_owned() -> None:
    from omnigent.server.routes._sessions.helpers import _reject_server_reserved_label_seed

    for at_creation in (False, True):
        with pytest.raises(OmnigentError, match="server-owned"):
            _reject_server_reserved_label_seed(
                {TICKET_WORKER_LABEL_KEY: "a" * 32}, at_creation=at_creation
            )


async def test_a_reviewer_role_that_builds_reviews_from_a_session_of_its_own(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    app, project_id, role_id, reviewer_id, turns = await _reviewer_board(
        client, db_uri, agent=True
    )
    factory = app.state.factory
    workers = TicketWorkers(app, factory)
    workers.start()
    conversations = SqlAlchemyConversationStore(db_uri)
    notifications, sent = _recording_notifications(factory)
    try:
        ticket = tickets.create_ticket(
            factory,
            _caller(app, project_id),
            title="Renew the cert",
            labels=[{"key": "assignee", "value": reviewer_id}],
        )
        await _settled(workers)
        project = factory.project(project_id)
        builder = open_ticket_worker(factory, project, ticket["id"], reviewer_id)
        assert builder is not None
        # The builder moves its own work into review.
        tickets.update_ticket(
            factory,
            FactoryCaller(ALICE, project, LEVEL_MANAGE, source_session_id=builder.id),
            ticket["id"],
            stage_id="review",
        )
        await _settled(workers)
        review = open_ticket_worker(factory, project, ticket["id"], reviewer_id, review=True)
        assert review is not None and review.id != builder.id
        await notifications.run_pass()
        assert [s for s, text in sent if "entered the review stage" in text] == [review.id]

        approval = [{"key": "approved", "value": "a" * 40}]
        # The builder can't sign off its own work, though its role reviews.
        with pytest.raises(OmnigentError, match="reviewer"):
            tickets.update_ticket(
                factory,
                FactoryCaller(ALICE, project, LEVEL_MANAGE, source_session_id=builder.id),
                ticket["id"],
                add_labels=approval,
            )
        tickets.update_ticket(
            factory,
            FactoryCaller(ALICE, project, LEVEL_MANAGE, source_session_id=review.id),
            ticket["id"],
            add_labels=approval,
        )

        # Handed to the other role, the builder's part ends and the review keeps going.
        tickets.update_ticket(
            factory,
            _caller(app, project_id),
            ticket["id"],
            add_labels=[{"key": "assignee", "value": role_id}],
        )
        await _settled(workers)
        ended = conversations.get_conversation(builder.id)
        assert ended is not None and ended.archived
        kept = open_ticket_worker(factory, project, ticket["id"], reviewer_id, review=True)
        assert kept is not None and kept.id == review.id
        worker = open_ticket_worker(factory, project, ticket["id"], role_id)
        assert worker is not None and worker.id not in (builder.id, review.id)

        # Handed back, the reviewer role's own worker resumes, never its review session.
        tickets.update_ticket(
            factory,
            _caller(app, project_id),
            ticket["id"],
            add_labels=[{"key": "assignee", "value": reviewer_id}],
        )
        await _settled(workers)
        rebuilt = open_ticket_worker(factory, project, ticket["id"], reviewer_id)
        assert rebuilt is not None and rebuilt.id == builder.id
        again = open_ticket_worker(factory, project, ticket["id"], reviewer_id, review=True)
        assert again is not None and again.id == review.id
        # The review session got only its kickoff: no worker's turn reached it.
        assert [text for session, text in turns.sent if session == review.id] == [
            review_kickoff_text(ticket["number"], "Renew the cert")
        ]
    finally:
        await workers.stop()


def _coordinator(factory: Any, project_id: str) -> str | None:
    lead = factory.identities.get_identity(project_id, LEAD_IDENTITY_UUID)
    assert lead is not None
    return lead.active_session_id


async def test_a_killed_coordinator_restarts_and_picks_up_the_open_tickets(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    app, project_id, _role_id, turns = await _board(client, db_uri, agent=True)
    factory = app.state.factory
    workers = TicketWorkers(app, factory)
    workers.start()
    conversations = SqlAlchemyConversationStore(db_uri)
    notifications, sent = _recording_notifications(factory)
    try:
        first = _coordinator(factory, project_id)
        assert first is not None
        open_ticket = tickets.create_ticket(
            factory, _caller(app, project_id), title="Renew the cert"
        )
        await _settled(workers)
        # A live coordinator is left alone.
        assert _coordinator(factory, project_id) == first
        assert not any(text == COORDINATOR_RESTART_TEXT for _, text in turns.sent)

        conversations.update_conversation(first, archived=True)
        # The next write on the board starts it again, once, however many writes land.
        filed = tickets.create_ticket(factory, _caller(app, project_id), title="Book the room")
        tickets.comment_on_ticket(
            factory, _caller(app, project_id), open_ticket["id"], text="Any news?"
        )
        await _settled(workers)
        second = _coordinator(factory, project_id)
        assert second is not None and second != first
        restarted = conversations.get_conversation(second)
        assert restarted is not None and not restarted.archived
        assert restarted.labels[PROJECT_IDENTITY_LABEL_KEY] == LEAD_IDENTITY_UUID
        assert [session for session, text in turns.sent if text == COORDINATOR_RESTART_TEXT] == [
            second
        ]

        # What the board holds reaches the new session: the ticket filed meanwhile.
        await notifications.run_pass()
        assert any(session == second and "Book the room" in text for session, text in sent), sent
        assert filed["id"]
    finally:
        await workers.stop()


async def test_the_coordinator_gets_routine_news_in_one_digest_and_questions_at_once(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [1_800_000_001]
    monkeypatch.setattr(ticket_store, "now_epoch", lambda: now[0])
    client = client_for("factory")
    app, project_id, role_id, _turns = await _board(client, db_uri, agent=True)
    factory = app.state.factory
    workers = TicketWorkers(app, factory)
    workers.start()
    notifications, sent = _recording_notifications(factory)
    monkeypatch.setattr(notifications, "_clock", lambda: now[0])
    try:
        coordinator = _coordinator(factory, project_id)
        assert coordinator is not None
        assigned = [{"key": "assignee", "value": role_id}]
        filed = [
            tickets.create_ticket(factory, _caller(app, project_id), title=title, labels=assigned)
            for title in ("Renew the cert", "Book the room", "Order the badges", "Plan the trip")
        ]
        await _settled(workers)
        await notifications.run_pass()
        sent.clear()
        project = factory.project(project_id)
        worker_ids = []
        for ticket in filed:
            worker = open_ticket_worker(factory, project, ticket["id"], role_id)
            assert worker is not None
            worker_ids.append(worker.id)

        # Three workers finish within ten minutes: nothing reaches the coordinator yet.
        for step, ticket, worker_id in zip((0, 120, 240), filed, worker_ids, strict=False):
            now[0] += step
            with collect_ticket_writes() as changes:
                tickets.update_ticket(
                    factory,
                    FactoryCaller(ALICE, project, LEVEL_MANAGE, worker_id),
                    ticket["id"],
                    stage_id="done",
                )
            await notifications.after_write(changes)
            await notifications.run_pass()
        assert [session for session, _ in sent if session == coordinator] == []

        # A question for the coordinator wakes it at once.
        with collect_ticket_writes() as changes:
            tickets.comment_on_ticket(
                factory,
                FactoryCaller(ALICE, project, LEVEL_MANAGE, worker_ids[3]),
                filed[3]["id"],
                text="@Lead which venue should I book?",
            )
        await notifications.after_write(changes)
        to_coordinator = [text for session, text in sent if session == coordinator]
        assert len(to_coordinator) == 1 and "which venue" in to_coordinator[0]

        # When the window closes, the three finished tickets come as one digest turn.
        now[0] += notifications_module.BACKGROUND_DIGEST_SECONDS
        await notifications.run_pass()
        await notifications.run_pass()
        to_coordinator = [text for session, text in sent if session == coordinator]
        assert len(to_coordinator) == 2, to_coordinator
        assert all(ticket["id"] in to_coordinator[1] for ticket in filed[:3])
    finally:
        await workers.stop()


async def test_a_failing_coordinator_start_backs_off_and_never_holds_up_workers(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = client_for("factory")
    app, project_id, role_id, turns = await _board(client, db_uri, agent=True)
    factory = app.state.factory
    workers = TicketWorkers(app, factory)
    attempts = []

    async def failing(project: Any, **_: Any) -> None:
        attempts.append(project.id)
        raise RuntimeError("no runner")

    monkeypatch.setattr(workers, "keep_coordinator", failing)
    workers.start()
    try:
        assigned = [{"key": "assignee", "value": role_id}]
        filed = [
            tickets.create_ticket(factory, _caller(app, project_id), title=title, labels=assigned)
            for title in ("Renew the cert", "Book the room", "Order the badges")
        ]
        await _settled(workers)
        # Each ticket still got its worker, and the failed start wasn't retried at once.
        project = factory.project(project_id)
        for ticket in filed:
            assert open_ticket_worker(factory, project, ticket["id"], role_id) is not None
        assert attempts == [project_id]
        assert len(turns.sent) == 3
    finally:
        await workers.stop()


async def _placed_board(
    client: Any, db_uri: str, monkeypatch: pytest.MonkeyPatch
) -> tuple[Any, str, str]:
    """An agent's board whose owner has a connected host its roles start on."""
    host = _online_host(client._transport.app, monkeypatch)
    app, project_id, _role_id, _turns = await _board(client, db_uri, agent=True)
    return app, project_id, host


async def test_a_board_role_start_places_its_session_on_a_connected_host(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A role and board that save no host start on the owner's host, not on none."""
    client = client_for("factory")
    app, project_id, _role_id, _turns = await _board(client, db_uri, agent=True)
    factory = app.state.factory
    conversations = SqlAlchemyConversationStore(db_uri)
    project = factory.project(project_id)
    assert project is not None
    # Started while no host was connected, it never got one and never ran.
    stranded = _coordinator(factory, project_id)
    assert stranded is not None
    session = conversations.get_conversation(stranded)
    assert session is not None and session.host_id is None and session.runner_id is None

    host = _online_host(app, monkeypatch)
    started = await TicketWorkers(app, factory).start_role(project, LEAD_IDENTITY_UUID)
    assert started is not None and started != stranded
    assert _coordinator(factory, project_id) == started
    placed = conversations.get_conversation(started)
    assert placed is not None and placed.host_id == host
    retired = conversations.get_conversation(stranded)
    assert retired is not None and retired.archived


async def test_a_board_role_start_with_no_connected_host_starts_nothing(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    app, project_id, _role_id, _turns = await _board(client, db_uri, agent=True)
    factory = app.state.factory
    conversations = SqlAlchemyConversationStore(db_uri)
    project = factory.project(project_id)
    assert project is not None
    first = _coordinator(factory, project_id)
    assert first is not None
    conversations.update_conversation(first, archived=True)

    with pytest.raises(NoConnectedHostForRole):
        await TicketWorkers(app, factory).start_role(project, LEAD_IDENTITY_UUID)
    assert _coordinator(factory, project_id) == first


async def test_a_board_role_start_that_replaces_a_closed_session_archives_it(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A role keeps one session: the one a start replaced stops instead of lingering."""
    client = client_for("factory")
    app, project_id, _host = await _placed_board(client, db_uri, monkeypatch)
    factory = app.state.factory
    conversations = SqlAlchemyConversationStore(db_uri)
    project = factory.project(project_id)
    assert project is not None
    workers = TicketWorkers(app, factory)
    first = _coordinator(factory, project_id)
    assert first is not None
    conversations.set_labels(first, {CLOSED_LABEL_KEY: "true"})

    second = await workers.start_role(project, LEAD_IDENTITY_UUID)
    assert second is not None and second != first
    assert _coordinator(factory, project_id) == second
    replaced = conversations.get_conversation(first)
    assert replaced is not None and replaced.archived


async def test_a_board_role_start_resumes_a_live_session_and_starts_a_new_one_once_archived(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The board watch's real start: no replacement, just the role's own identity start."""
    client = client_for("factory")
    app, project_id, _host = await _placed_board(client, db_uri, monkeypatch)
    factory = app.state.factory
    conversations = SqlAlchemyConversationStore(db_uri)
    project = factory.project(project_id)
    assert project is not None
    workers = TicketWorkers(app, factory)
    first = _coordinator(factory, project_id)
    assert first is not None

    # A live session is resumed, as the role's start always does, even when its runner dropped.
    conversations.set_labels(first, {LATEST_ACTIVITY_ERROR_LABEL_KEY: "disconnected"})
    assert await workers.start_role(project, LEAD_IDENTITY_UUID) == first

    # Once archived, the role starts a new session that takes its place.
    conversations.update_conversation(first, archived=True)
    second = await workers.start_role(project, LEAD_IDENTITY_UUID)
    assert second is not None and second != first
    assert _coordinator(factory, project_id) == second
    restarted = conversations.get_conversation(second)
    assert restarted is not None and not restarted.archived


async def test_a_board_role_start_replacing_its_live_session_starts_a_new_one(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A session that never ran the turn it was sent is set aside for a new one."""
    client = client_for("factory")
    app, project_id, _host = await _placed_board(client, db_uri, monkeypatch)
    factory = app.state.factory
    conversations = SqlAlchemyConversationStore(db_uri)
    project = factory.project(project_id)
    assert project is not None
    workers = TicketWorkers(app, factory)
    first = _coordinator(factory, project_id)
    assert first is not None

    second = await workers.start_role(project, LEAD_IDENTITY_UUID, replacing=first)
    assert second is not None and second != first
    assert _coordinator(factory, project_id) == second
    replaced = conversations.get_conversation(first)
    assert replaced is not None and replaced.archived


def _lead_tools(client: Any, db_uri: str, project_id: str) -> dict[str, str]:
    """Headers of the board's Lead calling the server's tools as its own runner."""
    import uuid

    from omnigent.runner.identity import (
        ORCHESTRATION_SOURCE_HEADER,
        RUNNER_TUNNEL_TOKEN_HEADER,
        token_bound_runner_id,
    )
    from omnigent.server.auth import LEVEL_OWNER
    from omnigent.stores.permission_store.sqlalchemy_store import SqlAlchemyPermissionStore
    from tests.server.test_factory_tools import _with_tools

    _with_tools(client, db_uri)
    lead = _coordinator(client._transport.app.state.factory, project_id)
    assert lead is not None
    token = f"runner-{uuid.uuid4().hex}"
    SqlAlchemyConversationStore(db_uri).replace_runner_id(lead, token_bound_runner_id(token))
    SqlAlchemyPermissionStore(db_uri).grant(ALICE, lead, LEVEL_OWNER)
    return {
        "X-Forwarded-Email": ALICE,
        ORCHESTRATION_SOURCE_HEADER: lead,
        RUNNER_TUNNEL_TOKEN_HEADER: token,
    }


#: What the Lead's role start says when no connected host can run the role.
_NO_HOST_REFUSAL = "None of the owner's connected hosts can run this role now"


async def test_a_role_the_lead_starts_is_placed_on_a_connected_host_or_refused_without_one(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tests.server.test_factory_tools import _call

    client = client_for("factory")
    app, project_id, role_id, _turns = await _board(client, db_uri, agent=True)
    lead = _lead_tools(client, db_uri, project_id)

    failed, said = await _call(client, lead, "identity_session", identity_id=role_id)
    assert failed and _NO_HOST_REFUSAL in said, said

    host = _online_host(app, monkeypatch)
    failed, started = await _call(client, lead, "identity_session", identity_id=role_id)
    assert not failed, started
    placed = SqlAlchemyConversationStore(db_uri).get_conversation(started["session_id"])
    assert placed is not None and placed.host_id == host


async def test_a_role_with_its_own_host_or_a_running_session_is_never_refused_for_no_host(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnigent.factory.agent_worker_harness import WORKER_HARNESS_KEY
    from omnigent.harness_plugins import CODEX_NATIVE_CODING_AGENT
    from tests.server.test_factory_tools import _call

    client = client_for("factory")
    app, project_id, role_id, _turns = await _board(client, db_uri, agent=True)
    harness = CODEX_NATIVE_CODING_AGENT.harness
    projects = SqlAlchemyProjectStore(db_uri)
    board = projects.get(project_id, user_id=ALICE)
    assert board is not None
    block = dict(board.config["omni_agent"])
    projects.update(
        project_id,
        user_id=ALICE,
        config={**board.config, "omni_agent": {**block, WORKER_HARNESS_KEY: harness}},
    )
    lead = _lead_tools(client, db_uri, project_id)
    host = _online_host(app, monkeypatch)
    failed, started = await _call(client, lead, "identity_session", identity_id=role_id)
    assert not failed, started

    # The host no longer reports the role's harness usable: its running session is still
    # joined, not refused, since joining it starts nothing.
    app.state.host_store.update_harness_readiness(host, {harness: False})
    failed, joined = await _call(client, lead, "identity_session", identity_id=role_id)
    assert not failed, joined
    assert joined["session_id"] == started["session_id"]

    # A role that names its own host is left to its own start, as it always was, with no
    # such refusal up front.
    SqlAlchemyConversationStore(db_uri).update_conversation(started["session_id"], archived=True)
    identities = SqlAlchemyProjectIdentityStore(db_uri)
    role = identities.get_identity(project_id, role_id)
    assert role is not None
    identities.update_identity(
        project_id,
        role_id,
        actor_user_id=ALICE,
        session_overrides={**role.session_overrides, "host_id": host},
    )
    _failed, said = await _call(client, lead, "identity_session", identity_id=role_id)
    assert _NO_HOST_REFUSAL not in str(said), said


async def test_a_ticket_assigned_while_no_server_listened_gets_its_worker_after_boot(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnigent.factory import ticket_workers as ticket_workers_module

    monkeypatch.setattr(ticket_workers_module, "BOOT_SWEEP_DELAY_SECONDS", 0.0)
    client = client_for("factory")
    app, project_id, role_id, turns = await _board(client, db_uri, agent=True)
    factory = app.state.factory
    assigned = [{"key": "assignee", "value": role_id}]
    # Filed while no one listened, as when the last server stopped before its start ran.
    lost = tickets.create_ticket(
        factory, _caller(app, project_id), title="Renew the cert", labels=assigned
    )
    unassigned = tickets.create_ticket(factory, _caller(app, project_id), title="Book the room")
    project = factory.project(project_id)
    assert open_ticket_worker(factory, project, lost["id"], role_id) is None

    async def none_owned(project_ids: Any) -> set[str]:
        return set()

    elsewhere = TicketWorkers(app, factory)
    elsewhere.start(owned_projects=none_owned)
    assert elsewhere._boot_task is not None
    await elsewhere._boot_task
    await elsewhere.stop()
    # Another replica owns the project, so it's left to that one.
    assert open_ticket_worker(factory, project, lost["id"], role_id) is None

    workers = TicketWorkers(app, factory)
    workers.start()
    try:
        assert workers._boot_task is not None
        await workers._boot_task
        await _settled(workers)
        worker = open_ticket_worker(factory, project, lost["id"], role_id)
        assert worker is not None
        assert [session for session, _ in turns.sent if session == worker.id]
        assert factory.tickets.ticket_sessions(project_id, unassigned["id"]).items == []
    finally:
        await workers.stop()
