"""E2E: an agent's empty chat has its thread's header beside its Tasks.

Real server and SPA at a desktop width. An agent with a long description and no
messages shows its empty chat with its Tasks beside it. The header stops short of the
Tasks, so the description truncates instead of running under their title, and it
carries the thread's Share and right-panel toggle; the toggle hides the Tasks.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator

import httpx
import pytest
from playwright.sync_api import Browser, expect

from tests._helpers.browser import user_page
from tests.e2e_ui.collaboration._multi_user_server import (
    ADMIN_EMAIL,
    MultiUserServer,
    spawn_multi_user_server,
)

_OWNER = {"X-Forwarded-Email": ADMIN_EMAIL}
_DESKTOP = {"width": 1440, "height": 900}
_LONG_DESCRIPTION = (
    "A long-lived assistant that sets up and manages other agents on request, "
    "keeps their settings tidy, and reports back on what each one is doing."
)


@pytest.fixture(scope="module")
def multi_user_server(
    built_spa: None,
    mock_llm_server_url: str,
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[MultiUserServer]:
    server_tmp = tmp_path_factory.mktemp("e2e_ui_agent_landing_header")
    yield from spawn_multi_user_server(
        mock_llm_server_url, server_tmp, extra_server_env={"OMNIGENT_FEATURES": "factory"}
    )


@pytest.mark.timeout(300)
def test_an_empty_agent_chat_header_stops_at_its_tasks_and_has_its_buttons(
    browser: Browser, multi_user_server: MultiUserServer
) -> None:
    server = multi_user_server
    name = f"Agent keeper {uuid.uuid4().hex[:6]}"
    created = httpx.post(
        f"{server.base_url}/v1/omni-agents",
        headers=_OWNER,
        json={"name": name, "description": _LONG_DESCRIPTION},
        timeout=30.0,
    )
    created.raise_for_status()
    agent_id = created.json()["id"]
    with user_page(browser, headers=_OWNER, viewport=_DESKTOP) as page:
        page.goto(server.public_url)
        page.get_by_test_id(f"sidebar-agent-{agent_id}").click()
        tasks = page.get_by_test_id("agent-landing-tasks")
        expect(tasks).to_be_visible(timeout=60_000)
        expect(page.get_by_test_id("agent-landing-area")).to_be_visible()

        title = page.get_by_test_id("header-title-slot")
        expect(title).to_contain_text(name)
        header = page.locator("header.chat-header")
        tasks_box = tasks.bounding_box()
        assert tasks_box is not None
        # The header and its title end where the Tasks begin.
        for element in (header, title):
            box = element.bounding_box()
            assert box is not None
            assert box["x"] + box["width"] <= tasks_box["x"] + 1
        # So the description truncates rather than running on.
        truncated = title.evaluate(
            "el => [...el.querySelectorAll('*')].some(n => n.scrollWidth > n.clientWidth + 1)"
        )
        assert truncated

        expect(page.get_by_role("button", name=f"Share {name}")).to_be_visible()
        page.get_by_role("button", name="Collapse right panel").click()
        expect(tasks).to_be_hidden()
        page.get_by_role("button", name="Expand right panel").click()
        expect(tasks).to_be_visible()
