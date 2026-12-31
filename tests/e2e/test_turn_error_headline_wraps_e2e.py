"""E2E: a failed turn's banner shows its whole headline, cause and action, on a phone and
on a desktop, without the person expanding it.

Starts a real ``omnigent server`` subprocess serving a built web UI, seeds a chat whose
turns failed, and reads the banners in Chrome.
"""

from __future__ import annotations

from playwright.sync_api import expect, sync_playwright

from omnigent.entities import ErrorData, MessageData, NewConversationItem
from omnigent.runner.launch_failure import model_unavailable_message
from omnigent.server.auth import LEVEL_OWNER
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.permission_store.sqlalchemy_store import SqlAlchemyPermissionStore
from tests.e2e.test_omni_agent_share_button_e2e import (  # noqa: F401 — the fixture
    _CHROME,
    pytestmark,
    ui_server,
)
from tests.server.routes.test_factory_identity_sessions import ALICE, IDENTITY_AGENT_ID

CREDENTIALS_HEADLINE = (
    "The model provider didn't accept the agent's credentials. Sign in again on the host,"
    " then retry."
)
MODEL_HEADLINE = model_unavailable_message("Opus 5.6", "Opus 5.5")
#: A retryable failure, so its banner shows Retry: beside the headline on a desktop, below it
#: on a phone.
RETRY_HEADLINE = (
    "The model provider didn't accept the agent's request in time. Wait a moment, then retry."
)
HEADLINES = (CREDENTIALS_HEADLINE, MODEL_HEADLINE, RETRY_HEADLINE)
#: The headline's line height (``leading-6``), in CSS pixels.
LINE_HEIGHT = 24


def _failed_chat(db_uri: str) -> str:
    conversations = SqlAlchemyConversationStore(db_uri)
    chat = conversations.create_conversation(title="Failed turns", agent_id=IDENTITY_AGENT_ID)
    permissions = SqlAlchemyPermissionStore(db_uri)
    permissions.ensure_user(ALICE)
    permissions.grant(ALICE, chat.id, LEVEL_OWNER)
    items = []
    for turn, error in (
        ("one", ErrorData(source="llm", code="provider_auth_failed", message="401 Unauthorized")),
        (
            "two",
            ErrorData(
                source="llm",
                code="model_unavailable",
                message="404 model not found",
                title=MODEL_HEADLINE,
            ),
        ),
        (
            "three",
            ErrorData(
                source="llm",
                code="connection_error",
                message="Connection reset by peer",
                title=RETRY_HEADLINE,
            ),
        ),
    ):
        items += [
            NewConversationItem(
                response_id=turn,
                type="message",
                data=MessageData(role="user", content=[{"type": "input_text", "text": "Hi"}]),
            ),
            NewConversationItem(response_id=turn, type="error", data=error),
        ]
    conversations.append(chat.id, items)
    return chat.id


def test_a_failed_turns_headline_reads_in_full_on_a_phone_and_a_desktop(
    ui_server: tuple[str, str],  # noqa: F811 — the imported fixture
) -> None:
    base_url, db_uri = ui_server
    chat = _failed_chat(db_uri)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            channel="chrome", executable_path=_CHROME, args=["--no-sandbox"]
        )
        try:
            for viewport in ({"width": 390, "height": 844}, {"width": 1440, "height": 900}):
                context = browser.new_context(
                    base_url=base_url,
                    extra_http_headers={"X-Forwarded-Email": ALICE},
                    viewport=viewport,
                )
                page = context.new_page()
                page.goto(f"/c/{chat}", wait_until="domcontentloaded")
                headlines = page.get_by_test_id("error-headline")
                expect(headlines).to_have_count(len(HEADLINES), timeout=30_000)
                for index, text in enumerate(HEADLINES):
                    headline = headlines.nth(index)
                    expect(headline).to_have_text(text)
                    # Nothing is cut off: the text fits its box rather than overflowing it.
                    clipped = headline.evaluate(
                        "el => el.scrollWidth > el.clientWidth"
                        " || el.scrollHeight > el.clientHeight"
                    )
                    assert not clipped, (viewport, text)
                if viewport["width"] == 390:
                    # A phone wraps each sentence onto two or three lines: not cut to one,
                    # and not squeezed into a narrow column four or more lines tall.
                    pills = page.get_by_test_id("error-pill")
                    expect(
                        pills.nth(2).get_by_role("button", name="Retry", exact=True)
                    ).to_be_visible()
                    for index, text in enumerate(HEADLINES):
                        box = headlines.nth(index).bounding_box()
                        assert box is not None, text
                        lines = round(box["height"] / LINE_HEIGHT)
                        assert 2 <= lines <= 3, (text, box)
                else:
                    # On a desktop Retry shares the headline's row and still leaves it room.
                    for index, text in enumerate(HEADLINES):
                        box = headlines.nth(index).bounding_box()
                        assert box is not None, text
                        assert round(box["height"] / LINE_HEIGHT) <= 2, (text, box)
                context.close()
        finally:
            browser.close()
