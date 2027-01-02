from __future__ import annotations

from dataclasses import replace

import pytest

from omnigent.entities import MessageData, NewConversationItem
from omnigent.server.host_restart_continuation import (
    CONTINUATION_ID_LABEL,
    CONTINUED_INPUT_LABEL,
    claim_continuation,
)
from omnigent.server.routes.sessions.routes_events import _retry_resumes_lost_turn
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore


def _append_user(
    store: SqlAlchemyConversationStore, session_id: str, stable_id: str, *, is_meta: bool = False
) -> str:
    item = NewConversationItem(
        type="message",
        response_id="turn",
        stable_id=stable_id,
        data=MessageData(
            role="user", content=[{"type": "input_text", "text": "work"}], is_meta=is_meta
        ),
    )
    return store.append(session_id, [item])[0].id


@pytest.fixture
def store(db_uri: str) -> SqlAlchemyConversationStore:
    return SqlAlchemyConversationStore(db_uri)


def test_claim_continues_each_interrupted_input_once(store: SqlAlchemyConversationStore) -> None:
    session_id = store.create_conversation().id
    assert claim_continuation(store, session_id) is None

    first_input = _append_user(store, session_id, "a" * 32)
    continuation_id = claim_continuation(store, session_id)
    assert continuation_id is not None
    labels = store.get_labels(session_id, (CONTINUED_INPUT_LABEL, CONTINUATION_ID_LABEL))
    assert labels == {
        CONTINUED_INPUT_LABEL: first_input,
        CONTINUATION_ID_LABEL: continuation_id,
    }
    # A restart during the continuation finds the same input already continued,
    # including when the continuation prompt and meta context were mirrored as user items.
    _append_user(store, session_id, continuation_id)
    _append_user(store, session_id, "b" * 32, is_meta=True)
    assert claim_continuation(store, session_id) is None

    # A newer message the user sent is its own turn and may continue once.
    second_input = _append_user(store, session_id, "c" * 32)
    assert claim_continuation(store, session_id) is not None
    assert store.get_labels(session_id, (CONTINUED_INPUT_LABEL,)) == {
        CONTINUED_INPUT_LABEL: second_input
    }
    assert claim_continuation(store, session_id) is None


def test_claim_loses_to_a_concurrent_claim(
    store: SqlAlchemyConversationStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    session_id = store.create_conversation().id
    _append_user(store, session_id, "a" * 32)
    set_if_match = store.set_labels_if_match

    def claimed_elsewhere_first(*args: object, **kwargs: object) -> bool:
        monkeypatch.setattr(store, "set_labels_if_match", set_if_match)
        assert claim_continuation(store, session_id) is not None
        return set_if_match(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(store, "set_labels_if_match", claimed_elsewhere_first)
    assert claim_continuation(store, session_id) is None


@pytest.mark.parametrize(
    ("kind", "status", "code", "pending", "expected"),
    [
        (None, "failed", "runner_disconnected", None, True),
        (None, "failed", "runner_interrupted", None, True),
        (None, "failed", "session_recovery_failed", None, True),
        (None, "failed", "native_turn_error", None, False),
        (None, "idle", "runner_disconnected", None, False),
        (None, "failed", "runner_disconnected", 1, False),
        ("sub_agent", "failed", "runner_disconnected", None, False),
        (None, "failed", None, None, False),
    ],
)
def test_retry_resumes_only_a_lost_root_turn(
    store: SqlAlchemyConversationStore,
    kind: str | None,
    status: str,
    code: str | None,
    pending: int | None,
    expected: bool,
) -> None:
    conv = store.create_conversation()
    labels = (
        {"omnigent.last_task_error_code": code, "omnigent.last_task_error_message": "Lost"}
        if code
        else {}
    )
    conv = replace(
        conv,
        kind=kind or conv.kind,
        live_status=status,
        labels=labels,
        pending_elicitation_count=pending,
    )
    assert _retry_resumes_lost_turn(conv) is expected
