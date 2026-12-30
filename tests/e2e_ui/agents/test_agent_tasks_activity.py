"""E2E: a created agent's Tasks panel has the Tasks page's Show, Filter, Sort and Display row.

Real multi-user server and SPA. The owner makes an agent, opens it (which turns its
board on) and shares it with a teammate as Editor; each of them asks it for a task.
The owner's Show menu's Everything I can see lists both tasks with who asked. The
teammate's lists only what they can see, so never the owner's request.
"""

from __future__ import annotations

import os
import re
import uuid
from collections.abc import Iterator
from pathlib import Path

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
_TEAMMATE_EMAIL = "riley@ui.test"
_TEAMMATE = {"X-Forwarded-Email": _TEAMMATE_EMAIL}
_DESKTOP = {"width": 1400, "height": 900}


@pytest.fixture(scope="module")
def multi_user_server(
    built_spa: None,
    mock_llm_server_url: str,
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[MultiUserServer]:
    server_tmp = tmp_path_factory.mktemp("e2e_ui_agent_tasks_activity")
    yield from spawn_multi_user_server(
        mock_llm_server_url, server_tmp, extra_server_env={"OMNIGENT_FEATURES": "factory"}
    )


def _call(method: str, url: str, headers: dict[str, str], **kwargs: object) -> httpx.Response:
    resp = httpx.request(method, url, headers=headers, timeout=30.0, **kwargs)  # type: ignore[arg-type]
    resp.raise_for_status()
    return resp


@pytest.mark.timeout(300)
def test_owner_sees_everyones_tasks_and_an_editor_only_their_own(
    browser: Browser, multi_user_server: MultiUserServer
) -> None:
    server = multi_user_server
    base = server.base_url
    name = f"Release helper {uuid.uuid4().hex[:6]}"
    agent_id = _call(
        "POST",
        f"{base}/v1/omni-agents",
        _OWNER,
        json={"name": name, "description": "Answers questions about the release."},
    ).json()["id"]
    with user_page(browser, headers=_OWNER, viewport=_DESKTOP) as page:
        # The page loads before the agent's first visit turns its board on, as it does
        # for someone who has just made it.
        page.goto(server.public_url)
        row = page.get_by_test_id("sidebar-agents").get_by_test_id(f"sidebar-agent-{agent_id}")
        expect(row).to_be_visible(timeout=30_000)
        # Opening the agent turns its board on; sharing and spend live on that board.
        _call("GET", f"{base}/v1/omni-agents/{agent_id}/thread", _OWNER)
        # The teammate signs in once, so the server knows them.
        _call("GET", f"{base}/v1/me", _TEAMMATE)
        _call(
            "PUT",
            f"{base}/v1/projects/{agent_id}/factory/shares/{_TEAMMATE_EMAIL}",
            _OWNER,
            json={"level": "editor"},
        )
        tickets = f"{base}/v1/projects/{agent_id}/tickets"
        _call("POST", tickets, _OWNER, json={"title": "Draft the release notes"})
        _call("POST", tickets, _TEAMMATE, json={"title": "Check the upgrade guide"})

        teammates_all = _call(
            "GET",
            f"{base}/v1/factory/tasks",
            _TEAMMATE,
            params={"project": agent_id, "filter": "all"},
        ).json()["data"]
        assert [task["title"] for task in teammates_all] == ["Check the upgrade guide"]
        row.click()
        panel = page.get_by_test_id("agent-tasks-panel")
        expect(panel).to_be_visible(timeout=60_000)
        expect(panel.get_by_test_id("agent-tasks-show")).to_contain_text("Mine")
        expect(panel.get_by_test_id("agent-tasks-display")).to_be_visible()
        expect(panel.get_by_test_id("agent-task-filters")).to_have_count(0)

        panel.get_by_test_id("agent-tasks-show").click()
        page.get_by_role("menuitemradio", name="Everything I can see").click()
        rows = panel.get_by_test_id(re.compile(r"^global-task-"))
        expect(rows.filter(has_text="Draft the release notes")).to_have_attribute(
            "title", re.compile("requested by you")
        )
        expect(rows.filter(has_text="Check the upgrade guide")).to_have_attribute(
            "title", re.compile("requested by Riley")
        )
        if shots := os.environ.get("AGENT_TASKS_SCREENSHOT_DIR"):
            page.screenshot(path=str(Path(shots) / "agent-tasks-activity-owner.png"))

    with user_page(browser, headers=_TEAMMATE, viewport=_DESKTOP) as page:
        page.goto(server.public_url)
        page.get_by_test_id(f"sidebar-agent-{agent_id}").click()
        panel = page.get_by_test_id("agent-tasks-panel")
        expect(panel).to_be_visible(timeout=60_000)
        expect(panel.get_by_text("Check the upgrade guide")).to_be_visible()
        panel.get_by_test_id("agent-tasks-show").click()
        page.get_by_role("menuitemradio", name="Everything I can see").click()
        expect(panel.get_by_test_id("agent-tasks-show")).to_contain_text("All")
        expect(panel.get_by_text("Check the upgrade guide")).to_be_visible()
        expect(panel.get_by_text("Draft the release notes")).to_have_count(0)
