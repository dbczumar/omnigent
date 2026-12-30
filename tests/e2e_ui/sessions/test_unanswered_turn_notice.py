"""A turn that ends with no output at all says so, and offers to continue.

A native harness can report a turn's end straight after the person's message,
with nothing from the agent: no reply, no tool call, no failure. The chat used
to show only the message, so it looked finished for no reason. It now shows the
same stop notice in the place the reply would be, and Continue sends one
follow-up.

Posts the events the way a native forwarder does, to the real server, with the
page already open so the turn's end arrives live rather than from history.
"""

from __future__ import annotations

import time

import httpx
from playwright.sync_api import Page, Route, expect


def _post(base_url: str, session_id: str, event_type: str, data: dict[str, object]) -> None:
    response = httpx.post(
        f"{base_url}/v1/sessions/{session_id}/events",
        json={"type": event_type, "data": data},
        timeout=10.0,
    )
    assert response.is_success, f"{event_type}: {response.status_code} {response.text}"


def _post_user_message(base_url: str, session_id: str, response_id: str, text: str) -> None:
    _post(
        base_url,
        session_id,
        "external_conversation_item",
        {
            "item_type": "message",
            "item_data": {"role": "user", "content": [{"type": "input_text", "text": text}]},
            "response_id": response_id,
            "source_id": f"{response_id}:message:{text}",
        },
    )


def _hold_messages(page: Page, session_id: str, sent: list[dict[str, object]]) -> None:
    """Accept, without running, the chat's message posts, recording each one."""

    def _accept(route: Route) -> None:
        payload = route.request.post_data_json if route.request.method == "POST" else None
        if not isinstance(payload, dict) or payload.get("type") != "message":
            route.continue_()
            return
        sent.append(payload)
        route.fulfill(status=200, content_type="application/json", body='{"queued": true}')

    page.route(f"**/v1/sessions/{session_id}/events", _accept)


def test_a_turn_that_ends_with_no_output_says_so_and_continues(
    page: Page, seeded_session: tuple[str, str]
) -> None:
    """The turn ends right after the person's message; the chat shows the notice.

    :param page: Playwright page fixture.
    :param seeded_session: ``(base_url, session_id)`` from the local server.
    """
    base_url, session_id = seeded_session
    sent: list[dict[str, object]] = []
    _hold_messages(page, session_id, sent)
    page.goto(f"{base_url}/c/{session_id}")
    expect(page.get_by_placeholder("Send a message…")).to_be_visible(timeout=30_000)

    response_id = "resp_no_output"
    _post(
        base_url,
        session_id,
        "external_session_status",
        {"status": "running", "response_id": response_id},
    )
    _post_user_message(base_url, session_id, response_id, "Switch to plan mode and continue.")
    # The page was open before the message, so seeing it proves the live stream is followed.
    expect(page.get_by_text("Switch to plan mode and continue.")).to_be_visible(timeout=15_000)
    expect(page.get_by_test_id("turn-stopped-notice")).to_have_count(0)
    _post(
        base_url,
        session_id,
        "external_session_status",
        {"status": "idle", "response_id": response_id, "turn_completed": True},
    )

    # The notice waits out the late-reply grace after the turn's end before it shows.
    notice = page.get_by_test_id("turn-stopped-notice")
    expect(notice).to_be_visible(timeout=30_000)
    expect(notice).to_contain_text("stopped before finishing")
    expect(page.get_by_test_id("turn-stopped-reason")).to_have_text(
        "Its turn ended without a reply."
    )

    notice.get_by_role("button", name="Continue", exact=True).click()
    deadline = time.monotonic() + 10
    while not sent and time.monotonic() < deadline:
        page.wait_for_timeout(200)
    assert sent == [
        {
            "type": "message",
            "data": {
                "role": "user",
                "content": [
                    {"type": "input_text", "text": "Please continue from where you left off."}
                ],
            },
        }
    ]
