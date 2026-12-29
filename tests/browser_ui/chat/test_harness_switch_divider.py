"""The divider where a session moved to another harness, in wide and narrow threads."""

from __future__ import annotations

import pytest
from playwright.sync_api import Page, expect

from tests.browser_ui.chat.session_contract import ChatSessionContract, message_item

_SENTENCE = "Switched from Claude Code to Codex · thread, tasks and memory carried over"
_REST = "from Claude Code · thread, tasks and memory carried over"

# One line of the divider's text, with the pill's padding and border; two lines are taller.
_MAX_ROW_PX = 28


# The thread's own width decides, so a tablet has room for the full sentence.
@pytest.mark.parametrize(
    ("width", "full"),
    [(1280, True), (800, True), (640, False), (390, False), (360, False), (320, False)],
    ids=["desktop", "tablet", "narrow", "phone", "small-phone", "smallest-phone"],
)
def test_harness_switch_divider_stays_thin(
    page: Page, chat_session_contract: ChatSessionContract, width: int, full: bool
) -> None:
    """The rule's label fits one line; a narrow thread drops the pill and moves the rest below."""
    chat = chat_session_contract
    chat.set_items(
        [
            message_item("reply", "assistant", "Still in review.", response_id="turn-2"),
            {
                "id": "switch",
                "type": "resource_event",
                "status": "completed",
                "response_id": "harness_switch_1",
                "created_at": 1,
                "event_type": "session.harness.switched",
                "resource_id": "codex-native",
                "resource_type": "harness",
                "resource": {"from_label": "Claude Code", "to_label": "Codex"},
            },
            message_item("prompt", "user", "Where is the fix?", response_id="turn-1"),
        ]
    )
    page.set_viewport_size({"width": width, "height": 844})
    page.goto(chat.url)

    divider = page.get_by_test_id("harness-switch-divider")
    expect(divider).to_be_visible()
    sentence = divider.get_by_text(_SENTENCE, exact=True)
    title = divider.get_by_text("Switched to Codex", exact=True)
    rest = divider.get_by_text(_REST, exact=True)
    pill = divider.locator(".rounded-full")
    if full:
        expect(sentence).to_be_visible()
        expect(title).to_be_hidden()
        expect(rest).to_be_hidden()
        expect(pill).to_have_css("border-top-width", "1px")
    else:
        expect(sentence).to_be_hidden()
        expect(title).to_be_visible()
        expect(rest).to_be_visible()
        expect(pill).to_have_css("border-top-width", "0px")
        # The narrowest phones may wrap the small print; others keep it on one line.
        rest_box = rest.bounding_box()
        assert rest_box is not None
        assert width < 390 or rest_box["height"] <= 20

    row = pill.bounding_box()
    assert row is not None
    assert row["height"] <= _MAX_ROW_PX
    # The dashed rules still show on both sides of the label.
    rules = divider.locator(".border-dashed")
    expect(rules).to_have_count(2)
    for rule in rules.all():
        box = rule.bounding_box()
        assert box is not None
        assert round(box["width"]) >= 24


@pytest.mark.parametrize("width", [320, 390], ids=["smallest-phone", "phone"])
def test_harness_switch_divider_long_harness_name(
    page: Page, chat_session_contract: ChatSessionContract, width: int
) -> None:
    """A long harness name wraps inside the label and keeps both rules on screen."""
    long_name = "An Extremely Long Custom Harness Name"
    chat = chat_session_contract
    chat.set_items(
        [
            {
                "id": "switch",
                "type": "resource_event",
                "status": "completed",
                "response_id": "harness_switch_1",
                "created_at": 1,
                "event_type": "session.harness.switched",
                "resource_id": "custom-harness",
                "resource_type": "harness",
                "resource": {"from_label": "Claude Code", "to_label": long_name},
            },
            message_item("prompt", "user", "Where is the fix?", response_id="turn-1"),
        ]
    )
    page.set_viewport_size({"width": width, "height": 844})
    page.goto(chat.url)

    divider = page.get_by_test_id("harness-switch-divider")
    expect(divider.get_by_text(f"Switched to {long_name}", exact=True)).to_be_visible()
    box = divider.bounding_box()
    assert box is not None
    assert box["x"] >= 0
    assert box["x"] + box["width"] <= width
    assert page.evaluate("document.documentElement.scrollWidth") <= width
    rules = divider.locator(".border-dashed")
    expect(rules).to_have_count(2)
    for rule in rules.all():
        rule_box = rule.bounding_box()
        assert rule_box is not None
        assert round(rule_box["width"]) >= 24
