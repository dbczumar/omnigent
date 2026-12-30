"""E2E: a person's hand-off in an Omni chat gets a first reply in 10 s and its task in 30 s.

Both times come from the server's own timestamps: the user item's ``created_at`` and the first
assistant message's ``created_at`` from ``/v1/sessions/{id}/items``, and the task's created time
on the board. A real model decides how the turn opens, so the test runs only with a real
``--llm-api-key``; with the mock LLM it skips, and the mock-driven tests cover the ordering.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

import pytest

FIRST_REPLY_TARGET_S = 10.0
TASK_RECORD_TARGET_S = 30.0


def _at(stamp: str) -> datetime:
    """A server timestamp, ISO 8601 with a zone, as the items and tickets carry it."""
    return datetime.fromisoformat(stamp.replace("Z", "+00:00"))


def first_reply_seconds(items: list[dict[str, Any]]) -> float:
    """Seconds from the person's first user item to the first agent message after it."""
    user = next(
        item for item in items if item.get("type") == "message" and item.get("role") == "user"
    )
    reply = next(
        item
        for item in items
        if item.get("type") == "message"
        and item.get("role") == "assistant"
        and _at(item["created_at"]) >= _at(user["created_at"])
    )
    return (_at(reply["created_at"]) - _at(user["created_at"])).total_seconds()


def task_record_seconds(user_created_at: str, ticket_created_at: str) -> float:
    """Seconds from the person's message to the task row the board recorded for it."""
    return (_at(ticket_created_at) - _at(user_created_at)).total_seconds()


def test_first_reply_and_task_timing_helpers_measure_server_stamps() -> None:
    items = [
        {"type": "message", "role": "user", "created_at": "2026-12-30T21:56:23Z"},
        {"type": "message", "role": "assistant", "created_at": "2026-12-30T21:56:31Z"},
    ]
    assert first_reply_seconds(items) == 8.0
    assert task_record_seconds("2026-12-30T21:56:23Z", "2026-12-30T21:56:50Z") == 27.0


def test_a_hand_off_replies_and_files_within_target(
    llm_api_key: str, using_mock_llm: bool
) -> None:
    if using_mock_llm:
        pytest.skip("needs a real model: the mock answers in no time, so timings prove nothing")
    # The driver sends one job through an Omni chat with a real model, then reads the two
    # stamps above. It isn't wired here yet, so a real-key run reports as skipped rather than
    # passing without measuring anything.
    pytest.skip("real-model driver not wired yet; see the hand-off e2e notes")
