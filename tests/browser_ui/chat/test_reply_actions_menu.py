"""A reply's Fork and Copy link actions in its "..." menu, on desktop and phone."""

from __future__ import annotations

import pytest
from playwright.sync_api import Page, expect

from tests.browser_ui.chat.session_contract import (
    ChatSessionContract,
    list_payload,
    message_item,
)

_MIN_TOUCH_PX = 44


@pytest.mark.browser_context_args(has_touch=True)
@pytest.mark.parametrize("width", [1280, 390], ids=["desktop", "mobile"])
def test_reply_menu_forks_and_copies_the_link(
    page: Page, chat_session_contract: ChatSessionContract, width: int
) -> None:
    """The row keeps Copy and the time; the menu stays reachable and runs both actions."""
    chat = chat_session_contract
    chat.set_items(
        [
            message_item("reply", "assistant", "The change is ready.", response_id="turn"),
            message_item("prompt", "user", "Is it ready?", response_id="turn"),
        ]
    )
    # The fork dialog reads the source host's folders.
    host = f"/v1/hosts/{chat.session_snapshot()['host_id']}"
    chat.contract.json(f"{host}/filesystem", {"path": "/", "entries": []})
    chat.contract.json(f"{host}/worktrees", list_payload([]))
    page.set_viewport_size({"width": width, "height": 844})
    page.context.grant_permissions(["clipboard-read", "clipboard-write"])
    page.goto(chat.url)

    reply = page.locator('[data-testid="message-bubble"][data-role="assistant"]')
    expect(reply).to_have_count(1)
    reply.hover()
    copy = reply.get_by_role("button", name="Copy", exact=True)
    # By test id: the open desktop menu hides the page from role queries.
    more = reply.get_by_test_id("reply-actions-menu")
    if width < 768 and not more.is_visible():
        reply.get_by_text("The change is ready.").click()
    expect(copy).to_be_visible()
    expect(more).to_be_visible()
    expect(reply.get_by_test_id("fork-from-response")).to_have_count(0)
    expect(reply.get_by_test_id("copy-message-link")).to_have_count(0)

    more.click()
    fork = page.get_by_role("menuitem", name="Fork from here")
    copy_link = page.get_by_role("menuitem", name="Copy link", exact=True)
    expect(fork).to_be_visible()
    # Off the message, the open menu alone keeps the row shown.
    copy_link.hover()
    row = more.locator("xpath=../..")
    expect(row).to_have_css("opacity", "1")
    if width < 768:
        for target in (copy, more, fork, copy_link):
            box = target.bounding_box()
            assert box is not None
            # The menu's opening zoom can leave a sub-pixel difference.
            assert round(box["width"]) >= _MIN_TOUCH_PX
            assert round(box["height"]) >= _MIN_TOUCH_PX

    copy_link.click()
    expect(page.get_by_text("Link copied")).to_be_visible()
    assert page.evaluate("navigator.clipboard.readText()").endswith("?message=turn")
    expect(page.get_by_role("menu")).to_have_count(0)

    if width < 768:
        # Tapping the message to dismiss the menu keeps its row.
        more.tap()
        expect(fork).to_be_visible()
        reply.get_by_text("The change is ready.").tap()
        expect(page.get_by_role("menu")).to_have_count(0)
        expect(more).to_be_visible()

    # The row is still there for a second action.
    reply.hover()
    more.click()
    fork.click()
    dialog = page.get_by_test_id("fork-session-dialog")
    expect(dialog.get_by_text("Fork from this response")).to_be_visible()
    # Closing the menu doesn't pull focus back out of the dialog.
    expect(page.get_by_role("menu")).to_have_count(0)
    expect(dialog.locator(":focus")).to_have_count(1)
