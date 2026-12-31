"""A new agent's name and icon, picked before its first message, and its icon changed later.

Real server with a runner, built web app. Nothing is saved until the first message;
the picks then stick through the agent's first turn, and a later icon change from the
nav menu or Agent settings survives a reload.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from playwright.sync_api import Page, expect

from tests._helpers.host import isolated_host

_DESKTOP = {"width": 1280, "height": 800}
_PHONE = {"width": 390, "height": 844}
_MESSAGE = "Watch Omnigent PagerDuty alerts and investigate each one"


def _agents(live_server: str) -> dict[str, dict[str, Any]]:
    response = httpx.get(f"{live_server}/v1/omni-agents", timeout=20)
    response.raise_for_status()
    return {agent["id"]: agent for agent in response.json()["data"]}


@pytest.fixture
def online_host(live_server: str, mock_llm_server_url: str, tmp_path: Path) -> Iterator[str]:
    """An ``omnigent host`` daemon on the mock LLM; yields its host id once online."""
    with (
        httpx.Client(base_url=live_server) as client,
        isolated_host(
            tmp_path / "host",
            live_server,
            env={
                "OPENAI_BASE_URL": f"{mock_llm_server_url}/v1",
                "OPENAI_API_KEY": "mock-key",
            },
        ) as host,
    ):
        host.wait_online(client, timeout=90, poll_interval=1)
        yield host.host_id


def _screenshot(page: Page, name: str) -> None:
    folder = os.environ.get("OMNIGENT_E2E_SCREENSHOT_DIR")
    if folder:
        # A popover still fading in would read as half-drawn.
        # A spinner never finishes, and a cancelled fade rejects, so neither holds the shot.
        page.evaluate(
            "Promise.allSettled(document.getAnimations()"
            ".filter((a) => a.effect?.getComputedTiming().iterations !== Infinity)"
            ".map((a) => a.finished))"
        )
        page.screenshot(path=str(Path(folder) / f"{name}.png"))


def _pick_name_and_icon(page: Page, name: str, icon: str, shot: str) -> None:
    page.get_by_test_id("new-agent-name").click()
    field = page.get_by_test_id("new-agent-name-input")
    field.fill(name)
    field.press("Enter")
    expect(page.get_by_role("heading", name=name)).to_be_visible()
    page.get_by_test_id("new-agent-icon").click()
    expect(page.get_by_test_id("new-agent-icon-palette")).to_be_visible()
    _screenshot(page, shot)
    page.get_by_test_id("new-agent-icon-palette").get_by_role("button", name=icon).click()
    expect(page.get_by_test_id("new-agent-icon-palette")).to_have_count(0)


@pytest.mark.sidebar_product_default
def test_a_picked_name_and_icon_make_the_agent_and_its_icon_changes_later(
    page: Page, live_server: str, online_host: str
) -> None:
    before = _agents(live_server)
    page.set_viewport_size(_DESKTOP)
    page.goto(f"{live_server}/inbox")
    page.get_by_test_id("sidebar-agents-new").click()
    expect(page.get_by_test_id("agent-landing")).to_be_visible()
    # Its header reads as its chat's will, before the chat exists.
    title = page.get_by_test_id("header-title-slot").get_by_test_id("agent-chat-title")
    expect(title).to_have_text("New agent· private to you")
    _screenshot(page, "new-agent-unpicked-desktop")
    _pick_name_and_icon(page, "Pager Pal", "ducky", "new-agent-palette-desktop")
    # Picking saves nothing until the first message.
    assert _agents(live_server).keys() == before.keys()
    expect(title).to_have_text("Pager Pal· private to you")
    page.get_by_test_id("new-chat-landing-input").fill(_MESSAGE)
    _screenshot(page, "new-agent-picked-desktop")

    page.get_by_test_id("new-chat-landing-submit").click()

    expect(page).to_have_url(re.compile(r"/c/[^/?]+$"), timeout=60_000)
    created = {k: v for k, v in _agents(live_server).items() if k not in before}
    assert len(created) == 1, created
    ((agent_id, agent),) = created.items()
    assert (agent["name"], agent["icon"]) == ("Pager Pal", "ducky")
    row = page.get_by_test_id("sidebar-agents").get_by_test_id(f"sidebar-agent-{agent_id}")
    expect(row).to_contain_text("Pager Pal", timeout=30_000)
    expect(page.get_by_test_id("agent-chat-title")).to_contain_text("Pager Pal")
    expect(page.get_by_test_id("agent-chat-title")).to_contain_text("private to you")

    # From the nav's menu.
    row.hover()
    page.get_by_test_id(f"sidebar-agent-{agent_id}-menu").click()
    page.get_by_test_id(f"sidebar-agent-{agent_id}-change-icon").click()
    palette = page.get_by_test_id(f"sidebar-agent-{agent_id}-icon-palette")
    expect(palette.get_by_role("button", name="ducky")).to_have_attribute("aria-pressed", "true")
    _screenshot(page, "agent-change-icon-menu-palette-desktop")
    palette.get_by_role("button", name="pogo").click()
    expect(palette).to_have_count(0)
    _screenshot(page, "agent-icon-changed-from-menu-desktop")
    page.reload()
    expect(page.get_by_test_id(f"sidebar-agent-{agent_id}")).to_be_visible(timeout=30_000)
    assert _agents(live_server)[agent_id]["icon"] == "pogo"

    # From Agent settings.
    page.goto(f"{live_server}/agents/{agent_id}")
    page.get_by_test_id("agent-settings-icon").click()
    page.get_by_test_id("agent-settings-icon-palette").get_by_role("button", name="boo").click()
    expect(page.get_by_test_id("agent-settings-icon-palette")).to_have_count(0)
    page.reload()
    expect(page.get_by_test_id("agent-settings-icon")).to_be_visible(timeout=30_000)
    _screenshot(page, "agent-icon-changed-from-settings-desktop")
    agent = _agents(live_server)[agent_id]
    assert (agent["name"], agent["icon"]) == ("Pager Pal", "boo")


@pytest.mark.sidebar_product_default
def test_an_agent_left_unpicked_still_gets_its_placeholder_and_own_icon(
    page: Page, live_server: str, online_host: str
) -> None:
    before = _agents(live_server)
    page.set_viewport_size(_DESKTOP)
    page.goto(f"{live_server}/?new-agent=1")
    page.get_by_test_id("new-chat-landing-input").fill(_MESSAGE)
    page.get_by_test_id("new-chat-landing-submit").click()
    expect(page).to_have_url(re.compile(r"/c/[^/?]+$"), timeout=60_000)
    created = [agent for key, agent in _agents(live_server).items() if key not in before]
    assert len(created) == 1, created
    # Left for its first turn to name; the mock model may already have renamed it.
    assert created[0]["icon"]


@pytest.mark.sidebar_product_default
def test_phone_picks_a_name_and_icon_before_the_first_message(
    page: Page, live_server: str, online_host: str
) -> None:
    before = _agents(live_server)
    page.set_viewport_size(_PHONE)
    page.goto(f"{live_server}/?new-agent=1")
    expect(page.get_by_test_id("new-chat-landing-input")).to_be_visible(timeout=30_000)
    _screenshot(page, "new-agent-unpicked-phone")
    title = page.get_by_test_id("header-title-slot").get_by_test_id("agent-chat-title")
    expect(title).to_have_text("New agent")
    _pick_name_and_icon(page, "Phone Pal", "boo", "new-agent-palette-phone")
    expect(title).to_have_text("Phone Pal")
    page.get_by_test_id("new-chat-landing-input").fill(_MESSAGE)
    _screenshot(page, "new-agent-picked-phone")
    page.get_by_test_id("new-chat-landing-submit").click()
    expect(page).to_have_url(re.compile(r"/c/[^/?]+$"), timeout=60_000)
    created = [agent for key, agent in _agents(live_server).items() if key not in before]
    assert [(agent["name"], agent["icon"]) for agent in created] == [("Phone Pal", "boo")]


@pytest.mark.sidebar_product_default
def test_an_agents_landing_before_its_first_chat_has_its_header(
    page: Page, live_server: str, online_host: str
) -> None:
    page.set_viewport_size(_DESKTOP)
    page.goto(f"{live_server}/inbox")
    page.get_by_test_id("sidebar-agents").get_by_test_id("sidebar-agent-omni").click()
    expect(page).to_have_url(re.compile(r"/\?project=Omni"))
    title = page.get_by_test_id("header-title-slot").get_by_test_id("agent-chat-title")
    expect(title).to_contain_text("Omni", timeout=30_000)
    expect(title).to_contain_text("private to you")
    _screenshot(page, "omni-landing-header-desktop")
