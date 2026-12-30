"""Which answered cards ``_save_card_verdict`` keeps, and under what identity."""

from __future__ import annotations

from typing import Any

import pytest

from omnigent.server.routes._sessions.helpers import _save_card_verdict


class _RecordingStore:
    """Stands in for the conversation store so the saved items can be read back.

    The store is a dependency here, not the subject: its own idempotent append
    on ``stable_id`` is covered by the store tests.
    """

    def __init__(self) -> None:
        self.items: list[Any] = []

    def append(self, session_id: str, items: list[Any]) -> None:
        self.items.extend(items)


def _card(message: str, **params: Any) -> dict[str, Any]:
    return {
        "type": "response.elicitation_request",
        "elicitation_id": "elicit_codex_reused",
        "params": {"mode": "form", "message": message, **params},
    }


async def _save(store: _RecordingStore, card: dict[str, Any], action: str = "accept") -> None:
    await _save_card_verdict(
        "conv_1", card, {"action": action}, user_id="user_1", conversation_store=store
    )


@pytest.mark.asyncio
async def test_a_reused_id_for_a_new_card_keeps_both_verdicts() -> None:
    store = _RecordingStore()
    await _save(store, _card("Run ls"))
    await _save(store, _card("Run ls"), action="decline")
    await _save(store, _card("Run rm"))

    ids = [item.stable_id for item in store.items]
    # The repeat answer to the first card reuses its identity; the later card
    # behind the same elicitation id gets its own.
    assert ids[0] == ids[1]
    assert ids[2] != ids[0]


@pytest.mark.asyncio
async def test_question_and_plan_cards_are_not_saved() -> None:
    store = _RecordingStore()
    await _save(store, _card("Pick one", ask_user_question={"questions": []}))
    await _save(store, _card("Plan", exit_plan_mode={"plan": "x"}))
    assert store.items == []


@pytest.mark.asyncio
async def test_delivery_state_is_left_out_of_the_saved_card() -> None:
    store = _RecordingStore()
    await _save(store, _card("Run ls", native_delivery={"state": "delivered"}))
    await _save(store, _card("Run ls"))

    [first, second] = store.items
    assert "native_delivery" not in first.data.request["params"]
    assert first.data.request["params"]["message"] == "Run ls"
    # Delivery state doesn't change which card was answered.
    assert first.stable_id == second.stable_id
