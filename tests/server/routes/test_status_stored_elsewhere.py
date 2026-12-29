"""A status edge another instance stored is shown here without redoing that instance's work."""

from __future__ import annotations

from collections.abc import Iterator
from unittest.mock import Mock

import pytest

import omnigent.server.routes._sessions.helpers as helpers
from omnigent.runtime import session_stream
from omnigent.server import session_live_state

_SESSION = "conv_stored_elsewhere"


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    for cache in (
        helpers._session_status_cache,
        helpers._session_last_applied_intake,
        helpers._session_blocked_on_cache,
    ):
        cache.clear()
    session_live_state._last_status.clear()
    monkeypatch.setattr(session_stream, "publish", Mock())
    yield
    for cache in (
        helpers._session_status_cache,
        helpers._session_last_applied_intake,
        helpers._session_blocked_on_cache,
    ):
        cache.clear()
    session_live_state._last_status.clear()


@pytest.fixture
def writes(monkeypatch: pytest.MonkeyPatch) -> Mock:
    recorded = Mock()
    monkeypatch.setattr(session_live_state, "persist_live_status", recorded.live_status)
    monkeypatch.setattr(session_live_state, "persist_blocked_on", recorded.blocked_on)
    return recorded


def _streamed() -> list[str]:
    publish: Mock = session_stream.publish  # type: ignore[assignment]
    return [
        call.args[1]["status"]
        for call in publish.call_args_list
        if call.args[1].get("type") == "session.status"
    ]


def test_it_is_streamed_without_writing_the_shared_row(writes: Mock) -> None:
    helpers._apply_status_stored_elsewhere(_SESSION, "running")
    assert _streamed() == ["running"]
    assert helpers._session_status_cache.get(_SESSION) == "running"
    # The other instance's parked reason in the row stays as it wrote it.
    writes.blocked_on.assert_not_called()
    writes.live_status.assert_not_called()


def test_an_edge_this_instance_took_before_it_still_lands(writes: Mock) -> None:
    intake = helpers._next_status_intake()
    helpers._apply_status_stored_elsewhere(_SESSION, "running")
    helpers._publish_status(_SESSION, "idle", status_intake=intake)
    assert helpers._session_status_cache.get(_SESSION) == "idle"
    writes.live_status.assert_called_once_with(_SESSION, "idle")


def test_a_stored_idle_clears_a_failed_turn_here(writes: Mock) -> None:
    helpers._session_status_cache[_SESSION] = "failed"
    helpers._apply_status_stored_elsewhere(_SESSION, "idle")
    assert helpers._session_status_cache.get(_SESSION) == "idle"


def test_the_next_local_edge_is_written_after_one_stored_elsewhere() -> None:
    session_live_state._last_status[_SESSION] = "running"
    helpers._apply_status_stored_elsewhere(_SESSION, "idle")
    assert session_live_state._last_status.get(_SESSION) == "idle"
