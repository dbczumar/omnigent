"""A side-chat summary reaches the model once and never starts a turn by itself.

The summary is stored on the main session as information. These tests drive the
runner's reconnect catch-up and session-init recovery over a items endpoint
holding a summary, and check the next real message's model input.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from omnigent.entities.conversation import SIDE_CHAT_INFO_ORIGIN
from omnigent.runner import session_history
from omnigent.runner.app import _session_histories_ref
from tests.runner.test_suppress_recovery_turn import (
    AGENT_ID,
    SESSION_ID,
    _build_sdk_app,
    _HistoryServerClient,
    _init_rows,
    _runner_client,
    _session_init_payload,
)

_SUMMARY_TOKEN = "side-summary-token-7f3a91"
_ANSWER = {
    "id": "msg_answer",
    "type": "message",
    "role": "assistant",
    "agent": AGENT_ID,
    "status": "completed",
    "content": [{"type": "output_text", "text": "Earlier answer."}],
}
_SUMMARY = {
    "id": "msg_summary",
    "type": "message",
    "role": "user",
    "origin": SIDE_CHAT_INFO_ORIGIN,
    "content": [{"type": "input_text", "text": f"Summary: {_SUMMARY_TOKEN}"}],
}
_NEW_MESSAGE_ID = "msg_new"


class _ItemsServerClient(_HistoryServerClient):
    """Serves a mutable item list from the items endpoint, honouring the ``after`` cursor."""

    def __init__(self, items: list[dict[str, Any]]) -> None:
        self.items = list(items)

    async def get(self, url: str, **kwargs: Any) -> _HistoryServerClient._Resp:
        if not url.rstrip("/").endswith(f"/sessions/{SESSION_ID}/items"):
            return self._Resp({"data": [], "has_more": False})
        params = kwargs.get("params") or {}
        after = params.get("after")
        start = 0
        if after is not None:
            ids = [item["id"] for item in self.items]
            start = ids.index(after) + 1 if after in ids else 0
        return self._Resp({"data": self.items[start:], "has_more": False})


async def _wait_for_turns(harness: Any, count: int, timeout: float = 2.0) -> None:
    """Give background turns time to start, then return; callers assert the count."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while len(harness.posted_bodies) < count and loop.time() < deadline:
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.05)


@pytest.fixture(autouse=True)
def _clear_side_chat_state() -> None:
    session_history._side_chat_info_item_ids.clear()
    session_history._side_chat_info_scan_cursor.clear()
    _session_histories_ref.pop(SESSION_ID, None)
    yield
    session_history._side_chat_info_item_ids.clear()
    session_history._side_chat_info_scan_cursor.clear()
    _session_histories_ref.pop(SESSION_ID, None)


@pytest.mark.asyncio
async def test_catch_up_after_reconnect_ending_in_a_summary_starts_no_turn() -> None:
    """The reconnect catch-up scan must not start a turn for a trailing summary."""
    server_client = _ItemsServerClient([_ANSWER])
    app, _pm, harness = _build_sdk_app(server_client)

    async with _runner_client(app) as client:
        init_resp = await client.post(
            "/v1/sessions",
            json=_session_init_payload(suppress_recovery_turn=True),
        )
        assert init_resp.status_code == 201, init_resp.text

        # The summary is stored while the tunnel is down, then the runner reconnects.
        server_client.items.append(_SUMMARY)
        _session_histories_ref[SESSION_ID] = []
        await app.state.catch_up_scan()
        await _wait_for_turns(harness, 1)

    assert harness.posted_bodies == [], "a trailing summary started a turn on catch-up"


@pytest.mark.asyncio
async def test_init_without_suppression_ending_in_a_summary_starts_no_history_turn(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Session init must not resume a turn when history ends with a summary."""
    import logging

    caplog.set_level(logging.INFO, logger="omnigent.runner.app")
    server_client = _ItemsServerClient([_ANSWER, _SUMMARY])
    app, _pm, harness = _build_sdk_app(server_client)

    async with _runner_client(app) as client:
        init_resp = await client.post(
            "/v1/sessions",
            json=_session_init_payload(suppress_recovery_turn=False),
        )
        assert init_resp.status_code == 201, init_resp.text
        await _wait_for_turns(harness, 1)

    assert harness.posted_bodies == [], "init resumed a turn for a trailing summary"
    assert _init_rows(caplog)[0]["recovery_turn"] == "none"


def _model_input_text(snapshot: str) -> str:
    """The model input of a POST, read from its post-time JSON snapshot."""
    return json.dumps(json.loads(snapshot).get("content", []), ensure_ascii=False)


@pytest.mark.asyncio
async def test_next_real_message_carries_summary_once_from_cold_history() -> None:
    """A cold history loads the summary with the next message, once."""
    server_client = _ItemsServerClient([_ANSWER, _SUMMARY])
    app, _pm, harness = _build_sdk_app(server_client)

    async with _runner_client(app) as client:
        init_resp = await client.post(
            "/v1/sessions",
            json=_session_init_payload(suppress_recovery_turn=True),
        )
        assert init_resp.status_code == 201, init_resp.text
        _session_histories_ref.pop(SESSION_ID, None)

        server_client.items.append(
            {
                "id": _NEW_MESSAGE_ID,
                "type": "message",
                "role": "user",
                "content": [{"type": "input_text", "text": "what next?"}],
            }
        )
        forward = await client.post(
            f"/v1/sessions/{SESSION_ID}/events",
            json={
                "type": "message",
                "role": "user",
                "agent_id": AGENT_ID,
                "content": [{"type": "input_text", "text": "what next?"}],
                "persisted_item_id": _NEW_MESSAGE_ID,
            },
        )
        assert forward.status_code == 202, forward.text
        await _wait_for_turns(harness, 1)

    assert len(harness.posted_bodies) == 1
    assert _model_input_text(harness.posted_snapshots[0]).count(_SUMMARY_TOKEN) == 1


@pytest.mark.asyncio
async def test_next_real_message_carries_summary_once_from_warm_history() -> None:
    """A warm history built before the summary picks it up once with the next message."""
    server_client = _ItemsServerClient([_ANSWER])
    app, _pm, harness = _build_sdk_app(server_client)

    async with _runner_client(app) as client:
        init_resp = await client.post(
            "/v1/sessions",
            json=_session_init_payload(suppress_recovery_turn=True),
        )
        assert init_resp.status_code == 201, init_resp.text
        assert SESSION_ID in _session_histories_ref, "init should leave a warm history"

        # The summary and the next message are stored after the history was built.
        server_client.items.extend(
            [
                _SUMMARY,
                {
                    "id": _NEW_MESSAGE_ID,
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": "what next?"}],
                },
            ]
        )
        forward = await client.post(
            f"/v1/sessions/{SESSION_ID}/events",
            json={
                "type": "message",
                "role": "user",
                "agent_id": AGENT_ID,
                "content": [{"type": "input_text", "text": "what next?"}],
                "persisted_item_id": _NEW_MESSAGE_ID,
            },
        )
        assert forward.status_code == 202, forward.text
        await _wait_for_turns(harness, 1)

    assert len(harness.posted_bodies) == 1
    assert _model_input_text(harness.posted_snapshots[0]).count(_SUMMARY_TOKEN) == 1
