"""When a started hand-off's quiet stretch earns a check-in, and how often."""

from __future__ import annotations

import time

import pytest

from omnigent.entities.conversation import FAILURE_WATCH_ORIGIN, MessageData, NewConversationItem
from omnigent.omni_agents.hand_off_check_in import (
    CHECK_IN_BACKOFF_AFTER,
    CHECK_IN_BACKOFF_SECONDS,
    CHECK_IN_EVERY_SECONDS,
    CHECK_IN_FIRST_SECONDS,
    _gap,
    _quiet_since,
)
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore

_THREAD = "a" * 32
_MARKER = "Check-in on hand-off t1."


def test_check_ins_come_every_half_hour_then_back_off() -> None:
    assert _gap(0) == CHECK_IN_FIRST_SECONDS
    assert [_gap(n) for n in range(1, CHECK_IN_BACKOFF_AFTER)] == [CHECK_IN_EVERY_SECONDS] * (
        CHECK_IN_BACKOFF_AFTER - 1
    )
    assert _gap(CHECK_IN_BACKOFF_AFTER) == _gap(50) == CHECK_IN_BACKOFF_SECONDS
    # A week-long quiet hand-off gets a few dozen lines at most.
    elapsed, count = CHECK_IN_FIRST_SECONDS, 0
    while elapsed < 7 * 24 * 3600:
        count += 1
        elapsed += _gap(count)
    assert count < 90


def _say(store: SqlAlchemyConversationStore, chat: str, text: str, *, watch: bool = False) -> None:
    data = MessageData(
        role="user",
        content=[{"type": "input_text", "text": text}],
        origin=FAILURE_WATCH_ORIGIN if watch else None,
    )
    store.append(chat, [NewConversationItem(response_id="r", type="message", data=data)])


@pytest.mark.parametrize("heard", [False, True])
def test_quiet_counts_from_the_agents_last_message_and_its_check_ins(
    db_uri: str, heard: bool
) -> None:
    store = SqlAlchemyConversationStore(db_uri)
    chat = store.create_conversation(title="Omni", agent_id="b" * 32).id
    sent = time.time() - 60
    _say(store, chat, "A person's message doesn't end the quiet.")
    _say(store, chat, f"[System: Hand-off check-in after 20 min]\n…\n{_MARKER}", watch=True)
    # The same text without the watch's origin is the person's, not a check-in.
    _say(store, chat, f"[System: Hand-off check-in after 20 min]\n…\n{_MARKER}")
    if heard:
        _say(store, chat, f"[Message from session {_THREAD}]\nStill on it.")
    quiet = _quiet_since(store, chat, {_THREAD}, _MARKER, sent)
    assert quiet is not None
    since, count = quiet
    assert count == (0 if heard else 1)
    assert since >= sent
