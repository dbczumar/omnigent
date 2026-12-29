"""A ticket's ``waiting`` label names what it waits on, in a form a watch can end."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from omnigent.errors import OmnigentError
from omnigent.factory import tickets
from omnigent.factory.stall import check_wait_value, parse_wait, wait_ticket_number
from tests.factory.test_notifications import _Board


@pytest.mark.parametrize(
    "value",
    [
        "2030-01-01T10:00:00+00:00",
        "2030-01-01T10:00Z Check the schema",
        "2030-01-01T10:00:00-05:00   Ask the vendor",
        "question",
        "budget",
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
