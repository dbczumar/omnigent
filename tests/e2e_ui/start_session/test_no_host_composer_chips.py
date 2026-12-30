"""E2E: with no host selected, the composer has no icon-only chips.

The host chip says what to do in text, and the permission chip, which has no
mode to offer until a host is picked, is not shown. On a phone, the heading
doesn't trail off into the hidden folder chip.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest
from playwright.sync_api import Page, Route, expect


def _no_hosts(route: Route) -> None:
    # Other tests on the shared server may leave hosts online, so this page
    # sees an empty host list to reach the no-host state deterministically.
    if route.request.method != "GET":
        route.continue_()
        return
    route.fulfill(status=200, content_type="application/json", body=json.dumps({"hosts": []}))


def test_no_host_composer_labels_the_host_chip_and_hides_permission(
    page: Page, live_server: str
) -> None:
    """The no-host composer shows a labeled host chip and no permission chip."""
    page.route(re.compile(r".*/v1/hosts(\?.*)?$"), _no_hosts)
    page.goto(f"{live_server}/")

    host_chip = page.get_by_test_id("new-chat-landing-host-chip")
    expect(host_chip).to_have_accessible_name(re.compile("No host selected"), timeout=30_000)
    expect(host_chip).to_contain_text("Choose host")
    expect(page.get_by_test_id("new-chat-landing-permission-chip")).to_have_count(0)


@pytest.mark.browser_context_args(
    viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True
)
def test_phone_no_host_heading_is_a_whole_sentence(page: Page, live_server: str) -> None:
    """With no folder chip to finish it, the phone heading doesn't end in "in"."""
    page.route(re.compile(r".*/v1/hosts(\?.*)?$"), _no_hosts)
    page.goto(f"{live_server}/")

    # The phone's host chip is the header's round icon button, named but not labeled.
    expect(page.get_by_test_id("new-chat-landing-host-chip")).to_have_accessible_name(
        re.compile("No host selected"), timeout=30_000
    )
    # Phones greet with the same whole sentence as desktop.
    expect(page.get_by_role("heading", level=1)).to_have_text(
        re.compile(r"^Good (morning|afternoon|evening)\. What should we build\?$")
    )
    expect(page.get_by_test_id("new-chat-landing-workspace-chip")).to_have_count(0)
    if shots := os.environ.get("NO_HOST_SCREENSHOT_DIR"):
        page.screenshot(path=str(Path(shots) / "no-host-phone.png"))
