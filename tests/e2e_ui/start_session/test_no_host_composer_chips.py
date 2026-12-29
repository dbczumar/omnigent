"""E2E: with no host selected, the composer has no icon-only chips.

The host chip says what to do in text, and the permission chip, which has no
mode to offer until a host is picked, is not shown.
"""

from __future__ import annotations

import json
import re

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
