"""On an Omni Agent's board, ticket events wake the session they're for at once.

A new ticket, a question for the coordinator (the router), a needs-human raise, a finished
ticket's final update and anything on an Urgent ticket wake it at once; another session's
comment wakes the ticket's worker. Routine news, such as a label or stage move, a hand-off or
a finished ticket's stage move, reaches the coordinator in one digest at most every ten
minutes. On other boards an agent's events still wait for the router's background digest.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from dataclasses import replace

import pytest

from omnigent.entities import Project
from omnigent.factory import notifications, ticket_store, tickets
from omnigent.factory.assignees import ASSIGNEE_LABEL, identity_assignee
from omnigent.factory.identity_store import LEAD_IDENTITY_UUID
from omnigent.factory.notifications import FactoryNotifications
from omnigent.factory.priority import PRIORITY_HIGH, PRIORITY_NONE, PRIORITY_URGENT
from omnigent.factory.project_settings import factory_settings
from omnigent.factory.responder import ASSIGNEE
from omnigent.factory.runtime import TicketActivityChange
from omnigent.factory.stages import project_stages
from omnigent.factory.stall import WAITING_LABEL
from omnigent.factory.ticket_store import (
    NOTIFICATION_DIGEST_PENDING,
    NOTIFICATION_PENDING,
    NOTIFICATION_QUEUED,
    NOTIFICATION_SKIPPED,
    TicketEvent,
)
from omnigent.omni_agents.wakes import coordinator_wake, is_urgent_ticket, wakes_now
from omnigent.stores.conversation_store.activity_error import LATEST_ACTIVITY_ERROR_LABEL_KEY
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.factory.test_notifications import OWNER, _Board, _written

pytestmark = pytest.mark.asyncio


#: A start well inside a digest window, so a test's events share one.
_START = 1_800_000_001


@pytest.fixture
def clock(board: _Board, monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """One clock for the store's timestamps and the worker's, which a test moves."""
    now = [_START]
    monkeypatch.setattr(ticket_store, "now_epoch", lambda: now[0])
    monkeypatch.setattr(board.worker, "_clock", lambda: now[0])
    return now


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


#: A final update long enough to pass the final-update check.
_FINAL_UPDATE = (
    "Shipped the retry for failed uploads. Uploads that fail now retry three times with "
    "backoff before showing an error, so short outages no longer lose work. One caveat: very "
    "large files still fail on the first timeout. The tests are in the linked pull request."
)


async def test_a_finished_ticket_wakes_the_coordinator_at_once_with_its_final_update(
    board: _Board, clock: list[int]
) -> None:
    project = _agent_board(board)
    ticket, worker, router = _assigned(board, project)
    changes = _written(
        lambda: tickets.update_ticket(
            board.factory,
            board.agent(project, worker),
            ticket,
            stage_id=_end_stage(project),
            comment=_FINAL_UPDATE,
            final=True,
        )
    )
    await board.worker.after_write(changes)
    assert board.sent.to() == [router]
    [turn] = board.sent.turns
    assert "Shipped the retry" in turn.text
    # The move written with it joins the same turn rather than waiting for the digest.
    assert "→ Done" in turn.text
    board.sent.turns.clear()
    clock[0] += notifications.BACKGROUND_DIGEST_SECONDS
    await board.worker.run_pass()
    await board.worker.run_pass()
    assert [turn for turn in board.sent.turns if turn.session_id == router] == []


async def test_a_finish_the_outbox_pass_picks_up_wakes_the_coordinator_in_that_pass(
    board: _Board, clock: list[int]
) -> None:
    project = _agent_board(board)
    ticket, worker, router = _assigned(board, project)
    # No push: the outbox pass reads the events first, as when it wins the race to them.
    _written(
        lambda: tickets.update_ticket(
            board.factory,
            board.agent(project, worker),
            ticket,
            stage_id=_end_stage(project),
            comment=_FINAL_UPDATE,
            final=True,
        )
    )
    await board.worker.run_pass()
    assert board.sent.to() == [router]
    [turn] = board.sent.turns
    assert "Shipped the retry" in turn.text


async def test_routine_events_within_ten_minutes_arrive_as_one_digest_turn(
    board: _Board, clock: list[int]
) -> None:
    project = _agent_board(board)
    first, worker, router = _assigned(board, project)
    second, third = board.ticket(project), board.ticket(project)
    reviewer = board.role(project, "Reviewer")
    agent = board.agent(project, worker)
    for step, ticket in zip((0, 120, 240), (first, second, third), strict=True):
        clock[0] += step
        await board.worker.after_write(
            _written(
                lambda ticket=ticket: tickets.update_ticket(
                    board.factory,
                    agent,
                    ticket,
                    add_labels=[{"key": ASSIGNEE_LABEL, "value": identity_assignee(reviewer.id)}],
                )
            )
        )
        await board.worker.run_pass()
    assert router not in board.sent.to()
    clock[0] += notifications.BACKGROUND_DIGEST_SECONDS
    await board.worker.run_pass()
    await board.worker.run_pass()
    [digest] = [turn for turn in board.sent.turns if turn.session_id == router]
    assert all(ticket in digest.text for ticket in (first, second, third))


async def test_stage_moves_into_an_end_stage_within_ten_minutes_arrive_as_one_digest_turn(
    board: _Board, clock: list[int]
) -> None:
    project = _agent_board(board)
    first, worker, router = _assigned(board, project)
    second, third = board.ticket(project), board.ticket(project)
    agent = board.agent(project, worker)
    for step, ticket in zip((0, 120, 240), (first, second, third), strict=True):
        clock[0] += step
        await board.worker.after_write(
            _written(
                lambda ticket=ticket: tickets.update_ticket(
                    board.factory, agent, ticket, stage_id=_end_stage(project)
                )
            )
        )
        await board.worker.run_pass()
    assert router not in board.sent.to()
    clock[0] += notifications.BACKGROUND_DIGEST_SECONDS
    await board.worker.run_pass()
    await board.worker.run_pass()
    [digest] = [turn for turn in board.sent.turns if turn.session_id == router]
    assert all(ticket in digest.text for ticket in (first, second, third))


async def test_reassigning_a_ticket_already_waiting_on_a_person_is_routine(
    board: _Board, clock: list[int]
) -> None:
    project = _agent_board(board)
    ticket, worker, router = _assigned(board, project)
    reviewer = board.role(project, "Reviewer")
    agent = board.agent(project, worker)
    await board.worker.after_write(
        _written(
            lambda: tickets.update_ticket(
                board.factory,
                agent,
                ticket,
                add_labels=[{"key": "needs-human", "value": ""}],
                comment="Which release window should we use?",
            )
        )
    )
    board.sent.turns.clear()
    await board.worker.after_write(
        _written(
            lambda: tickets.update_ticket(
                board.factory,
                agent,
                ticket,
                add_labels=[{"key": ASSIGNEE_LABEL, "value": identity_assignee(reviewer.id)}],
            )
        )
    )
    assert router not in board.sent.to()
    clock[0] += notifications.BACKGROUND_DIGEST_SECONDS
    await board.worker.run_pass()
    await board.worker.run_pass()
    [digest] = [turn for turn in board.sent.turns if turn.session_id == router]
    assert ticket in digest.text


async def test_a_ticket_an_agent_hands_to_the_coordinator_wakes_it_at_once(
    board: _Board, clock: list[int]
) -> None:
    project = _agent_board(board)
    ticket, worker, router = _assigned(board, project)
    await board.worker.after_write(
        _written(
            lambda: tickets.update_ticket(
                board.factory,
                board.agent(project, worker),
                ticket,
                add_labels=[
                    {"key": ASSIGNEE_LABEL, "value": identity_assignee(LEAD_IDENTITY_UUID)}
                ],
            )
        )
    )
    # Nothing else would start it, so it can't wait for the digest.
    assert router in board.sent.to()


async def test_coordinator_wakes_read_who_a_label_edit_assigns(board: _Board) -> None:
    agents = _agent_board(board)
    created = board.factory.tickets.list_events(agents.id, board.ticket(agents)).items[0]

    def assigned(role: str, *, routine: bool = False) -> TicketEvent:
        labels = [{"key": ASSIGNEE_LABEL, "value": identity_assignee(role)}]
        return replace(
            created, kind="updated", payload={"changes": {"labels": labels}}, label_routine=routine
        )

    lead = LEAD_IDENTITY_UUID
    other = uuid.uuid4().hex
    assert coordinator_wake(agents, assigned(lead), coordinator_id=lead) == "urgent"
    assert coordinator_wake(agents, assigned(other), coordinator_id=lead) is None
    # Without the coordinator's id, or for a routine re-write of labels, it stays routine.
    assert coordinator_wake(agents, assigned(lead)) is None
    assert coordinator_wake(agents, assigned(lead, routine=True), coordinator_id=lead) is None


@pytest.mark.parametrize("question", ["mention", "ask"])
async def test_a_question_for_the_coordinator_wakes_it_at_once(
    board: _Board, clock: list[int], question: str
) -> None:
    project = _agent_board(board)
    ticket, worker, router = _assigned(board, project)
    lead = board.factory.identities.get_identity(project.id, LEAD_IDENTITY_UUID)
    assert lead is not None
    agent = board.agent(project, worker)
    if question == "mention":
        act = lambda: board.comment(  # noqa: E731
            project, ticket, f"@{lead.name} which release window?", worker
        )
    else:
        act = lambda: tickets.update_ticket(  # noqa: E731
            board.factory,
            agent,
            ticket,
            add_labels=[{"key": "needs-human", "value": ""}],
            comment="Which release window should we use?",
        )
    await board.worker.after_write(_written(act))
    assert router in board.sent.to()
    assert "release window" in "".join(turn.text for turn in board.sent.turns)


async def test_anything_on_an_urgent_ticket_wakes_the_coordinator_at_once(
    board: _Board, clock: list[int]
) -> None:
    project = _agent_board(board)
    ticket, worker, router = _assigned(board, project)
    tickets.update_ticket(
        board.factory,
        board.person(project),
        ticket,
        add_labels=[{"key": "priority", "value": "Urgent"}],
    )
    await board.worker.run_pass()
    board.sent.turns.clear()
    await board.worker.after_write(
        _written(
            lambda: tickets.update_ticket(
                board.factory, board.agent(project, worker), ticket, stage_id=_end_stage(project)
            )
        )
    )
    assert board.sent.to() == [router]


async def test_raising_a_ticket_to_urgent_priority_wakes_the_coordinator_at_once(
    board: _Board, clock: list[int]
) -> None:
    project = _agent_board(board)
    ticket, _worker, router = _assigned(board, project)
    changes = _written(
        lambda: tickets.update_ticket(
            board.factory, board.person(project), ticket, priority="urgent"
        )
    )
    await board.worker.after_write(changes)
    assert router in board.sent.to()
    assert "Priority: Urgent" in "".join(turn.text for turn in board.sent.turns)


async def test_a_ticket_at_urgent_priority_wakes_the_coordinator_for_later_routine_news(
    board: _Board, clock: list[int]
) -> None:
    project = _agent_board(board)
    ticket, worker, router = _assigned(board, project)
    tickets.update_ticket(board.factory, board.person(project), ticket, priority="urgent")
    await board.worker.run_pass()
    board.sent.turns.clear()
    await board.worker.after_write(
        _written(
            lambda: tickets.update_ticket(
                board.factory, board.agent(project, worker), ticket, stage_id=_end_stage(project)
            )
        )
    )
    assert board.sent.to() == [router]


async def test_urgency_comes_from_the_priority_field_or_the_fallback_label() -> None:
    assert is_urgent_ticket([], PRIORITY_URGENT)
    assert is_urgent_ticket([{"key": "priority", "value": "Medium"}], PRIORITY_URGENT)
    assert not is_urgent_ticket([], PRIORITY_HIGH)
    assert not is_urgent_ticket([], PRIORITY_NONE)
    assert is_urgent_ticket([{"key": "priority", "value": "urgent"}])
    assert not is_urgent_ticket([{"key": "priority", "value": "high"}], PRIORITY_NONE)


async def test_coordinator_wakes_read_the_ticket_priority(board: _Board) -> None:
    agents = _agent_board(board)
    settings = factory_settings(agents.config)
    ticket = board.ticket(agents)
    active = next(stage.id for stage in project_stages(settings).stages if not stage.is_complete)
    created = next(
        event
        for event in board.factory.tickets.list_events(agents.id, ticket).items
        if event.kind == "created"
    )
    moved = replace(created, kind="updated", payload={"changes": {"stage_id": active}})
    assert coordinator_wake(agents, moved, ticket_priority=PRIORITY_NONE) is None
    assert coordinator_wake(agents, moved, ticket_priority=PRIORITY_HIGH) is None
    assert coordinator_wake(agents, moved, ticket_priority=PRIORITY_URGENT) == "urgent"
    assert (
        coordinator_wake(agents, moved, ticket_labels=[], ticket_priority=PRIORITY_URGENT)
        == "urgent"
    )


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
    assert coordinator_wake(agents, created) == "urgent"
    assert coordinator_wake(other, created) is None

    def move(stage_id: str) -> TicketEvent:
        return replace(created, kind="updated", payload={"changes": {"stage_id": stage_id}})

    assert coordinator_wake(agents, move(_end_stage(agents))) is None
    assert coordinator_wake(agents, move(active)) is None
    urgent = [{"key": "priority", "value": "urgent"}]
    assert coordinator_wake(agents, move(active), ticket_labels=urgent) == "urgent"
    assert coordinator_wake(agents, move(active), ticket_labels=[]) is None
    bare = [{"key": "urgent", "value": ""}]
    assert coordinator_wake(agents, move(active), ticket_labels=bare) == "urgent"
    not_urgent = [{"key": "urgent", "value": "no"}, {"key": "priority", "value": "Medium"}]
    assert coordinator_wake(agents, move(active), ticket_labels=not_urgent) is None

    def labeled(raised: bool | None) -> TicketEvent:
        labels = [{"key": "needs-human", "value": ""}]
        return replace(
            created,
            kind="updated",
            payload={"changes": {"labels": labels}},
            needs_human_raised=raised,
        )

    assert coordinator_wake(agents, labeled(True)) == "urgent"
    assert coordinator_wake(agents, labeled(False)) is None
    # An event from a writer that didn't record raises: the label being there counts.
    assert coordinator_wake(agents, labeled(None)) == "urgent"

    def comment(**payload: object) -> TicketEvent:
        return replace(created, kind="comment", payload={"text": "x", **payload})

    assert coordinator_wake(agents, comment()) is None
    assert coordinator_wake(agents, comment(ask=True)) == "urgent"
    assert coordinator_wake(agents, comment(final=True)) == "urgent"
    assert coordinator_wake(agents, comment(), mentions_coordinator=True) == "urgent"
    labels = {"changes": {"labels": [{"key": "needs-human", "value": ""}]}}
    raised = replace(created, kind="updated", payload=labels, needs_human_raised=True)
    assert coordinator_wake(agents, raised) == "urgent"
    assert coordinator_wake(other, raised) is None
    # A label edit that leaves an existing question as it was is routine.
    assert coordinator_wake(agents, replace(raised, needs_human_raised=False)) is None
    assert wakes_now("urgent") and not wakes_now("routine") and not wakes_now(None)


async def test_a_wait_on_a_ticket_clears_when_that_ticket_is_done(board: _Board) -> None:
    project = _agent_board(board)
    blocker, blocker_worker, _ = _assigned(board, project)
    reviewer = board.role(project, "Reviewer")
    assert reviewer.active_session_id is not None
    waiting = board.ticket(project)
    tickets.update_ticket(
        board.factory,
        board.person(project),
        waiting,
        add_labels=[{"key": ASSIGNEE_LABEL, "value": identity_assignee(reviewer.id)}],
    )
    number = board.factory.tickets.get_ticket(project.id, blocker)
    assert number is not None and number.number is not None
    tickets.update_ticket(
        board.factory,
        board.person(project),
        waiting,
        add_labels=[{"key": WAITING_LABEL, "value": f"on T-{number.number}"}],
    )
    board.sent.turns.clear()

    changes = _written(
        lambda: tickets.update_ticket(
            board.factory,
            board.agent(project, blocker_worker),
            blocker,
            stage_id=_end_stage(project),
        )
    )
    await board.worker.after_write(changes)

    stored = board.factory.tickets.get_ticket(project.id, waiting)
    assert stored is not None
    assert WAITING_LABEL not in [label["key"] for label in stored.labels]
    texts = [
        event.payload.get("text")
        for event in board.factory.tickets.list_events(project.id, waiting, limit=100).items
    ]
    assert f"No longer waiting: T-{number.number} is done" in texts
    # The waiting ticket's worker hears about it at once, without a digest.
    assert reviewer.active_session_id in board.sent.to()
    assert any(
        "is no longer waiting" in turn.text
        for turn in board.sent.turns
        if turn.session_id == reviewer.active_session_id
    )


@pytest.mark.asyncio
async def test_a_wait_that_ends_on_a_down_worker_restarts_it_without_a_separate_turn(
    board: _Board,
) -> None:
    project = _agent_board(board)
    blocker, blocker_worker, _ = _assigned(board, project)
    reviewer = board.role(project, "Reviewer")
    assert reviewer.active_session_id is not None
    waiting = board.ticket(project)
    tickets.update_ticket(
        board.factory,
        board.person(project),
        waiting,
        add_labels=[{"key": ASSIGNEE_LABEL, "value": identity_assignee(reviewer.id)}],
    )
    number = board.factory.tickets.get_ticket(project.id, blocker)
    assert number is not None and number.number is not None
    tickets.update_ticket(
        board.factory,
        board.person(project),
        waiting,
        add_labels=[{"key": WAITING_LABEL, "value": f"on T-{number.number}"}],
    )
    # The waiting ticket's worker is down: the failure watch restarts it with the reason.
    board.conversations.set_labels(
        reviewer.active_session_id, {LATEST_ACTIVITY_ERROR_LABEL_KEY: "error"}
    )
    board.sent.turns.clear()

    changes = _written(
        lambda: tickets.update_ticket(
            board.factory,
            board.agent(project, blocker_worker),
            blocker,
            stage_id=_end_stage(project),
        )
    )
    await board.worker.after_write(changes)

    stored = board.factory.tickets.get_ticket(project.id, waiting)
    assert stored is not None
    assert WAITING_LABEL not in [label["key"] for label in stored.labels]
    assert not [turn for turn in board.sent.turns if turn.session_id == reviewer.active_session_id]


async def test_the_coordinator_closing_a_ticket_itself_does_not_wake_it(
    board: _Board, clock: list[int]
) -> None:
    project = _agent_board(board)
    ticket, _worker, router = _assigned(board, project)
    changes = _written(
        lambda: tickets.update_ticket(
            board.factory, board.agent(project, router), ticket, stage_id=_end_stage(project)
        )
    )
    await board.worker.after_write(changes)
    assert router not in board.sent.to()


async def test_a_wake_whose_first_delivery_fails_retries_on_its_backoff(
    board: _Board, clock: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed wake retries after its own backoff; the digest window doesn't hold it back."""
    project = _agent_board(board)
    ticket, worker, router = _assigned(board, project)
    reserve_batch = board.factory.tickets.reserve_notification_batch
    refused = [True]

    def refuse_first(events, **options):
        if refused[0]:
            refused[0] = False
            raise ticket_store.TicketStoreError("batch cannot be reserved")
        return reserve_batch(events, **options)

    monkeypatch.setattr(board.factory.tickets, "reserve_notification_batch", refuse_first)
    changes = _written(
        lambda: tickets.update_ticket(
            board.factory,
            board.agent(project, worker),
            ticket,
            stage_id=_end_stage(project),
            comment=_FINAL_UPDATE,
            final=True,
        )
    )
    await board.worker.after_write(changes)
    assert board.sent.to() == []
    clock[0] += notifications.RETRY_SECONDS
    await board.worker.run_pass()
    await board.worker.run_pass()
    assert board.sent.to() == [router]
    assert "→ Done" in board.sent.turns[0].text


async def _placed_under(
    board: _Board, project: Project, parent_project: Project, placer: str
) -> tuple[dict, dict, list[TicketActivityChange]]:
    """A ticket on *project* placed under a ticket on *parent_project* by *placer*, a session.

    Returns the parent ticket, the child ticket and the writes the placement made. The
    tickets' own creation news is delivered first, so a test sees only the placement's.
    """
    parent = tickets.create_ticket(
        board.factory, board.person(parent_project), title="Ship the release"
    )
    child = tickets.create_ticket(board.factory, board.person(project), title="Deploy the release")
    if parent_project.id != project.id:
        board.factory.settings.update(
            project.id, actor_user_id=OWNER, changes={"board_readers": [parent_project.id]}
        )
    await board.worker.run_pass()
    board.sent.turns.clear()
    placed = _written(
        lambda: tickets.place_child(
            board.factory,
            board.agent(parent_project, placer),
            parent["id"],
            child["id"],
            child_project_id=project.id,
        )
    )
    return parent, child, placed


async def test_a_ticket_placed_under_another_projects_ticket_tells_the_agents_coordinator(
    board: _Board,
) -> None:
    project = _agent_board(board)
    router = board.lead(project)
    requester = board.project()
    parent, child, placed = await _placed_under(board, project, requester, board.lead(requester))
    await board.worker.after_write(placed)
    assert board.sent.to() == [router]
    [turn] = board.sent.turns
    fence_end = turn.text.index("TICKET_EVENT>>>")
    # The ticket's text is data inside the fence; the report duty is trusted text after it.
    assert f"placed under ticket `{parent['id']}`" in turn.text[:fence_end]
    assert "project_lead_report" not in turn.text[:fence_end]
    assert turn.text[fence_end:].count(f"project_lead_report(ticket_id=`{child['id']}`)") == 1


async def test_a_placed_ticket_that_finishes_repeats_its_report_duty_after_the_fence(
    board: _Board,
) -> None:
    project = _agent_board(board)
    router = board.lead(project)
    requester = board.project()
    _, child, placed = await _placed_under(board, project, requester, board.lead(requester))
    await board.worker.after_write(placed)
    board.sent.turns.clear()
    front_desk = board.session(project)
    finished = _written(
        lambda: tickets.update_ticket(
            board.factory,
            board.agent(project, front_desk),
            child["id"],
            stage_id=_end_stage(project),
            comment=_FINAL_UPDATE,
            final=True,
        )
    )
    await board.worker.after_write(finished)
    assert board.sent.to() == [router]
    [turn] = board.sent.turns
    fence_end = turn.text.index("TICKET_EVENT>>>")
    assert "→ Done" in turn.text[:fence_end]
    assert "project_lead_report" not in turn.text[:fence_end]
    assert turn.text[fence_end:].count(f"project_lead_report(ticket_id=`{child['id']}`)") == 1
    assert "with the finished stage" in turn.text[fence_end:]


async def test_a_finish_of_a_ticket_not_placed_under_another_project_carries_no_report_duty(
    board: _Board,
) -> None:
    project = _agent_board(board)
    ticket, worker, router = _assigned(board, project)
    finished = _written(
        lambda: tickets.update_ticket(
            board.factory,
            board.agent(project, worker),
            ticket,
            stage_id=_end_stage(project),
            comment=_FINAL_UPDATE,
            final=True,
        )
    )
    await board.worker.after_write(finished)
    [turn] = [turn for turn in board.sent.turns if turn.session_id == router]
    assert "Shipped the retry" in turn.text
    assert "project_lead_report" not in turn.text


async def test_a_placement_under_the_same_agent_board_is_skipped_as_routine(
    board: _Board, clock: list[int]
) -> None:
    project = _agent_board(board)
    front_desk = board.session(project)
    _, child, placed = await _placed_under(board, project, project, front_desk)
    await board.worker.after_write(placed)
    clock[0] += notifications.BACKGROUND_DIGEST_SECONDS
    await board.worker.run_pass()
    assert board.sent.to() == []
    assert board.states(project, child["id"], kind="updated") == [NOTIFICATION_SKIPPED]


async def test_a_placement_on_a_plain_board_is_skipped_as_routine(
    board: _Board, clock: list[int]
) -> None:
    project = board.project()
    board.lead(project)
    requester = board.project()
    _, child, placed = await _placed_under(board, project, requester, board.lead(requester))
    await board.worker.after_write(placed)
    clock[0] += notifications.BACKGROUND_DIGEST_SECONDS
    await board.worker.run_pass()
    assert board.sent.to() == []
    assert board.states(project, child["id"], kind="updated") == [NOTIFICATION_SKIPPED]
