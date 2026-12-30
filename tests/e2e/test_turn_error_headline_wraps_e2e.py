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
                expect(headlines).to_have_count(2, timeout=30_000)
                for index, text in enumerate((CREDENTIALS_HEADLINE, MODEL_HEADLINE)):
                    headline = headlines.nth(index)
                    expect(headline).to_have_text(text)
                    # Nothing is cut off: the text fits its box rather than overflowing it.
                    clipped = headline.evaluate(
                        "el => el.scrollWidth > el.clientWidth"
                        " || el.scrollHeight > el.clientHeight"
                    )
                    assert not clipped, (viewport, text)
                if viewport["width"] == 390:
                    # A phone wraps the sentence onto more lines rather than cutting it.
                    box = headlines.nth(0).bounding_box()
                    assert box is not None and box["height"] > 30, box
                context.close()
        finally:
            browser.close()
