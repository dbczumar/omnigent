"""An agent chat says a turn ended without a reply only when no reply came.

A native harness reports a turn's end (Claude's Stop hook) before its transcript
forwarder posts the reply, which lands a few seconds later. The chat used to flash
"This turn ended without a reply." in that gap. These tests post the same events, in
the same order, to a real server, and a page-side observer records every moment the
notice is on screen, so a flash of any length fails.
"""

from __future__ import annotations

import json

import httpx
from playwright.sync_api import Page, expect

from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from tests.e2e_ui.conftest import _server_state

_NOTICE = "This turn ended without a reply."
# The gap the forwarder left between the turn's end and its reply.
_REPLY_LAG_MS = 3_000

# Records each moment the empty-turn notice is on the page, checked on every DOM change.
_WATCH_NOTICE = """
(notice) => {
  window.__emptyTurnSeen = 0;
  const check = () => {
    for (const el of document.querySelectorAll('[data-testid="turn-quiet-notice"]')) {
      if (el.textContent.includes(notice)) window.__emptyTurnSeen += 1;
    }
  };
  new MutationObserver(check).observe(document.body, {
    subtree: true, childList: true, characterData: true,
  });
  check();
}
"""


def _post(base_url: str, session_id: str, event_type: str, data: dict[str, object]) -> None:
    response = httpx.post(
        f"{base_url}/v1/sessions/{session_id}/events",
        json={"type": event_type, "data": data},
        timeout=10.0,
    )
    assert response.is_success, f"{event_type}: {response.status_code} {response.text}"


def _post_item(
    base_url: str, session_id: str, response_id: str, item_type: str, item_data: dict[str, object]
) -> None:
    _post(
        base_url,
        session_id,
        "external_conversation_item",
        {
            "item_type": item_type,
            "item_data": item_data,
            "response_id": response_id,
            "source_id": f"{response_id}:{item_type}:{json.dumps(item_data, sort_keys=True)}",
        },
    )


def _run_tool_turn(base_url: str, session_id: str, response_id: str) -> None:
    """Open a native turn that runs shell commands, as a forwarder posts it."""
    _post(
        base_url,
        session_id,
        "external_session_status",
        {"status": "running", "response_id": response_id},
    )
    _post_item(
        base_url,
        session_id,
        response_id,
        "message",
        {"role": "user", "content": [{"type": "input_text", "text": "Run the checks."}]},
    )
    for index, command in enumerate(("ls /tmp", "sleep 4; date", "sleep 4; echo done")):
        call_id = f"{response_id}_call_{index}"
        _post_item(
            base_url,
            session_id,
            response_id,
            "function_call",
            {
                "agent": "claude",
                "name": "Bash",
                "arguments": json.dumps({"command": command}),
                "call_id": call_id,
            },
        )
        _post_item(
            base_url,
            session_id,
            response_id,
            "function_call_output",
            {"call_id": call_id, "output": "ok"},
        )


def _end_turn(base_url: str, session_id: str, response_id: str) -> None:
    """Report the turn's end the way Claude's Stop hook does."""
    _post(
        base_url,
        session_id,
        "external_session_status",
        {"status": "idle", "response_id": response_id, "turn_completed": True},
    )


def _open_agent_chat(page: Page, base_url: str, session_id: str) -> None:
    SqlAlchemyConversationStore(str(_server_state["database_uri"])).set_labels(
        session_id, {"omni_agent_thread": "agent_e2e"}
    )
    page.goto(f"{base_url}/c/{session_id}")
    expect(page.get_by_placeholder("Send a message…")).to_be_visible(timeout=30_000)
    page.evaluate(_WATCH_NOTICE, _NOTICE)


def test_no_empty_turn_notice_while_the_reply_is_on_its_way(
    page: Page, seeded_session: tuple[str, str]
) -> None:
    base_url, session_id = seeded_session
    _open_agent_chat(page, base_url, session_id)
    for turn in (1, 2):
        response_id = f"resp_native_turn_{turn}"
        reply = f"Turn {turn} done: it is the 29th."
        _run_tool_turn(base_url, session_id, response_id)
        _end_turn(base_url, session_id, response_id)
        page.wait_for_timeout(_REPLY_LAG_MS)
        _post_item(
            base_url,
            session_id,
            response_id,
            "message",
            {
                "role": "assistant",
                "agent": "claude",
                "content": [{"type": "output_text", "text": reply}],
            },
        )
        expect(page.get_by_text(reply)).to_be_visible(timeout=15_000)
        seen = page.evaluate("window.__emptyTurnSeen")
        assert seen == 0, f"turn {turn}: the empty-turn notice showed before the reply"
    expect(page.get_by_test_id("turn-quiet-notice")).to_have_count(0)


def test_a_turn_that_really_had_no_reply_still_says_so(
    page: Page, seeded_session: tuple[str, str]
) -> None:
    base_url, session_id = seeded_session
    _open_agent_chat(page, base_url, session_id)
    response_id = "resp_native_no_reply"
    _run_tool_turn(base_url, session_id, response_id)
    _end_turn(base_url, session_id, response_id)
    expect(page.get_by_test_id("turn-quiet-notice")).to_have_text(_NOTICE, timeout=20_000)
    # A reload has every item already, so it says so at once.
    page.reload()
    expect(page.get_by_test_id("turn-quiet-notice")).to_have_text(_NOTICE, timeout=10_000)
