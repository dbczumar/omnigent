"""Side-chat summaries reach a runner's history as information, with no turn.

A summary is stored on the main session without a runner forward, so a runner
learns of it only by reading the item list. These tests pin the two rules the
runner relies on: a warm history picks each summary up exactly once, and a
trailing summary never decides whether a turn starts.
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from omnigent.entities.conversation import SIDE_CHAT_INFO_ORIGIN
from omnigent.runner import session_history
from omnigent.runner.session_history import (
    append_unseen_side_chat_info,
    note_side_chat_info_items,
    turn_trigger_items,
)

_SESSION_ID = "5f0d5a5f7f2a4be7b6a13f6a9f1c2d3e"


def _message(item_id: str, text: str, origin: str | None = None) -> dict[str, Any]:
    """Build a raw stored user message as the items endpoint returns it."""
    item: dict[str, Any] = {
        "id": item_id,
        "type": "message",
        "role": "user",
        "content": [{"type": "input_text", "text": text}],
    }
    if origin is not None:
        item["origin"] = origin
    return item


def _convert(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Convert raw messages the way the runner does for user messages."""
    return [
        {"type": "message", "role": item["role"], "content": item["content"], "id": item["id"]}
        for item in items
    ]


class _ItemsClient:
    """Serves a fixed item list through the ``after`` cursor, like the items endpoint."""

    def __init__(self, items: list[dict[str, Any]]) -> None:
        self.items = items
        self.requests: list[dict[str, Any]] = []

    async def get(self, url: str, params: dict[str, str], timeout: float) -> httpx.Response:
        self.requests.append(params)
        after = params.get("after")
        start = 0
        if after is not None:
            start = next(i for i, item in enumerate(self.items) if item["id"] == after) + 1
        page = self.items[start:]
        request = httpx.Request("GET", f"http://runner.test{url}")
        return httpx.Response(
            200, request=request, json={"data": page, "has_more": False}
        )


@pytest.fixture(autouse=True)
def _reset_side_chat_state() -> None:
    session_history._side_chat_info_item_ids.clear()
    session_history._side_chat_info_scan_cursor.clear()


@pytest.mark.asyncio
async def test_warm_history_gets_each_side_chat_summary_once() -> None:
    """A summary stored after the history was built joins it once, and only it does."""
    stored = [
        _message("msg_1", "earlier question"),
        _message("msg_2", "[Message from session side]\nsummary", SIDE_CHAT_INFO_ORIGIN),
        _message("msg_3", "later question"),
    ]
    client = _ItemsClient(stored)
    cache = _convert([stored[0]])

    await append_unseen_side_chat_info(client, _SESSION_ID, cache, _convert, "msg_1")
    await append_unseen_side_chat_info(client, _SESSION_ID, cache, _convert, "msg_1")

    ids = [item["id"] for item in cache]
    assert ids == ["msg_1", "msg_2"], "summary added once, ordinary items left to the turn path"


@pytest.mark.asyncio
async def test_trailing_side_chat_summary_starts_no_turn() -> None:
    """The turn decision reads the last item that is not a summary."""
    question = _message("msg_1", "run the tests")
    summary = _message("msg_2", "summary", SIDE_CHAT_INFO_ORIGIN)
    note_side_chat_info_items(_SESSION_ID, [question, summary])

    history = _convert([question, summary])
    trigger = turn_trigger_items(_SESSION_ID, history)

    assert trigger[-1]["id"] == "msg_1", "the unanswered question is still the trigger"
    assert trigger[-1]["role"] == "user"


@pytest.mark.asyncio
async def test_only_side_chat_summaries_leave_nothing_to_trigger() -> None:
    """A history that is only summaries gives the turn path nothing to start on."""
    summary = _message("msg_1", "summary", SIDE_CHAT_INFO_ORIGIN)
    note_side_chat_info_items(_SESSION_ID, [summary])

    assert turn_trigger_items(_SESSION_ID, _convert([summary])) == []
