"""A departed runner's lost-but-accepted message must not strand the sender's tab."""

from __future__ import annotations

import pytest

from omnigent.runtime import pending_inputs
from omnigent.server.routes._sessions import orchestration
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore


def _held_session(store: SqlAlchemyConversationStore, runner_id: str, status: str) -> str:
    session_id = store.create_conversation(runner_id=runner_id).id
    pending_id = pending_inputs.record(session_id, [{"type": "input_text", "text": "hi"}])
    pending_inputs.mark_delivery_stage(session_id, pending_id, "forward_accepted")
    orchestration._session_status_cache[session_id] = status
    return session_id


@pytest.mark.asyncio
async def test_departed_runner_reannounces_idle_only_for_its_idle_held_sessions(
    db_uri: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    published: list[tuple[str, str]] = []
    monkeypatch.setattr(
        orchestration,
        "_publish_status",
        lambda session_id, status, **kwargs: published.append(
            (session_id, status, kwargs.get("settles_scheduled_run", True))
        ),
    )
    store = SqlAlchemyConversationStore(db_uri)
    pending_inputs.reset_for_tests()
    stranded = _held_session(store, "runner-gone", "idle")
    mid_turn = _held_session(store, "runner-gone", "running")
    other_runner = _held_session(store, "runner-alive", "idle")
    nothing_held = store.create_conversation(runner_id="runner-gone").id
    orchestration._session_status_cache[nothing_held] = "idle"
    try:
        await orchestration._release_send_waits_for_departed_runner("runner-gone", store)
    finally:
        pending_inputs.reset_for_tests()
        for session_id in (stranded, mid_turn, other_runner, nothing_held):
            orchestration._session_status_cache.pop(session_id, None)

    # A tab-only edge: it must not settle a scheduled run for a turn that never ran.
    assert published == [(stranded, "idle", False)]


class _Router:
    def __init__(self, online: set[str]) -> None:
        self._online = online

    def runner_is_online(self, runner_id: str) -> bool:
        return runner_id in self._online


@pytest.mark.asyncio
async def test_a_runner_back_online_keeps_its_held_message_waiting(
    db_uri: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    published: list[str] = []
    monkeypatch.setattr(
        orchestration,
        "_publish_status",
        lambda session_id, *_a, **_k: published.append(session_id),
    )
    # The same runner re-tunnelled: it may still run the message, so the tab keeps waiting.
    monkeypatch.setattr(
        orchestration, "get_server_runner_router", lambda: _Router({"runner-gone"})
    )
    store = SqlAlchemyConversationStore(db_uri)
    pending_inputs.reset_for_tests()
    held = _held_session(store, "runner-gone", "idle")
    try:
        await orchestration._release_send_waits_for_departed_runner("runner-gone", store)
    finally:
        pending_inputs.reset_for_tests()
        orchestration._session_status_cache.pop(held, None)

    assert published == []


def test_a_tab_only_idle_edge_settles_no_scheduled_run(monkeypatch: pytest.MonkeyPatch) -> None:
    from omnigent.server.routes._sessions import helpers

    settled: list[str] = []
    monkeypatch.setattr(
        helpers.session_live_state,
        "persist_scheduled_run_completion",
        lambda session_id, *_a, **_k: settled.append(session_id),
    )
    helpers._session_status_cache["sess-tab-only"] = "idle"
    try:
        helpers._publish_status(
            "sess-tab-only", "idle", persist_live_status=False, settles_scheduled_run=False
        )
        assert settled == []
        helpers._publish_status("sess-tab-only", "idle", persist_live_status=False)
        assert settled == ["sess-tab-only"]
    finally:
        helpers._session_status_cache.pop("sess-tab-only", None)
