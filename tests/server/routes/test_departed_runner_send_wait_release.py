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
        lambda session_id, status, **_kwargs: published.append((session_id, status)),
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

    assert published == [(stranded, "idle")]
