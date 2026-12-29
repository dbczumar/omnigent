"""A turn that stops before the agent replies says why, and offers to continue.

When the agent's computer or the app restarts mid-turn, the turn can settle on
a tool call that never returned, with no reply and no recorded failure. The
chat used to show only the folded work, so the reader couldn't tell the agent
had stopped. It now shows "<agent> stopped before finishing" with a plain
reason and a Continue button that picks the work back up.

Seeds the cut-off turn straight into the store, so the test is about how the
chat reads a settled transcript, not about a live turn.
"""

from __future__ import annotations

import json
import time

from playwright.sync_api import Page, Route, expect

from tests.e2e_ui.conftest import seed_committed_items


def _seed_turn(session_id: str, *, replied: bool) -> None:
    """Seed one turn that runs a command and either replies or stops on it.

    :param session_id: Session to append to, e.g. ``"conv_abc123"``.
    :param replied: Whether the command returned and the agent answered.
    """
    from omnigent.entities import (
        FunctionCallData,
        FunctionCallOutputData,
        MessageData,
        NewConversationItem,
    )

    rid = "resp_cut_off"
    items = [
        NewConversationItem(
            type="message",
            response_id=rid,
            data=MessageData(
                role="user",
                content=[{"type": "input_text", "text": "Add the cache and its tests."}],
            ),
        ),
        NewConversationItem(
            type="function_call",
            response_id=rid,
            data=FunctionCallData(
                agent="hello_world",
                name="shell",
                arguments=json.dumps({"command": "pytest -q tests/test_cache.py"}),
                call_id="call_cut_off",
            ),
        ),
    ]
    if replied:
        items += [
            NewConversationItem(
                type="function_call_output",
                response_id=rid,
                data=FunctionCallOutputData(call_id="call_cut_off", output="3 passed"),
            ),
            NewConversationItem(
                type="message",
                response_id=rid,
                data=MessageData(
                    role="assistant",
                    content=[{"type": "output_text", "text": "The cache and its tests are in."}],
                    agent="hello_world",
                ),
            ),
        ]
    seed_committed_items(session_id, items)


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


def test_a_turn_that_ends_without_a_reply_says_so_and_continues(
    page: Page,
    seeded_session: tuple[str, str],
) -> None:
    """The cut-off turn shows a plain reason, and Continue sends one continuation.

    :param page: Playwright page fixture.
    :param seeded_session: ``(base_url, session_id)`` from the local server.
    """
    base_url, session_id = seeded_session
    _seed_turn(session_id, replied=False)
    sent: list[dict[str, object]] = []
    _hold_messages(page, session_id, sent)

    page.goto(f"{base_url}/c/{session_id}")

    notice = page.get_by_test_id("turn-stopped-notice")
    expect(notice).to_be_visible(timeout=15_000)
    expect(notice).to_contain_text("stopped before finishing")
    # The server started before the turn's work, so no restart cut it off.
    expect(notice.get_by_test_id("turn-stopped-reason")).to_have_text(
        "Its turn ended without a reply."
    )
    expect(notice).not_to_contain_text("runner")
    expect(notice).not_to_contain_text("error")

    notice.get_by_role("button", name="Continue", exact=True).click()
    deadline = time.monotonic() + 10
    while not sent and time.monotonic() < deadline:
        page.wait_for_timeout(200)
    # The click shows progress until the continuation is taken.
    expect(notice.get_by_role("button", name="Continue", exact=True)).to_be_disabled()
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


def test_a_restart_after_the_turns_last_work_is_named(
    page: Page,
    seeded_session: tuple[str, str],
) -> None:
    """A server that started after the turn's last work reads as an app restart.

    :param page: Playwright page fixture.
    :param seeded_session: ``(base_url, session_id)`` from the local server.
    """
    base_url, session_id = seeded_session
    _seed_turn(session_id, replied=False)

    def _restarted_later(route: Route) -> None:
        response = route.fetch()
        body = response.json()
        # As if the app came back up a minute after the turn's last step.
        body["server_started_at"] = time.time() + 60
        route.fulfill(response=response, body=json.dumps(body))

    page.route("**/v1/info", _restarted_later)
    page.goto(f"{base_url}/c/{session_id}")

    notice = page.get_by_test_id("turn-stopped-notice")
    expect(notice).to_be_visible(timeout=15_000)
    expect(notice.get_by_test_id("turn-stopped-reason")).to_have_text(
        "The app restarted while it was working."
    )
    expect(notice).to_have_attribute("data-stop-cause", "app_restarted")


def test_a_turn_that_replied_shows_no_stop_notice(
    page: Page,
    seeded_session: tuple[str, str],
) -> None:
    """A finished turn reads as finished: its reply, and no stop notice.

    :param page: Playwright page fixture.
    :param seeded_session: ``(base_url, session_id)`` from the local server.
    """
    base_url, session_id = seeded_session
    _seed_turn(session_id, replied=True)

    page.goto(f"{base_url}/c/{session_id}")

    expect(page.get_by_text("The cache and its tests are in.")).to_be_visible(timeout=15_000)
    expect(page.get_by_test_id("turn-stopped-notice")).to_have_count(0)


def test_resume_after_a_dropped_host_continues_the_work(
    page: Page,
    seeded_session: tuple[str, str],
) -> None:
    """One click on Resume reconnects and then continues the interrupted turn.

    Before, Resume only reconnected: the chat went idle and the reader had to
    type a message to get the agent going again.

    :param page: Playwright page fixture.
    :param seeded_session: ``(base_url, session_id)`` from the local server.
    """
    from omnigent.entities import ErrorData, NewConversationItem

    base_url, session_id = seeded_session
    _seed_turn(session_id, replied=False)
    seed_committed_items(
        session_id,
        [
            NewConversationItem(
                type="error",
                response_id="resp_cut_off",
                data=ErrorData(
                    source="execution",
                    code="runner_disconnected",
                    message="Runner disconnected unexpectedly.",
                ),
            )
        ],
    )
    posted: list[str] = []

    def _recover(route: Route) -> None:
        payload = route.request.post_data_json if route.request.method == "POST" else None
        kind = payload.get("type") if isinstance(payload, dict) else None
        if kind not in {"retry_session", "message"}:
            route.continue_()
            return
        posted.append(str(kind))
        recovered = {"queued": False, "recovered": True}
        body = recovered if kind == "retry_session" else {"queued": True}
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body))

    page.route(f"**/v1/sessions/{session_id}/events", _recover)
    page.goto(f"{base_url}/c/{session_id}")

    pill = page.get_by_test_id("error-pill")
    expect(pill).to_be_visible(timeout=15_000)
    # A recorded failure explains itself; the silent-stop notice stays out of the way.
    expect(page.get_by_test_id("turn-stopped-notice")).to_have_count(0)
    pill.get_by_role("button", name="Resume session", exact=True).click()

    deadline = time.monotonic() + 10
    while len(posted) < 2 and time.monotonic() < deadline:
        page.wait_for_timeout(200)
    assert posted == ["retry_session", "message"]
