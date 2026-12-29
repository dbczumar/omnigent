"""Opening the agent-info popover's "Debug details" row, where the session ID,
token usage and versions live, for journeys that read them."""

from __future__ import annotations

from playwright.sync_api import Locator, Page, expect


def open_debug_details(scope: Page | Locator) -> Locator:
    """Open the row under *scope* by keyboard, so a hover-close timer can't race it."""
    debug = scope.get_by_test_id("agent-info-debug")
    expect(debug).to_be_visible()
    if debug.get_attribute("open") is None:
        debug.locator(":scope > summary").press("Enter")
    expect(debug).to_have_attribute("open", "")
    return debug
