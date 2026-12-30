"""When the relay says a runner's turn finished, for a reply saved after a restart."""

from __future__ import annotations

import time

from omnigent.server.routes._sessions.helpers import response_completed_at


def test_a_completed_turn_keeps_the_time_it_finished() -> None:
    finished = int(time.time()) - 600
    event = {"type": "response.completed", "response": {"completed_at": finished}}
    assert response_completed_at(event) == finished


def test_a_runner_clock_ahead_of_the_server_is_capped_at_now() -> None:
    before = int(time.time())
    event = {"type": "response.completed", "response": {"completed_at": before + 3600}}
    stamped = response_completed_at(event)
    assert stamped is not None
    assert before <= stamped <= int(time.time())


def test_other_events_and_junk_times_give_none() -> None:
    assert (
        response_completed_at({"type": "response.failed", "response": {"completed_at": 1}}) is None
    )
    for junk in (None, 0, -5, True, "1798600000", 1.5):
        event = {"type": "response.completed", "response": {"completed_at": junk}}
        assert response_completed_at(event) is None
    assert response_completed_at({"type": "response.completed"}) is None
