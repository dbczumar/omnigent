"""E2E: a stall nudge saved for an offline session is not shown as the person's message.

A session with no runner bound is offline, so the server saves the app's note to the
session's queue instead of delivering it. Chats show that queued copy beside the
person's own queued messages, and only the origin the server stamps tells the two apart.
The browser must render the note as the same quiet status line it shows once delivered,
and must not show its raw prompt as a bubble.
"""

from __future__ import annotations

import uuid
from pathlib import Path

import httpx
import pytest
from playwright.sync_api import Page, expect

from omnigent.entities import MessageData, NewConversationItem
from omnigent.entities.conversation import FAILURE_WATCH_ORIGIN
from omnigent.stores.conversation_store import PENDING_INPUT_RESPONSE_ID, STARTUP_LABEL
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from tests._helpers.session import post_session_bundle
from tests.e2e_ui.conftest import _build_hello_world_bundle, _server_state, seed_committed_items

_SCREENSHOTS = Path("/ephemeral/omni-agents/context-layer-engineer/scratch-t450/shots")
_NOTE = (
    "[System: Hand-off not started after 237 min]\n"
    "The agent hasn't started it 237 min after this chat handed it over, so it's "
    "flagged Stuck.\n\n"
    "<<<HANDED_OFF_TASK\nFix the chat bubble\nHANDED_OFF_TASK>>>\n\n"
    "Tell the person now, in a line or two."
)
_OWN = "stall-nudge-own-queued-9a4c keep this one"

_DESKTOP = {"width": 1440, "height": 900}
_PHONE = {"width": 390, "height": 844}


def _queued_item(text: str, origin: str | None) -> NewConversationItem:
    """A saved input the server is still holding for an offline session."""
    return NewConversationItem(
        type="message",
        response_id=PENDING_INPUT_RESPONSE_ID,
        stable_id=uuid.uuid4().hex,
        status="in_progress",
        data=MessageData(
            role="user",
            content=[{"type": "input_text", "text": text}],
            **({"origin": origin} if origin is not None else {}),
        ),
    )


@pytest.mark.parametrize(
    "viewport",
    [pytest.param(_DESKTOP, id="desktop"), pytest.param(_PHONE, id="phone")],
)
def test_queued_stall_nudge_for_an_offline_session_is_not_the_persons_bubble(
    page: Page, live_server: str, viewport: dict[str, int]
) -> None:
    # No runner is bound, so the session is offline and its inputs stay queued.
    created = post_session_bundle(
        httpx.post,
        f"{live_server}/v1/sessions",
        _build_hello_world_bundle(),
        timeout=30.0,
    )
    created.raise_for_status()
    session_id = str(created.json()["session_id"])
    try:
        # A session still waiting on its agent keeps what is saved for it in the queue.
        SqlAlchemyConversationStore(str(_server_state["database_uri"])).set_labels(
            session_id, {STARTUP_LABEL: "pending"}
        )
        seed_committed_items(
            session_id,
            [_queued_item(_NOTE, FAILURE_WATCH_ORIGIN), _queued_item(_OWN, None)],
        )
        page.set_viewport_size(viewport)
        page.goto(f"{live_server}/c/{session_id}")

        # The person's own queued message is up once the queue has hydrated, so the note
        # is checked against a rendered transcript rather than an empty one.
        user_bubbles = page.locator('[data-testid="message-bubble"][data-role="user"]')
        own = user_bubbles.filter(has_text=_OWN)
        expect(own).to_have_count(1, timeout=30_000)
        expect(own.get_by_test_id("message-waiting")).to_be_visible()

        # Like the delivered note, the queued one is never the person's bubble, nor its raw
        # prompt and markup. The note is left out of the transcript while the stuck line covers it.
        expect(user_bubbles.filter(has_text="Hand-off not started")).to_have_count(0)
        expect(page.get_by_test_id("system-message")).to_have_count(0)
        expect(page.get_by_text("HANDED_OFF_TASK")).to_have_count(0)
        expect(page.get_by_text("Tell the person now")).to_have_count(0)

        name = "desktop" if viewport["width"] >= 768 else "phone"
        _SCREENSHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(
            path=_SCREENSHOTS / f"queued-stall-nudge-{name}.png", animations="disabled"
        )
    finally:
        httpx.delete(f"{live_server}/v1/sessions/{session_id}", timeout=10.0)
