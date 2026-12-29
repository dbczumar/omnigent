"""On an Omni Agent's board, ticket events wake the session they're for at once.

A new ticket wakes the coordinator (the router), another session's comment wakes the
ticket's worker, and a finished ticket wakes the coordinator. On other boards an agent's
events still wait for the router's background digest.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from dataclasses import replace

import pytest

from omnigent.entities import Project
from omnigent.factory import notifications, tickets
from omnigent.factory.assignees import ASSIGNEE_LABEL, identity_assignee
from omnigent.factory.identity_store import LEAD_IDENTITY_UUID
from omnigent.factory.notifications import FactoryNotifications
from omnigent.factory.project_settings import factory_settings
from omnigent.factory.responder import ASSIGNEE
from omnigent.factory.stages import project_stages
from omnigent.factory.ticket_store import (
    NOTIFICATION_DIGEST_PENDING,
    NOTIFICATION_PENDING,
    NOTIFICATION_QUEUED,
    NOTIFICATION_SKIPPED,
    TicketEvent,
)
from omnigent.omni_agents.wakes import coordinator_wake, wakes_now
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.factory.test_notifications import OWNER, _Board, _written

pytestmark = pytest.mark.asyncio


@pytest.fixture
def board(db_uri: str) -> Iterator[_Board]:
    board = _Board(db_uri)
    try:
        yield board
    finally:
        board.factory.close()


def _agent_board(board: _Board) -> Project:
    """An Omni Agent's project with Factory on, stored as agent creation stores it."""
    project_id = uuid.uuid4().hex
    SqlAlchemyProjectStore(board.db_uri).create(
        project_id, f"Agent {project_id}", OWNER, config={"omni_agent": {"v": 1}}
    )
    project = board.factory.settings.update(
        project_id, actor_user_id=OWNER, changes={"enabled": True}
    )
    assert project is not None
    return project


def _end_stage(project: Project) -> str:
    return next(
        stage.id
        for stage in project_stages(factory_settings(project.config)).stages
        if stage.is_complete
    )


def _assigned(board: _Board, project: Project) -> tuple[str, str, str]:
    """A ticket assigned to a running worker role: (ticket, worker session, router session)."""
    router = board.lead(project)
    worker_role = board.role(project, "Engineer")
    ticket = board.ticket(project)
    tickets.update_ticket(
        board.factory,
        board.person(project),
        ticket,
        add_labels=[{"key": ASSIGNEE_LABEL, "value": identity_assignee(worker_role.id)}],
    )
    assert worker_role.active_session_id is not None
    # Start from a settled ticket, as board.ticket does for its creation.
    for event in board.factory.tickets.list_events(project.id, ticket, limit=100).items:
        if event.notification_state == NOTIFICATION_PENDING:
            board.factory.tickets.set_notification_state(
                event, NOTIFICATION_QUEUED, expected=NOTIFICATION_PENDING
            )
    board.sent.turns.clear()
    return ticket, worker_role.active_session_id, router


async def test_an_agent_filed_ticket_wakes_the_coordinator_at_once(board: _Board) -> None:
    project = _agent_board(board)
    router = board.lead(project)
    front_desk = board.session(project)
    changes = _written(
        lambda: tickets.create_ticket(
            board.factory, board.agent(project, front_desk), title="Ship the retry"
        )
    )
    await board.worker.after_write(changes)
    assert board.sent.to() == [router]
    assert "Ship the retry" in board.sent.turns[0].text


async def test_on_other_boards_an_agent_filed_ticket_still_waits(board: _Board) -> None:
    project = board.project()
    board.lead(project)
    front_desk = board.session(project)
    changes = _written(
        lambda: tickets.create_ticket(
            board.factory, board.agent(project, front_desk), title="Ship the retry"
        )
    )
    await board.worker.after_write(changes)
    assert board.sent.to() == []
    [created] = [event for event in changes[0].events if event.kind == "created"]
    stored = board.factory.tickets.notification_event(created)
    assert stored is not None and stored.notification_state == NOTIFICATION_DIGEST_PENDING


async def test_the_coordinators_own_ticket_does_not_wake_it(board: _Board) -> None:
    project = _agent_board(board)
    router = board.lead(project)
    changes = _written(
        lambda: tickets.create_ticket(board.factory, board.agent(project, router), title="Mine")
    )
    await board.worker.after_write(changes)
    assert board.sent.to() == []


async def test_another_sessions_comment_wakes_the_tickets_worker(board: _Board) -> None:
    project = _agent_board(board)
    ticket, worker, router = _assigned(board, project)
    front_desk = board.session(project)
    changes = _written(
        lambda: board.comment(project, ticket, "Scope change: also cover refunds", front_desk)
    )
    await board.worker.after_write(changes)
    assert board.sent.to() == [worker]
    turn = board.sent.turns[0].text
    assert f"Session `{front_desk}` commented on ticket `{ticket}`. {ASSIGNEE}" in turn
    assert "also cover refunds" in turn
    # The router isn't woken for it later either.
    await board.worker.run_pass()
    assert router not in board.sent.to()


async def test_the_coordinators_comment_wakes_the_worker(board: _Board) -> None:
    project = _agent_board(board)
    ticket, worker, router = _assigned(board, project)
    await board.worker.after_write(
        _written(lambda: board.comment(project, ticket, "Unblocked: use the new key", router))
    )
    assert board.sent.to() == [worker]


async def test_the_workers_own_comment_wakes_no_one(board: _Board) -> None:
    project = _agent_board(board)
    ticket, worker, _ = _assigned(board, project)
    await board.worker.after_write(
        _written(lambda: board.comment(project, ticket, "Tests pass locally", worker))
    )
    assert board.sent.to() == []
    assert board.states(project, ticket)[-1] == NOTIFICATION_SKIPPED


async def test_on_other_boards_an_agents_comment_stays_routine(board: _Board) -> None:
    project = board.project()
    ticket, _, _ = _assigned(board, project)
    front_desk = board.session(project)
    await board.worker.after_write(
        _written(lambda: board.comment(project, ticket, "Scope change", front_desk))
    )
    assert board.sent.to() == []


async def test_a_comment_mentioning_the_coordinator_still_goes_to_it(board: _Board) -> None:
    project = _agent_board(board)
    ticket, worker, _ = _assigned(board, project)
    lead = board.factory.identities.get_identity(project.id, LEAD_IDENTITY_UUID)
    assert lead is not None
    front_desk = board.session(project)
    await board.worker.after_write(
        _written(
            lambda: board.comment(project, ticket, f"@{lead.name} please re-triage", front_desk)
        )
    )
    assert worker not in board.sent.to()


async def test_an_agents_mention_of_another_role_still_reaches_that_role(board: _Board) -> None:
    board.worker = FactoryNotifications(
        board.factory,
        board.sent,
        batch_writes_enabled=lambda: True,
        agent_role_mentions_enabled=lambda: True,
    )
    project = _agent_board(board)
    ticket, worker, _ = _assigned(board, project)
    designer = board.role(project, "Designer")
    front_desk = board.session(project)
    await board.worker.after_write(
        _written(lambda: board.comment(project, ticket, "@Designer please look", front_desk))
    )
    await board.worker.run_pass()
    sent = board.sent.to()
    assert designer.active_session_id in sent
    assert worker not in sent


async def test_comment_wakes_share_the_tickets_relay_budget(
    board: _Board, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(notifications, "RELAY_LIMIT", 2)
    project = _agent_board(board)
    ticket, worker, _ = _assigned(board, project)
    front_desk = board.session(project)
    for text in ("First scope change", "Second scope change", "Third scope change"):
        await board.worker.after_write(
            _written(lambda text=text: board.comment(project, ticket, text, front_desk))
        )
    texts = [turn.text for turn in board.sent.turns if turn.session_id == worker]
    assert len(texts) == 2
    assert "Third scope change" not in "".join(texts)


async def test_a_finished_ticket_wakes_the_coordinator_at_once(board: _Board) -> None:
    project = _agent_board(board)
    ticket, worker, router = _assigned(board, project)
    changes = _written(
        lambda: tickets.update_ticket(
            board.factory, board.agent(project, worker), ticket, stage_id=_end_stage(project)
        )
    )
    await board.worker.after_write(changes)
    assert board.sent.to() == [router]


async def test_on_other_boards_a_finished_ticket_waits_for_the_digest(board: _Board) -> None:
    project = board.project()
    ticket, worker, _ = _assigned(board, project)
    changes = _written(
        lambda: tickets.update_ticket(
            board.factory, board.agent(project, worker), ticket, stage_id=_end_stage(project)
        )
    )
    await board.worker.after_write(changes)
    assert board.sent.to() == []


async def test_coordinator_wakes_say_how_urgent_they_are(board: _Board) -> None:
    agents = _agent_board(board)
    other = board.project()
    settings = factory_settings(agents.config)
    ticket = board.ticket(agents)
    stages = project_stages(settings).stages
    active = next(stage.id for stage in stages if not stage.is_complete)
    events = {
        event.kind: event for event in board.factory.tickets.list_events(agents.id, ticket).items
    }
    created = events["created"]
    assert coordinator_wake(agents, created, settings) == "urgent"
    assert coordinator_wake(other, created, factory_settings(other.config)) is None

    def move(stage_id: str) -> TicketEvent:
        return replace(created, kind="updated", payload={"changes": {"stage_id": stage_id}})

    assert coordinator_wake(agents, move(_end_stage(agents)), settings) == "routine"
    assert coordinator_wake(agents, move(active), settings) is None
    assert wakes_now("urgent") and wakes_now("routine") and not wakes_now(None)
