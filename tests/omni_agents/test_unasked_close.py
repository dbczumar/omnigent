"""Which words in a person's message name a ticket they asked to close."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from omnigent.omni_agents.unasked_close import asked_about, names_ticket


def _ticket(number: int, title: str) -> Any:
    return SimpleNamespace(number=number, title=title)


@pytest.mark.parametrize(
    ("text", "number", "title"),
    [
        ("Cancel T-48", 48, "Lisbon trip: day-by-day itinerary"),
        ("close t-48 please", 48, "Lisbon trip: day-by-day itinerary"),
        ("close #48", 48, "Lisbon trip: day-by-day itinerary"),
        ("T48 is done, close it", 48, "Lisbon trip: day-by-day itinerary"),
        ("cancel ticket 48", 48, "Lisbon trip: day-by-day itinerary"),
        ("Close the PR-check task", 7, "Check my open PRs each weekday"),
        ("drop the itinerary", 3, "Itinerary"),
        ("Cancel the Lisbon itinerary", 48, "T-11 (3/3) Lisbon trip: day-by-day itinerary"),
        ("Close the dev environment one", 26, "Dev environment"),
    ],
)
def test_a_message_naming_the_ticket_names_it(text: str, number: int, title: str) -> None:
    assert names_ticket(text, _ticket(number, title))


@pytest.mark.parametrize(
    ("text", "number", "title"),
    [
        ("What's on my plate today?", 26, "Dev environment"),
        ("What's on my plate today?", 29, "Outcome confirmed"),
        ("What's on my plate today?", 48, "Lisbon trip: day-by-day itinerary"),
        ("Cancel T-480", 48, "Lisbon trip: day-by-day itinerary"),
        ("Cancel #480", 48, "Lisbon trip: day-by-day itinerary"),
        ("I have 48 things to do", 48, "Lisbon trip: day-by-day itinerary"),
        ("Cancel the task", 9, "Task"),
        ("Close the PR task", 7, "Check my open PRs each weekday"),
    ],
)
def test_a_message_that_doesnt_name_it_doesnt(text: str, number: int, title: str) -> None:
    assert not names_ticket(text, _ticket(number, title))


@pytest.mark.parametrize(
    ("reply", "asked"),
    [
        ("T-12 looks finished. Close it?", True),
        ("Is T-12 still needed?", True),
        ("T-12 and T-15 are still open under cancelled tasks. Close them?", True),
        ("T-12 is done. Anything else?", False),
        ("T-12 is still open.\nWant me to draft the notes?", False),
        ("Close T-15?", False),
    ],
)
def test_a_reply_asked_about_closing_only_a_ticket_its_question_names(
    reply: str, asked: bool
) -> None:
    assert asked_about(reply, _ticket(12, "Lisbon trip")) is asked
