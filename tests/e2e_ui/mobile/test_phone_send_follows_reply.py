"""On a phone, a reply you just asked for streams into view, and "↓" stays off the text.

Real server, built web app, 390x844 touch. After Send the composer shrinks back
to one line; that must not read as the reader scrolling up and drop the follow
on the streaming reply. Scrolled back, the jump control docks on the composer's
edge over an opaque band rather than floating on message text.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest
from playwright.sync_api import Page, expect

from tests.e2e_ui.chat.test_transcript_scroll_stability import _NEWEST_REPLY, _seed_turns
from tests.e2e_ui.conftest import configure_mock_llm

_PHONE = pytest.mark.browser_context_args(
    viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True
)
# Long enough to grow the composer to several lines before it clears on Send.
_PROMPT = "Plan the launch for me. " + "Include risks, owners and dates for each step. " * 6
_REPLY = "## Launch plan\n\n" + "\n\n".join(
    f"Step {n}: replyword{n:02d} " + "and more words to fill the line " * 4 for n in range(30)
)

# Each frame: the reply's top, the visible bottom above the composer, and the
# distance left to the scroll end.
_TRACK = """
() => {
  const log = document.querySelector('[role="log"]');
  let el = null;
  log.querySelectorAll('*').forEach((c) => {
    if (c.scrollHeight > c.clientHeight + 4 && (!el || c.scrollHeight > el.scrollHeight)) el = c;
  });
  el = el || log;
  el.setAttribute('data-pw-scroller', '1');
  const surface = document.querySelector('[data-chat-surface]');
  window.__frames = [];
  const tick = () => {
    const composer =
      parseFloat(getComputedStyle(surface).getPropertyValue('--session-composer-height')) || 0;
    const viewport = el.getBoundingClientRect();
    const reply = [...el.querySelectorAll('[data-testid="assistant-text-section"]')]
      .find((s) => s.textContent.includes('Launch plan'));
    window.__frames.push({
      replyTop: reply ? reply.getBoundingClientRect().top : null,
      visibleTop: viewport.top,
      visibleBottom: viewport.bottom - composer,
      gap: el.scrollHeight - el.clientHeight - el.scrollTop,
      composer,
      done: !!reply && reply.textContent.includes('replyword29'),
    });
    requestAnimationFrame(tick);
  };
  requestAnimationFrame(tick);
}
"""

# Text line boxes in the transcript that the reader can see above the dock.
_TEXT_UNDER = """
(button) => {
  const dock = document.querySelector('[data-testid="conversation-scroll-dock"]');
  const visibleBottom = dock.getBoundingClientRect().top;
  const b = button.getBoundingClientRect();
  const log = document.querySelector('[role="log"]');
  const walker = document.createTreeWalker(log, NodeFilter.SHOW_TEXT);
  const hits = [];
  while (walker.nextNode()) {
    const node = walker.currentNode;
    if (!node.textContent.trim() || dock.contains(node)) continue;
    const range = document.createRange();
    range.selectNodeContents(node);
    for (const r of range.getClientRects()) {
      const visible = Math.min(r.bottom, visibleBottom) - r.top;
      if (visible <= 0) continue;
      const overlaps =
        r.left < b.right && r.right > b.left && r.top < b.bottom && r.bottom > b.top;
      if (overlaps) hits.push(node.textContent.slice(0, 40));
    }
  }
  return hits;
}
"""


def _screenshot(page: Page, name: str) -> None:
    folder = os.environ.get("OMNIGENT_E2E_SCREENSHOT_DIR")
    if folder:
        page.screenshot(path=str(Path(folder) / f"{name}.png"))


@_PHONE
@pytest.mark.timeout(300)
def test_phone_send_brings_the_reply_into_view_and_jump_stays_off_text(
    page: Page, seeded_session: tuple[str, str], mock_llm_server_url: str
) -> None:
    base_url, session_id = seeded_session
    _seed_turns(session_id)
    configure_mock_llm(
        mock_llm_server_url,
        [{"text": _REPLY, "stream": True, "chunk_delay": 0.03}],
        key="phone-send-follow",
        match="Plan the launch",
    )
    page.goto(f"{base_url}/c/{session_id}")
    expect(page.get_by_text(_NEWEST_REPLY).first).to_be_visible(timeout=30_000)
    page.evaluate(_TRACK)

    page.get_by_label("Message the agent").fill(_PROMPT)
    page.get_by_role("button", name="Send", exact=True).click()
    page.wait_for_function(
        "() => window.__frames.some("
        "(f) => f.replyTop !== null && f.replyTop < f.visibleBottom - 40)",
        timeout=60_000,
    )
    _screenshot(page, "phone-reply-in-view")
    page.wait_for_function("() => window.__frames.at(-1).done", timeout=60_000)
    page.wait_for_timeout(500)  # custom-lint: disable=sleep-then-assert -- settle the last frame

    frames: list[dict[str, Any]] = page.evaluate("() => window.__frames")
    # The composer grew with the prompt and shrank back after Send, the case that broke the follow.
    assert max(f["composer"] for f in frames) > frames[-1]["composer"] + 20, frames[-1]
    seen = [f for f in frames if f["replyTop"] is not None]
    # The reply's start came into view above the composer without a tap...
    assert any(f["visibleTop"] <= f["replyTop"] < f["visibleBottom"] - 40 for f in seen), seen[:5]
    # ...and the view kept following it to its last line.
    assert frames[-1]["gap"] <= 2, frames[-1]
    expect(page.get_by_test_id("conversation-scroll-button")).to_have_count(0)

    # Scrolled back into the reply, "↓" docks on the composer edge, off the text.
    page.evaluate(
        "() => { const el = document.querySelector('[data-pw-scroller]');"
        " el.scrollTop = el.scrollHeight - el.clientHeight - 900; }"
    )
    button = page.get_by_test_id("conversation-scroll-button")
    expect(button).to_be_visible(timeout=10_000)
    expect(button).to_have_accessible_name("Jump to latest")
    assert button.evaluate(_TEXT_UNDER) == []
    _screenshot(page, "phone-jump-docked")

    button.tap()
    expect(button).to_have_count(0, timeout=10_000)
