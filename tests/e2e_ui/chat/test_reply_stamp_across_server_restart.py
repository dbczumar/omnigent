"""A reply that finishes while the server is down keeps the time it finished.

The runner keeps a turn's output while the server restarts and hands it over once
the server is back. The stored reply is stamped when it is written, so a stamp
taken then would show the restart time: the turn's "Worked for" duration and its
time would jump to the moment the server came back, and stay there after a reload.
The reply must keep the time the runner finished it, which is during the outage.
"""

from __future__ import annotations

import json
import os
import signal
import time

import httpx
import pytest

from tests._helpers.polling import poll_until
from tests.e2e_ui.conftest import _server_state, configure_mock_llm

_MARKER = "reply-stamp-across-restart"
_REPLY = "Stamped at the finish."
# The mock holds the reply this long, so it finishes inside the outage below.
_REPLY_DELAY_S = 12
_OUTAGE_S = 20
# The send persists at once; the mock starts a moment later.
_DURATION_SLACK_S = 3


def _server_reachable(base_url: str) -> bool:
    try:
        httpx.get(f"{base_url}/v1/me", timeout=2.0)
    except httpx.HTTPError:
        return False
    return True


def _items(base_url: str, session_id: str) -> list[dict]:
    return httpx.get(
        f"{base_url}/v1/sessions/{session_id}/items", params={"limit": 200}, timeout=20.0
    ).json()["data"]


@pytest.mark.timeout(300)
def test_a_reply_that_finishes_during_a_restart_keeps_its_finish_time(
    seeded_session: tuple[str, str],
    mock_llm_server_url: str,
) -> None:
    base_url, session_id = seeded_session
    restart_server = _server_state.get("restart_server")
    if not callable(restart_server):
        pytest.skip("requires the locally spawned restartable server")
    configure_mock_llm(
        mock_llm_server_url, [{"text": _REPLY, "delay": _REPLY_DELAY_S}], match=_MARKER
    )

    httpx.post(
        f"{base_url}/v1/sessions/{session_id}/events",
        json={
            "type": "message",
            "data": {
                "role": "user",
                "content": [{"type": "input_text", "text": f"Go. {_MARKER}"}],
            },
        },
        timeout=20.0,
    ).raise_for_status()
    time.sleep(3)

    os.kill(int(_server_state["pid"]), signal.SIGTERM)  # type: ignore[arg-type]
    poll_until(lambda: not _server_reachable(base_url), timeout_s=60)
    outage_start = time.time()
    time.sleep(_OUTAGE_S)
    restart_started = time.time()
    restart_server()

    def _replied() -> bool:
        return any(_REPLY in json.dumps(item) for item in _items(base_url, session_id))

    poll_until(_replied, timeout_s=120)
    items = _items(base_url, session_id)
    user = next(
        item
        for item in items
        if _MARKER in json.dumps(item) and item["type"] == "message" and item.get("role") == "user"
    )
    reply = next(item for item in items if _REPLY in json.dumps(item))

    # The runner finished the reply during the outage; the server stamps that time.
    assert outage_start - 1 <= reply["created_at"] <= restart_started + 1, (
        f"reply stamped {reply['created_at']}, outside the outage "
        f"[{outage_start:.0f}, {restart_started:.0f}]"
    )
    # The turn's duration is the reply's time less the send's.
    duration = reply["created_at"] - user["created_at"]
    assert _REPLY_DELAY_S - _DURATION_SLACK_S <= duration <= _REPLY_DELAY_S + _DURATION_SLACK_S, (
        f"turn lasted {duration}s, expected about {_REPLY_DELAY_S}s"
    )
