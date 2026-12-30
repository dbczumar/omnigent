"""The in-memory record of which sessions a watched source's automation checks in."""

from __future__ import annotations

import pytest
from cachetools import FIFOCache

from omnigent.db.db_models import current_workspace_id, workspace_scope
from omnigent.db.workspace_cache import WorkspaceScopedCache
from omnigent.server.scheduled import check_sessions

_SERVER_OWNERS = check_sessions._owners


@pytest.fixture(autouse=True)
def fresh_owners(monkeypatch: pytest.MonkeyPatch) -> None:
    owners = WorkspaceScopedCache(lambda: FIFOCache(maxsize=3))
    monkeypatch.setattr(check_sessions, "_owners", owners)


def test_the_servers_record_keeps_at_most_its_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(check_sessions, "_owners", _SERVER_OWNERS)
    bound = check_sessions._MAX_TRACKED_SESSIONS
    session_ids = [f"conv_{index}" for index in range(bound + 1)]
    with workspace_scope(current_workspace_id() + 7):
        try:
            for session_id in session_ids:
                check_sessions.note_check_session(session_id, "alice@example.com")
            assert len(_SERVER_OWNERS) == bound
            assert not check_sessions.is_check_session(session_ids[0])
            assert check_sessions.is_check_session(session_ids[-1])
        finally:
            for session_id in session_ids:
                _SERVER_OWNERS.pop(session_id, None)


def test_a_noted_session_is_a_check_session_with_its_owner() -> None:
    check_sessions.note_check_session("conv_a", "alice@example.com")
    check_sessions.note_check_session("conv_b", None)

    assert check_sessions.is_check_session("conv_a")
    assert check_sessions.check_session_owner("conv_a") == "alice@example.com"
    assert check_sessions.is_check_session("conv_b")
    assert check_sessions.check_session_owner("conv_b") is None
    assert not check_sessions.is_check_session("conv_other")
    assert check_sessions.check_session_owner("conv_other") is None


def test_the_oldest_session_goes_first_and_renoting_keeps_it() -> None:
    for session_id in ("conv_a", "conv_b", "conv_c"):
        check_sessions.note_check_session(session_id, "alice@example.com")
    # Noted again, conv_a becomes the newest; conv_b is now the oldest.
    check_sessions.note_check_session("conv_a", "bob@example.com")
    check_sessions.note_check_session("conv_d", "alice@example.com")

    assert not check_sessions.is_check_session("conv_b")
    assert check_sessions.check_session_owner("conv_a") == "bob@example.com"
    assert check_sessions.is_check_session("conv_c")
    assert check_sessions.is_check_session("conv_d")


def test_a_check_session_in_one_workspace_is_not_one_in_another() -> None:
    check_sessions.note_check_session("conv_shared_id", "alice@example.com")

    with workspace_scope(current_workspace_id() + 1):
        assert not check_sessions.is_check_session("conv_shared_id")
        assert check_sessions.check_session_owner("conv_shared_id") is None
        check_sessions.note_check_session("conv_shared_id", "bob@example.com")
        assert check_sessions.check_session_owner("conv_shared_id") == "bob@example.com"

    assert check_sessions.check_session_owner("conv_shared_id") == "alice@example.com"
