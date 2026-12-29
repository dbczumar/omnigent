"""E2E: a created agent's Tasks panel shows its filters and its month's Activity together.

Real multi-user server and SPA. The owner makes an agent, opens it (which turns its
board on) and shares it with a teammate as Editor; each of them asks it for a task.
The owner's panel offers Mine / From my projects / All, lists both tasks under All with
who asked, and shows Activity with "No results yet" and this month's spend. The
teammate gets no All filter and no Activity, and the server refuses them All.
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
def test_owner_sees_filters_and_activity_and_an_editor_sees_neither_all_nor_activity(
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

        refused = httpx.get(
            f"{base}/v1/factory/tasks",
            params={"project": agent_id, "filter": "all"},
            headers=_TEAMMATE,
            timeout=30.0,
        )
        assert refused.status_code == 403, refused.text
        row.click()
        panel = page.get_by_test_id("agent-tasks-panel")
        expect(panel).to_be_visible(timeout=60_000)
        for option in ("mine", "projects", "all"):
            expect(panel.get_by_test_id(f"agent-task-filter-{option}")).to_be_visible()
        activity = panel.get_by_test_id("agent-activity")
        expect(activity).to_be_visible()
        expect(activity.get_by_test_id("agent-activity-summary")).to_have_text("No results yet")
        expect(activity.get_by_test_id("agent-spend")).to_have_text("$0 this month")

        panel.get_by_test_id("agent-task-filter-all").click()
        rows = panel.get_by_test_id(re.compile(r"^global-task-"))
        expect(rows.filter(has_text="Draft the release notes")).to_contain_text("requested by you")
        expect(rows.filter(has_text="Check the upgrade guide")).to_contain_text(
            "requested by Riley"
        )
        if shots := os.environ.get("AGENT_TASKS_SCREENSHOT_DIR"):
            page.screenshot(path=str(Path(shots) / "agent-tasks-activity-owner.png"))

    with user_page(browser, headers=_TEAMMATE, viewport=_DESKTOP) as page:
        page.goto(server.public_url)
        page.get_by_test_id(f"sidebar-agent-{agent_id}").click()
        panel = page.get_by_test_id("agent-tasks-panel")
        expect(panel).to_be_visible(timeout=60_000)
        expect(panel.get_by_test_id("agent-task-filter-mine")).to_be_visible()
        expect(panel.get_by_test_id("agent-task-filter-all")).to_have_count(0)
        expect(panel.get_by_text("Check the upgrade guide")).to_be_visible()
        expect(panel.get_by_test_id("agent-activity")).to_have_count(0)
