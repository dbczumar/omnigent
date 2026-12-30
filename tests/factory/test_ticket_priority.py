"""A ticket's priority orders the work, reaches its worker and shortens its stall check.

Priority is stored on the ticket (none, Urgent, High, Medium, Low). Any filer may set it,
changing it is a Manager's call and anyone who edits may raise it to Urgent. A stage lists
by it, the router's digest leads with Urgent work, a change wakes the ticket's worker, and
an Urgent ticket that goes quiet is checked after 10 minutes and goes to the router on its
first stall.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from omnigent.errors import ErrorCode, OmnigentError
from omnigent.factory import ticket_store, tickets
from omnigent.factory.access import FactoryCaller
from omnigent.factory.identity_store import LEAD_IDENTITY_UUID
from omnigent.factory.priority import (
    PRIORITY_HIGH,
    PRIORITY_LOW,
    priority_level,
    priority_pace,
)
from omnigent.factory.responder import ticket_batch_turn
from omnigent.factory.ticket_workers import kickoff_text, reopen_text
from omnigent.server.auth import LEVEL_EDIT, LEVEL_MANAGE
from tests.factory._beta_helpers import FakeClock
from tests.factory.test_agent_board_wakes import _agent_board, _assigned
from tests.factory.test_board_scan import _ticket, _turns_to, _worker
from tests.factory.test_notifications import EDITOR, OWNER, _Board, _written


@pytest.fixture
def board(db_uri: str) -> Iterator[_Board]:
    board = _Board(db_uri)
    try:
        yield board
    finally:
        board.factory.close()


@pytest.fixture
def scan_board(db_uri: str, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[_Board, FakeClock]]:
    clock = FakeClock()
    monkeypatch.setattr(ticket_store, "now_epoch", lambda: int(clock()))
    board = _Board(db_uri)
    board.worker = _worker(board, clock)
    try:
        yield board, clock
    finally:
        board.factory.close()


@pytest.mark.parametrize(
    ("level", "start", "to", "allowed"),
    [
        (LEVEL_EDIT, "low", "urgent", True),
        (LEVEL_EDIT, None, "urgent", True),
        (LEVEL_EDIT, "urgent", "low", False),
        (LEVEL_EDIT, None, "high", False),
        (LEVEL_EDIT, "high", "none", False),
        (LEVEL_EDIT, "high", "high", True),
        (LEVEL_MANAGE, "urgent", "low", True),
        (LEVEL_MANAGE, "low", "none", True),
    ],
)
def test_who_may_change_a_priority(board: _Board, level, start, to, allowed) -> None:
    """Filing sets any level; changing needs Manager unless raising to Urgent."""
    project = board.project()
    editor = FactoryCaller(EDITOR if level == LEVEL_EDIT else OWNER, project, level)
    filed = tickets.create_ticket(board.factory, editor, title="Fix the login", priority=start)
    assert filed["priority"] == priority_level(start or "none")
    if allowed:
        updated = tickets.update_ticket(board.factory, editor, filed["id"], priority=to)
        assert updated["priority"] == priority_level(to)
    else:
        with pytest.raises(OmnigentError) as refused:
            tickets.update_ticket(board.factory, editor, filed["id"], priority=to)
        assert refused.value.code == ErrorCode.FORBIDDEN
    read = tickets.get_ticket(board.factory, board.person(project), filed["id"])
    assert read["priority"] == priority_level(to if allowed else start or "none")


@pytest.mark.parametrize("value", ["", "critical", 5, -1, True])
def test_an_unknown_priority_is_refused(board: _Board, value) -> None:
    """Only the named levels (or their numbers) are priorities."""
    project = board.project()
    with pytest.raises(OmnigentError) as refused:
        tickets.create_ticket(board.factory, board.person(project), title="X", priority=value)
    assert refused.value.code == ErrorCode.INVALID_INPUT


def test_a_change_is_recorded_once_with_what_it_replaced(board: _Board) -> None:
    """The update event carries the new and previous level, and its summary names it."""
    project = board.project()
    filed = tickets.create_ticket(board.factory, board.person(project), title="X", priority="low")
    tickets.update_ticket(board.factory, board.person(project), filed["id"], priority="LOW")
    tickets.update_ticket(board.factory, board.person(project), filed["id"], priority="high")
    events = board.factory.tickets.list_events(project.id, filed["id"], limit=10).items
    updated = [event for event in events if event.kind == "updated"]
    assert [event.payload["changes"] for event in updated] == [
        {"priority": {"before": PRIORITY_LOW, "after": PRIORITY_HIGH}}
    ]
    assert updated[0].payload["previous_priority"] == "low"
    created = next(event for event in events if event.kind == "created")
    assert created.payload["priority"] == PRIORITY_LOW
    view = tickets.get_ticket(board.factory, board.person(project), filed["id"])
    assert view["latest_update"] == "Priority: High"


def test_a_stage_lists_in_the_order_work_is_taken_across_pages(
    board: _Board, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Urgent, High, Medium, Low, then none, each newest first, through cursor pages."""
    project = board.project()
    # Each filed a second apart, so newest-first within a level is defined.
    now = [1_800_000_000]
    monkeypatch.setattr(ticket_store, "now_epoch", lambda: now[0])
    filed = {}
    for title, priority in [
        ("none-old", None),
        ("low", "low"),
        ("urgent-old", "urgent"),
        ("medium", "medium"),
        ("none-new", None),
        ("high", "high"),
        ("urgent-new", "urgent"),
    ]:
        now[0] += 1
        filed[title] = tickets.create_ticket(
            board.factory, board.person(project), title=title, priority=priority
        )
    stage = filed["low"]["stage_id"]
    seen: list[str] = []
    after = None
    while True:
        page = tickets.list_tickets(
            board.factory,
            board.person(project),
            stage_id=stage,
            order="priority",
            limit=2,
            after=after,
        )
        seen += [ticket["title"] for ticket in page["data"]]
        after = page["next_cursor"]
        if after is None:
            break
    assert seen == ["urgent-new", "urgent-old", "high", "medium", "low", "none-new", "none-old"]
    for bad in ({}, {"stage_id": stage, "owner": OWNER}):
        with pytest.raises(OmnigentError) as refused:
            tickets.list_tickets(board.factory, board.person(project), order="priority", **bad)
        assert refused.value.code == ErrorCode.INVALID_INPUT


def test_the_digest_leads_with_urgent_work_filed_after_low(board: _Board) -> None:
    """A router's digest lists tickets by priority, not by filing order."""
    project = board.project()
    low = tickets.create_ticket(board.factory, board.person(project), title="Tidy", priority="low")
    plain = tickets.create_ticket(board.factory, board.person(project), title="Plain")
    urgent = tickets.create_ticket(
        board.factory, board.person(project), title="Outage", priority="urgent"
    )
    events = [
        next(
            event
            for event in board.factory.tickets.list_events(project.id, ticket["id"]).items
            if event.kind == "created"
        )
        for ticket in (low, plain, urgent)
    ]
    text = ticket_batch_turn(events)
    positions = [text.index(f"Ticket `{ticket['id']}`") for ticket in (urgent, low, plain)]
    assert positions == sorted(positions)
    assert "priority: Urgent" in text and "priority: Low" in text


def test_worker_startup_and_reopen_texts_carry_the_priority() -> None:
    """A worker starts with its ticket's level and pace; no priority adds nothing."""
    urgent = kickoff_text(7, "Outage", priority=1)
    assert "Priority: Urgent. " + priority_pace(1) in urgent
    assert "never skip" in urgent
    assert "Priority" not in kickoff_text(7, "Outage")
    assert "Priority: Low." in reopen_text(7, 4)
    assert reopen_text(7) == (
        "T-7 was reopened. Read its latest comments with ticket_get and continue."
    )


@pytest.mark.asyncio
async def test_raising_a_running_tickets_priority_wakes_its_worker(board: _Board) -> None:
    """A priority change reaches the worker at once with the new level and its pace."""
    project = _agent_board(board)
    ticket, worker, router = _assigned(board, project)
    board.share(project, EDITOR, LEVEL_EDIT)
    editor = FactoryCaller(EDITOR, project, LEVEL_EDIT)
    changes = _written(
        lambda: tickets.update_ticket(board.factory, editor, ticket, priority="urgent")
    )
    await board.worker.after_write(changes)
    # Urgent on an agent's board: the coordinator hears of it at once too.
    assert set(board.sent.to()) == {worker, router}
    turn = next(turn.text for turn in board.sent.turns if turn.session_id == worker)
    assert "changed priority from none to Urgent" in turn
    assert "Priority: Urgent\n\n" in turn
    assert priority_pace(1) in turn

    # With other edits, such as a reassignment, the change keeps their path.
    board.sent.turns.clear()
    changes = _written(
        lambda: tickets.update_ticket(
            board.factory,
            board.person(project),
            ticket,
            priority="low",
            add_labels=[{"key": "team", "value": "payments"}],
        )
    )
    await board.worker.after_write(changes)
    assert not any("changed priority" in turn.text for turn in board.sent.turns)

    # The worker's own change doesn't echo back to it.
    board.sent.turns.clear()
    changes = _written(
        lambda: tickets.update_ticket(
            board.factory, board.agent(project, worker), ticket, priority="high"
        )
    )
    await board.worker.after_write(changes)
    assert worker not in board.sent.to()


@pytest.mark.asyncio
async def test_the_workers_comment_turn_names_the_priority(board: _Board) -> None:
    """Requests between agents carry the ticket's level."""
    project = _agent_board(board)
    ticket, worker, _router = _assigned(board, project)
    tickets.update_ticket(board.factory, board.person(project), ticket, priority="high")
    await board.worker.run_pass()
    board.sent.turns.clear()
    front_desk = board.session(project)
    changes = _written(lambda: board.comment(project, ticket, "Also cover refunds", front_desk))
    await board.worker.after_write(changes)
    [turn] = [turn for turn in board.sent.turns if turn.session_id == worker]
    assert "\n\nPriority: High\n\n" in turn.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("priority", "quiet_seconds", "to_router"),
    [("urgent", 601, 1), ("urgent", 540, 0), ("medium", 660, 0), ("low", 1801, 0)],
)
async def test_an_urgent_ticket_that_stops_moving_is_flagged_after_ten_minutes(
    scan_board, priority, quiet_seconds, to_router
) -> None:
    """Urgent work is checked at 10 minutes and its first stall goes to the router."""
    board, clock = scan_board
    project = board.project()
    lead = board.lead(project)
    role = board.role(project, "Engineer")
    ticket = _ticket(board, project, role, priority=priority)
    clock.now += quiet_seconds
    await board.worker._board_scan.maybe_scan(leased=False)
    await board.worker.run_pass()
    flagged = _turns_to(board, lead, "Urgent work comes to you on its first stall")
    assert len(flagged) == to_router
    if to_router:
        assert ticket["title"] in flagged[0].text
        # Escalated straight to the router, not reminded first.
        assert _turns_to(board, role.active_session_id, "stalled") == []
    elif priority == "low":
        # Other levels keep the normal threshold and remind the assignee first.
        assert len(_turns_to(board, role.active_session_id, "stalled")) == 1


@pytest.mark.asyncio
async def test_an_urgent_stall_on_the_routers_own_ticket_reaches_it_once(scan_board) -> None:
    """With the router as the assignee, an Urgent stall still reaches it once."""
    board, clock = scan_board
    project = board.project()
    lead = board.lead(project)
    router = board.factory.identities.get_identity(project.id, LEAD_IDENTITY_UUID)
    _ticket(board, project, router, priority="urgent")
    clock.now += 601
    await board.worker._board_scan.maybe_scan(leased=False)
    await board.worker.run_pass()
    assert len(_turns_to(board, lead, "stalled")) == 1
