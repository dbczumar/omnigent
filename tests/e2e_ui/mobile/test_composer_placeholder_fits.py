r"""UI journey: on a phone, the composer's hint reads in full beside the mode chip.

The mode chip on a phone carries its label ("Auto", "Manual"), which leaves the
empty input narrow. The longer hints used to be cut mid-letter there ("Describe
a tas", "Send a follo"). A phone now shows a short hint, and a hint that still
doesn't fit ends in an ellipsis.

Real SPA on a spawned server and a real ``omnigent host`` whose Claude Code
answers from the mock LLM.
"""

from __future__ import annotations

import os
import re
import subprocess

import pytest
from playwright.sync_api import Locator, Page, expect

from tests._helpers.polling import poll_until
from tests.e2e_ui.start_session.test_agent_first_chat_defaults import (  # noqa: F401
    claude_host,
)

_PHONE = {"width": 390, "height": 844}

# getAnimations() flushes style first, so a transition the collapse just set off counts.
_TRANSITIONS_DONE_JS = """el => el.closest("[data-mobile-composer]")
  .getAnimations({ subtree: true })
  .every(a => !(a instanceof CSSTransition) || a.playState === "finished")"""

# The collapsed composer draws its hint as one line of text over the input.
_HINT_JS = """el => {
  const card = el.closest("[data-mobile-composer]");
  const hint = card.querySelector("[data-composer-collapsed-hint]");
  if (!hint) return { composer: card.getAttribute("data-mobile-composer"), hint: null };
  const style = getComputedStyle(hint);
  const box = hint.getBoundingClientRect();
  const buttons = [...card.querySelectorAll("button")]
    .map(b => b.getBoundingClientRect())
    .filter(r => r.width > 0 && r.bottom > box.top && r.top < box.bottom);
  return {
    composer: card.getAttribute("data-mobile-composer"),
    hint: hint.textContent,
    shown: style.display !== "none" && box.width > 0,
    fits: hint.scrollWidth <= hint.clientWidth,
    ellipsis: style.textOverflow === "ellipsis" && style.whiteSpace === "nowrap",
    buttonsBeside: buttons.length,
    clear: buttons.every(r => r.right <= box.left + 0.5 || r.left >= box.right - 0.5),
    nativeHint: getComputedStyle(el, "::placeholder").color,
  };
}"""


def _assert_hint_reads_in_full(input_box: Locator, expected: str, *, may_trim: bool) -> None:
    expect(input_box).to_have_attribute("placeholder", expected)
    # An empty composer collapses to one row once nothing in it has focus.
    input_box.page.evaluate("() => document.activeElement?.blur()")
    composer = input_box.locator("xpath=ancestor::*[@data-mobile-composer][1]")
    expect(composer).to_have_attribute("data-mobile-composer", "collapsed")
    # The input area's padding morphs in as the composer collapses; measure once it lands.
    poll_until(lambda: input_box.evaluate(_TRANSITIONS_DONE_JS), timeout_s=5, interval_s=0.05)
    hint = input_box.evaluate(_HINT_JS)
    assert hint["composer"] == "collapsed", hint
    assert hint["hint"] == expected, hint
    shot_dir = os.environ.get("E2E_SCREENSHOT_DIR")
    if shot_dir:
        input_box.page.screenshot(
            path=f"{shot_dir}/hint-{expected[:3]}-{len(os.listdir(shot_dir))}.png"
        )
    # The input's own hint is hidden, so the hint is drawn once, in one line.
    assert hint["shown"], hint
    assert hint["nativeHint"] == "rgba(0, 0, 0, 0)", hint
    # It reads in full, or (only where a hint is allowed to be trimmed) ends in an
    # ellipsis, and it overlaps neither the mode chip nor the buttons on its right.
    assert hint["fits"] or (may_trim and hint["ellipsis"]), hint
    assert hint["buttonsBeside"] >= 2, hint
    assert hint["clear"], hint


def _pick_mode(page: Page, chip: Locator, menu_test_id: str, mode: str) -> None:
    chip.click()
    menu = page.get_by_test_id(menu_test_id)
    expect(menu).to_be_visible()
    menu.get_by_role("menuitemradio", name=re.compile(rf"^{mode}")).click()
    expect(chip.locator("[data-composer-permission-label]")).to_have_text(mode)
    # The closing menu hands focus back to the chip; let it, then look away.
    expect(menu).to_be_hidden()
    page.wait_for_timeout(300)


@pytest.mark.timeout(300)
def test_the_phone_composer_hint_reads_in_full_in_both_modes(
    page: Page,
    live_server: str,
    claude_host: subprocess.Popen[str],  # noqa: F811
) -> None:
    page.set_viewport_size(_PHONE)
    page.goto(f"{live_server}/")
    landing = page.get_by_test_id("new-chat-landing-input")
    expect(landing).to_be_visible(timeout=30_000)
    landing_chip = page.get_by_test_id("new-chat-landing-permission-chip")
    expect(landing_chip).to_be_visible(timeout=30_000)

    # The wider "Manual" label leaves room for "Ask anyth…" at this width.
    for mode, may_trim in (("Auto", False), ("Manual", True)):
        _pick_mode(page, landing_chip, "new-chat-landing-permission-menu", mode)
        _assert_hint_reads_in_full(landing, "Ask anything…", may_trim=may_trim)

    landing.fill("Say hello")
    submit = page.get_by_test_id("new-chat-landing-submit")
    expect(submit).to_be_enabled(timeout=30_000)
    submit.click()
    expect(page).to_have_url(re.compile(r"/c/(?!temp:)[^/?#]+"), timeout=60_000)

    # After a send, the chat's hint fits too, whether or not the turn is still running.
    reply = page.get_by_placeholder("Reply…")
    expect(reply).to_be_visible(timeout=60_000)
    _assert_hint_reads_in_full(reply, "Reply…", may_trim=False)
