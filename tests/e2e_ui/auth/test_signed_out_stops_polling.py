"""A page whose sign-in the server refuses stops asking the server.

On a server with no login page to send the user to, the shell used to keep every
poller, retry and stream reconnect going against 401s for as long as the tab
stayed open, so a forgotten tab kept loading the server. Once the refusal is
confirmed, the page shows its signed-out state and goes quiet.
"""

from __future__ import annotations

import pytest
from playwright.sync_api import Page, expect

pytestmark = pytest.mark.min_server_version("0.23.0")

# Long enough for any interval poller and paced retry to have fired again.
_QUIET_WINDOW_S = 50.0


def _is_api(url: str) -> bool:
    return "/v1/" in url


def test_a_refused_sign_in_stops_the_pages_requests(page: Page, live_server: str) -> None:
    page.goto(live_server)
    expect(page.get_by_test_id("sidebar-agents")).to_be_visible(timeout=30_000)

    page.route("**/v1/**", lambda route: route.fulfill(status=401, json={"user_id": None}))
    sockets: list[str] = []
    page.on("websocket", lambda ws: sockets.append(ws.url))

    expect(page.get_by_text("You're signed out.")).to_be_visible(timeout=_QUIET_WINDOW_S * 1000)
    expect(page.get_by_role("button", name="Sign in again")).to_be_visible()

    after: list[str] = []
    page.on("request", lambda request: _is_api(request.url) and after.append(request.url))
    sockets.clear()
    page.wait_for_timeout(_QUIET_WINDOW_S * 1000)
    assert after == [], after
    assert sockets == [], sockets
