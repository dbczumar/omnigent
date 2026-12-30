"""UI e2e: the "Skip to content" link is the first Tab stop and can be seen once focused.

The link sits in the shell beside the sidebar, which is a positioned sibling with an
opaque background, so jsdom can't tell whether it paints over the link. This checks
the real browser: the link comes first in Tab order, nothing covers it once focused, and pressing
Enter moves focus to the page's main content.
"""

from __future__ import annotations

from playwright.sync_api import Page, expect

# Hit-tests the focused link's centre, so a sibling painted on top of it fails.
_LINK_ON_TOP_JS = """
() => {
  const link = document.querySelector('[data-testid="skip-to-content"]');
  if (document.activeElement !== link) return "lost focus";
  const r = link.getBoundingClientRect();
  const hit = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
  return link === hit || link.contains(hit) ? "on top" : "covered";
}
"""

_FIRST_TAB_STOP_JS = """
() => {
  const focusable = 'a[href], button, input, select, textarea, [tabindex]';
  const first = [...document.querySelectorAll(focusable)].find(
    (el) => el.tabIndex >= 0 && !el.disabled && el.getClientRects().length > 0,
  );
  return first?.dataset.testid ?? first?.outerHTML.slice(0, 80);
}
"""


def test_skip_link_is_first_tab_stop_seen_on_top_and_jumps_to_main(
    page: Page, live_server: str
) -> None:
    page.goto(live_server)
    expect(page.get_by_test_id("sidebar-search-button")).to_be_visible(timeout=30_000)

    # The page focuses its composer on load, and Chrome resumes Tab from the last focus,
    # so check the order directly and then focus the link as the first Tab would.
    assert page.evaluate(_FIRST_TAB_STOP_JS) == "skip-to-content"
    link = page.get_by_test_id("skip-to-content")
    link.focus()
    expect(link).to_be_focused()
    expect(link).to_be_in_viewport()
    assert page.evaluate(_LINK_ON_TOP_JS) == "on top"

    page.keyboard.press("Enter")
    expect(page.locator("#main-content")).to_be_focused()
