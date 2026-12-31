"""A ticket's ``waiting`` label names what it waits on, in a form a watch can end."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from omnigent.errors import OmnigentError
from omnigent.factory import tickets
from omnigent.factory.project_settings import factory_settings
from omnigent.factory.stages import CANCELLED, project_stages
from omnigent.factory.stall import (
    WAITING_LABEL,
    check_wait_value,
    closing_labels,
    held_for_go,
    parse_wait,
    stall_watched,
    untimed_wait_watched,
    wait_ticket_number,
)
from omnigent.factory.waits import release_waits
from tests.factory.test_notifications import _Board


@pytest.mark.parametrize(
    "value",
    [
        "2030-01-01T10:00:00+00:00",
        "2030-01-01T10:00Z Check the schema",
        "2030-01-01T10:00:00-05:00   Ask the vendor",
        "question",
        "budget",
        "go",
        "on T-12",
        "  on T-7  ",
        "on Engineer, which does it",
    ],
    ids=[
        "iso-with-offset",
        "iso-zulu-with-note",
        "iso-offset-with-note",
        "question",
        "budget",
        "go",
        "on-ticket",
        "on-ticket-padded",
        "hand-off",
    ],
)
def test_each_accepted_wait_form_is_stored(value: str) -> None:
    assert check_wait_value(value) == value.strip()


@pytest.mark.parametrize(
    "value",
    [
        "tomorrow Check the schema",
        "queued: Engineer after the current repair",
        "2030-01-01T10:00 no zone given",
        "2030-01-01 Check the schema",
        "on T-x",
        "on Engineer",
        "later",
        "",
    ],
    ids=[
        "free-text",
        "prose-queue",
        "timezone-less",
        "date-only",
        "non-numeric-ticket",
        "bare-on",
        "word",
        "empty",
    ],
)
def test_free_text_waits_are_refused_naming_the_accepted_forms(value: str) -> None:
    with pytest.raises(ValueError) as refused:
        check_wait_value(value)
    message = str(refused.value)
    for form in ("ISO time with a timezone", "question", "budget", "on T-12"):
        assert form in message


def test_a_task_held_until_the_persons_go_is_never_reminded() -> None:
    role = "0" * 31 + "2"
    roles = {role: "Back office"}
    watched = {"open": "Open", "doing": "Doing"}
    assignee = {"key": "assignee", "value": f"identity:{role}"}
    held = [assignee, {"key": "waiting", "value": "go"}]
    question = [assignee, {"key": "waiting", "value": "question"}]
    assert held_for_go(held) and not held_for_go(question)
    # A role's untimed first-stage wait is reminded; one the person holds never is.
    assert stall_watched(question, "open", watched, roles, linked=True, prose_wait_ok=True)
    assert not stall_watched(held, "open", watched, roles, linked=True, prose_wait_ok=True)
    assert untimed_wait_watched(question, "doing", "open", watched, roles)
    assert not untimed_wait_watched(held, "doing", "open", watched, roles)


def test_a_wait_on_a_ticket_names_its_number() -> None:
    assert wait_ticket_number("on T-12") == 12
    assert wait_ticket_number(" on T-3 ") == 3
    assert wait_ticket_number("on T-12 and T-13") is None
    assert wait_ticket_number("2030-01-01T10:00:00+00:00") is None
    assert wait_ticket_number("question") is None


def test_only_a_timed_wait_with_a_zone_has_a_time() -> None:
    timed = [{"key": "waiting", "value": "2030-01-01T10:00:00+00:00 Check the schema"}]
    parsed = parse_wait(timed)
    assert parsed is not None
    assert parsed[1] == datetime(2030, 1, 1, 10, tzinfo=UTC).timestamp()
    assert parsed[2] == "Check the schema"
    for labels in (
        [{"key": "waiting", "value": "question"}],
        [{"key": "waiting", "value": "on T-12"}],
        [{"key": "waiting", "value": "2030-01-01T10:00 no zone"}],
        [{"key": "assignee", "value": "someone"}],
    ):
        assert parse_wait(labels) is None


@pytest.fixture
def board(db_uri: str):
    board = _Board(db_uri)
    try:
        yield board
    finally:
        board.factory.close()


def test_the_ticket_api_refuses_a_free_text_wait(board: _Board) -> None:
    project = board.project()
    ticket = board.ticket(project)
    with pytest.raises(OmnigentError) as refused:
        tickets.update_ticket(
            board.factory,
            board.person(project),
            ticket,
            add_labels=[{"key": "waiting", "value": "tomorrow Check the schema"}],
        )
    assert "question" in str(refused.value) and "on T-12" in str(refused.value)
    stored = board.factory.tickets.get_ticket(project.id, ticket)
    assert stored is not None and not any(label["key"] == "waiting" for label in stored.labels)


def test_the_ticket_api_refuses_a_wait_on_a_missing_or_its_own_ticket(board: _Board) -> None:
    project = board.project()
    ticket = board.ticket(project)
    own = board.factory.tickets.get_ticket(project.id, ticket)
    assert own is not None and own.number is not None
    for value, message in [
        (f"on T-{own.number}", "can't wait on itself"),
        ("on T-999999", "isn't a ticket in this project"),
    ]:
        with pytest.raises(OmnigentError) as refused:
            tickets.update_ticket(
                board.factory,
                board.person(project),
                ticket,
                add_labels=[{"key": "waiting", "value": value}],
            )
        assert message in str(refused.value)


def _stage(board: _Board, project, *, cancelled: bool) -> str:
    stages = project_stages(factory_settings(project.config)).stages
    return next(
        stage.id
        for stage in stages
        if stage.is_complete and (stage.outcome == CANCELLED) == cancelled
    )


def _blocked(board: _Board, project) -> tuple[str, str, int]:
    """A waiting ticket and its blocker: (waiting, blocker, the blocker's number)."""
    blocker = board.ticket(project)
    number = board.factory.tickets.get_ticket(project.id, blocker)
    assert number is not None and number.number is not None
    waiting = board.ticket(project)
    tickets.update_ticket(
        board.factory,
        board.person(project),
        waiting,
        add_labels=[{"key": WAITING_LABEL, "value": f"on T-{number.number}"}],
    )
    return waiting, blocker, number.number


@pytest.mark.parametrize("cancelled", [False, True], ids=["done", "cancelled"])
def test_a_wait_on_a_finished_ticket_is_refused(board: _Board, cancelled: bool) -> None:
    project = board.project()
    blocker = board.ticket(project)
    number = board.factory.tickets.get_ticket(project.id, blocker)
    assert number is not None and number.number is not None
    tickets.update_ticket(
        board.factory,
        board.person(project),
        blocker,
        stage_id=_stage(board, project, cancelled=cancelled),
    )
    waiting = board.ticket(project)
    with pytest.raises(OmnigentError) as refused:
        tickets.update_ticket(
            board.factory,
            board.person(project),
            waiting,
            add_labels=[{"key": WAITING_LABEL, "value": f"on T-{number.number}"}],
        )
    outcome = "was cancelled" if cancelled else "is already done"
    assert f"T-{number.number} {outcome}, so there is nothing to wait on" in str(refused.value)


def test_a_wait_asks_to_try_again_while_ticket_numbers_are_not_ready(
    board: _Board, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = board.project()
    ticket = board.ticket(project)
    own = board.factory.tickets.get_ticket(project.id, ticket)
    assert own is not None and own.number is not None
    monkeypatch.setattr(board.factory.tickets, "ticket_numbers_ready", lambda: False)
    with pytest.raises(OmnigentError) as refused:
        tickets.update_ticket(
            board.factory,
            board.person(project),
            ticket,
            add_labels=[{"key": WAITING_LABEL, "value": "on T-999999"}],
        )
    assert "Try again shortly" in str(refused.value)
    assert "isn't a ticket" not in str(refused.value)


def test_a_wait_ends_when_its_blocker_is_cancelled_or_deleted(board: _Board) -> None:
    project = board.project()
    stages = project_stages(factory_settings(project.config))
    waiting, blocker, number = _blocked(board, project)
    tickets.update_ticket(
        board.factory,
        board.person(project),
        blocker,
        stage_id=_stage(board, project, cancelled=True),
    )
    [(ended, events)] = [
        (ticket, written)
        for ticket, written in release_waits(board.factory, project, stages)
        if ticket.id == waiting
    ]
    texts = [event.payload.get("text") for event in events]
    assert f"No longer waiting: T-{number} was cancelled" in texts
    assert WAITING_LABEL not in [label["key"] for label in ended.labels]

    # A wait on a ticket that is then deleted ends too: there is nothing left to wait on.
    deleted_waiting, deleted, deleted_number = _blocked(board, project)
    assert board.factory.tickets.delete_ticket(project.id, deleted)
    released = {
        ticket.id: events for ticket, events in release_waits(board.factory, project, stages)
    }
    assert deleted_waiting in released
    assert f"No longer waiting: T-{deleted_number} was deleted" in [
        event.payload.get("text") for event in released[deleted_waiting]
    ]


def test_a_closing_ticket_drops_its_wait_and_its_stuck_flag_with_the_flags_question() -> None:
    labels = [
        {"key": "priority", "value": "High"},
        {"key": WAITING_LABEL, "value": "on T-2"},
        {"key": "stuck", "value": "No connected host can run back office"},
        {"key": "needs-human", "value": "Connect a host that can run the back office?"},
    ]
    assert closing_labels(labels) == [{"key": "priority", "value": "High"}]
    # A question the closing edit asks itself is the one it means to keep.
    assert closing_labels(labels, asks=True) == [
        {"key": "priority", "value": "High"},
        {"key": "needs-human", "value": "Connect a host that can run the back office?"},
    ]
    # So is a wait it sets itself, though the flag still goes.
    assert closing_labels(labels, keeps_wait=True) == [
        {"key": "priority", "value": "High"},
        {"key": WAITING_LABEL, "value": "on T-2"},
    ]


def test_a_closing_ticket_keeps_a_question_beside_a_roll_up() -> None:
    # A roll-up asks nothing, so the question beside it is a person's or a worker's own.
    labels = [
        {"key": "stuck", "value": "waiting on Builder's T-1: no connected host"},
        {"key": "stuck-via", "value": "builder:t1"},
        {"key": "needs-human", "value": "Which database should the counter use?"},
    ]
    assert closing_labels(labels) == [
        {"key": "needs-human", "value": "Which database should the counter use?"}
    ]


def test_a_closing_ticket_keeps_a_question_no_stuck_flag_raised() -> None:
    labels = [{"key": "needs-human", "value": "Sign off on the release?"}]
    assert closing_labels(labels) == labels
