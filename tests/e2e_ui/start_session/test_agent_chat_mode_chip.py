r"""UI journey: an agent's new chat shows the mode it will run in, readable on a phone.

An agent's first chat opens on the new-session page. Its composer used to have
no permission chip at all, so nobody could see or change the mode before the
first send. On a phone, the chip was a bare hand icon that only appeared after
typing.

Real SPA on a spawned server, an agent made through the API, and a real
``omnigent host`` whose Claude Code lists its models.
"""

from __future__ import annotations

import re
import subprocess
import uuid

import httpx
import pytest
from playwright.sync_api import Page, expect

from tests.e2e_ui.start_session.test_agent_first_chat_defaults import (  # noqa: F401
    claude_host,
)

_PHONE = {"width": 390, "height": 844}
_DESKTOP = {"width": 1500, "height": 900}
_TOUCH_TARGET_PX = 44


def _box(page: Page, test_id: str) -> dict[str, float]:
    bounds = page.get_by_test_id(test_id).bounding_box()
    assert bounds is not None, test_id
    return bounds


@pytest.mark.timeout(300)
@pytest.mark.parametrize("viewport", [_DESKTOP, _PHONE], ids=["desktop", "phone"])
def test_an_agents_new_chat_shows_its_mode_on_the_composer(
    viewport: dict[str, int],
    page: Page,
    live_server: str,
    claude_host: subprocess.Popen[str],  # noqa: F811
) -> None:
    name = f"Mode agent {uuid.uuid4().hex[:6]}"
    httpx.post(
        f"{live_server}/v1/omni-agents", json={"name": name}, timeout=15.0
    ).raise_for_status()
    page.set_viewport_size(viewport)
    page.goto(f"{live_server}/?project={name}")
    expect(page.get_by_test_id("new-chat-landing-input")).to_be_visible(timeout=30_000)

    chip = page.get_by_test_id("new-chat-landing-permission-chip")
    label = chip.locator("[data-composer-permission-label]")
    # Visible on an empty composer too, with the word, not just the icon.
    expect(chip).to_be_visible(timeout=30_000)
    expect(label).to_be_visible()
    expect(label).to_have_text("Auto")

    chip_box = _box(page, "new-chat-landing-permission-chip")
    submit_box = _box(page, "new-chat-landing-submit")
    if viewport is _PHONE:
        assert chip_box["height"] >= _TOUCH_TARGET_PX, chip_box
        assert chip_box["width"] >= _TOUCH_TARGET_PX, chip_box
        # The empty input's text starts after the chip, not beneath it, once the
        # input's padding has finished its morph.
        page.wait_for_function(
            """() => {
              const chip = document.querySelector(
                '[data-testid="new-chat-landing-permission-chip"]');
              const input = document.querySelector('[data-testid="new-chat-landing-input"]');
              const textLeft = input.getBoundingClientRect().left
                + parseFloat(getComputedStyle(input).paddingLeft);
              return textLeft >= chip.getBoundingClientRect().right;
            }""",
            timeout=5_000,
        )
    else:
        assert chip_box["height"] == pytest.approx(submit_box["height"], abs=1.0), (
            chip_box,
            submit_box,
        )

    # The mode picked on the chip is the one it then shows.
    chip.click()
    expect(page.get_by_test_id("new-chat-landing-permission-menu")).to_be_visible()
    if viewport is _PHONE:
        # Opening the chip's menu keeps the empty composer compact.
        expect(page.get_by_test_id("new-chat-landing-composer")).to_have_attribute(
            "data-mobile-composer", "collapsed"
        )
    page.get_by_test_id("new-chat-landing-permission-menu").get_by_role(
        "menuitemradio", name=re.compile(r"^Manual")
    ).click()
    expect(label).to_have_text("Manual")
