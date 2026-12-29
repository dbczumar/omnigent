"""The Agents "+" opens an empty agent chat; the agent is made by its first message.

Real server with a runner, built web app, fresh agents list per run. Nothing is
created until a message is sent, and leaving the empty chat leaves no agent.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from playwright.sync_api import Page, expect

from tests._helpers.host import isolated_host

_DESKTOP = {"width": 1280, "height": 800}
_PHONE = {"width": 390, "height": 844}
_PLACEHOLDER = "What should this agent do?"
_MESSAGE = "Watch Omnigent PagerDuty alerts and investigate each one"


def _agent_ids(live_server: str) -> set[str]:
    response = httpx.get(f"{live_server}/v1/omni-agents", timeout=20)
    response.raise_for_status()
    return {agent["id"] for agent in response.json()["data"]}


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
        page.screenshot(path=str(Path(folder) / f"{name}.png"))


@pytest.mark.sidebar_product_default
def test_plus_opens_an_empty_agent_chat_with_a_focused_composer(
    page: Page, live_server: str
) -> None:
    before = _agent_ids(live_server)
    page.set_viewport_size(_DESKTOP)
    page.goto(f"{live_server}/inbox")

    page.get_by_test_id("sidebar-agents-new").click()

    expect(page).to_have_url(re.compile(r"/\?new-agent=1$"))
    expect(page.get_by_role("dialog")).to_have_count(0)
    composer = page.get_by_test_id("new-chat-landing-input")
    expect(composer).to_have_attribute("placeholder", _PLACEHOLDER)
    expect(composer).to_be_focused()
    expect(page.get_by_role("heading", name="New agent")).to_be_visible()
    expect(page.get_by_test_id("sidebar-agents-new")).to_be_visible()
    _screenshot(page, "new-agent-chat-desktop")
    assert _agent_ids(live_server) == before


@pytest.mark.sidebar_product_default
def test_leaving_the_empty_agent_chat_creates_no_agent(page: Page, live_server: str) -> None:
    before = _agent_ids(live_server)
    page.set_viewport_size(_DESKTOP)
    page.goto(f"{live_server}/inbox")
    page.get_by_test_id("sidebar-agents-new").click()
    page.get_by_test_id("new-chat-landing-input").fill("Draft that is never sent")

    page.get_by_test_id("inbox-button").click()

    expect(page).to_have_url(re.compile(r"/inbox$"))
    assert _agent_ids(live_server) == before


@pytest.mark.sidebar_product_default
def test_first_message_creates_one_agent_and_opens_its_chat(
    page: Page, live_server: str, online_host: str
) -> None:
    before = _agent_ids(live_server)
    page.set_viewport_size(_DESKTOP)
    page.goto(f"{live_server}/inbox")
    page.get_by_test_id("sidebar-agents-new").click()
    # A new agent brings its own folder, so the automatic host pick is all it needs.
    expect(page.get_by_test_id("agent-landing")).to_be_visible()
    composer = page.get_by_test_id("new-chat-landing-input")
    composer.fill(_MESSAGE)
    expect(page.get_by_test_id("new-chat-landing-workspace-chip")).to_have_count(0)
    _screenshot(page, "new-agent-greeting-desktop")

    page.get_by_test_id("new-chat-landing-submit").click()

    expect(page).to_have_url(re.compile(r"/c/[^/?]+$"), timeout=60_000)
    created = _agent_ids(live_server) - before
    assert len(created) == 1, created
    (agent_id,) = created
    row = page.get_by_test_id("sidebar-agents").get_by_test_id(f"sidebar-agent-{agent_id}")
    expect(row).to_have_attribute("aria-current", "page", timeout=30_000)


@pytest.mark.sidebar_product_default
def test_phone_empty_agent_chat(page: Page, live_server: str, online_host: str) -> None:
    page.set_viewport_size(_PHONE)
    page.goto(f"{live_server}/?new-agent=1")

    composer = page.get_by_test_id("new-chat-landing-input")
    expect(composer).to_have_attribute("placeholder", _PLACEHOLDER, timeout=30_000)
    expect(page.get_by_role("heading", name="New agent")).to_be_visible()
    _screenshot(page, "new-agent-chat-phone")


def _route_in_app(page: Page, path: str) -> None:
    """Route without a reload, so the page keeps the drafts it holds in memory."""
    page.evaluate(
        "path => { window.history.pushState({}, '', path);"
        " dispatchEvent(new PopStateEvent('popstate')) }",
        path,
    )


@pytest.mark.sidebar_product_default
@pytest.mark.parametrize("viewport", [_DESKTOP, _PHONE], ids=["desktop", "phone"])
def test_an_unsent_new_agent_request_stays_out_of_omnis_composer(
    page: Page, live_server: str, viewport: dict[str, int]
) -> None:
    before = _agent_ids(live_server)
    page.set_viewport_size(viewport)
    page.goto(f"{live_server}/?new-agent=1")
    composer = page.get_by_test_id("new-chat-landing-input")
    expect(composer).to_have_attribute("placeholder", _PLACEHOLDER, timeout=30_000)
    composer.fill("Draft that is never sent")

    _route_in_app(page, "/automations")
    expect(page).to_have_url(re.compile(r"/automations$"))
    _route_in_app(page, "/")

    home = page.get_by_test_id("new-chat-landing-input")
    expect(home).not_to_have_attribute("placeholder", _PLACEHOLDER)
    expect(home).to_have_value("")
    _screenshot(
        page, f"omni-home-after-unsent-new-agent-{'phone' if viewport is _PHONE else 'desktop'}"
    )

    page.goto(f"{live_server}/")
    expect(page.get_by_test_id("new-chat-landing-input")).to_have_value("")

    page.goto(f"{live_server}/?new-agent=1")
    expect(page.get_by_test_id("new-chat-landing-input")).to_have_value("Draft that is never sent")
    assert _agent_ids(live_server) == before
