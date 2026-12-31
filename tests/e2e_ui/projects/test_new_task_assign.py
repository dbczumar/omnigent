"""New task's Assign to lists what the sidebar does, and a filed task is confirmed in view.

Real server, built web app: the person has an agent and a project whose boards
were never turned on, so the Tasks list doesn't know them. Assign to still
offers both, under Agents then Projects, and says before Create that filing
turns the pick on. Create turns it on, files the task there, confirms it, and
lights the new row up in view, on a desktop and on a phone.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from playwright.sync_api import Locator, Page, expect

from tests._helpers.compat import compat_server_cwd, server_executable, server_pythonpath
from tests._helpers.live_server import isolated_local_server
from tests.e2e_ui.conftest import _BUILD_OUTPUT, _REPO_ROOT

_DESKTOP = pytest.mark.browser_context_args(viewport={"width": 1400, "height": 900})
_PHONE = pytest.mark.browser_context_args(
    viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True
)


@pytest.fixture(scope="module")
def board_server(built_spa: None, tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    """A server with project boards on; yields its URL."""
    root: Path = tmp_path_factory.mktemp("new_task_assign_server")
    with isolated_local_server(
        root,
        env={
            "OMNIGENT_FEATURES": "factory,project_kanban",
            "OMNIGENT_WEB_UI_DIST": str(_BUILD_OUTPUT),
            "PYTHONPATH": server_pythonpath(_REPO_ROOT),
        },
        executable=server_executable(),
        cwd=compat_server_cwd(),
        health_timeout=180.0,
    ) as base_url:
        yield base_url


def _post(base_url: str, path: str, body: dict[str, object]) -> dict[str, object]:
    resp = httpx.post(f"{base_url}{path}", json=body, timeout=20.0)
    resp.raise_for_status()
    return resp.json()


def _titles(base_url: str, project_id: str) -> list[str]:
    resp = httpx.get(f"{base_url}/v1/projects/{project_id}/tickets", timeout=20.0)
    resp.raise_for_status()
    return [ticket["title"] for ticket in resp.json()["data"]]


def _screenshot(page: Page, name: str) -> None:
    folder = os.environ.get("OMNIGENT_E2E_SCREENSHOT_DIR")
    if folder:
        page.screenshot(path=str(Path(folder) / f"{name}.png"))


def _assert_priority_shares_the_pickers_row(dialog: Locator, *, phone: bool) -> None:
    def box(test_id: str) -> dict[str, float]:
        found = dialog.get_by_test_id(test_id).bounding_box()
        assert found is not None, test_id
        return found

    # The date input fills its bordered label from inside the border; the label is what shows.
    date = dialog.get_by_test_id("new-task-target-date").locator("xpath=..").bounding_box()
    assert date is not None
    assign, priority = box("new-task-assign"), box("new-task-priority")
    # A phone gives Assign to its own row; Priority then sits beside Target date.
    assert abs(priority["y"] - date["y"]) < 2, (priority, date)
    assert priority["x"] > date["x"] + date["width"] - 1, (priority, date)
    assert abs(priority["height"] - date["height"]) < 2, (priority, date)
    if not phone:
        assert abs(priority["y"] - assign["y"]) < 2, (priority, assign)


def _file_task(page: Page, base_url: str, pick: str, group: str, title: str, shot: str) -> None:
    page.goto(f"{base_url}/inbox")
    page.get_by_test_id("global-tasks-new").click()
    dialog = page.get_by_test_id("new-task-dialog")
    dialog.get_by_label("Task title").fill(title)
    _assert_priority_shares_the_pickers_row(dialog, phone=shot.startswith("phone"))
    dialog.get_by_test_id("new-task-assign").click()
    picker = page.get_by_test_id("new-task-assign-options")
    agents = picker.get_by_role("group", name="Agents")
    projects = picker.get_by_role("group", name="Projects")
    expect(agents.get_by_text("Omni", exact=True)).to_be_visible(timeout=30_000)
    expect(agents.get_by_text(pick if group == "Agents" else "Omni", exact=True)).to_be_visible()
    if group == "Projects":
        expect(projects.get_by_text(pick, exact=True)).to_be_visible()
    _screenshot(page, f"{shot}-assign-to")
    (agents if group == "Agents" else projects).get_by_text(pick, exact=True).click()
    expect(dialog.get_by_test_id("new-task-turns-on")).to_contain_text(
        f"Creating this turns on {'Factory for ' if group == 'Projects' else ''}{pick}"
    )
    dialog.get_by_role("button", name="Create task").click()
    expect(dialog).to_be_hidden(timeout=60_000)
    expect(page.get_by_text(f"Task sent to {pick}").first).to_be_visible(timeout=10_000)
    row = page.locator('[data-testid^="global-task-"]', has_text=title)
    expect(row).to_have_attribute("data-lit", "true", timeout=30_000)
    expect(row).to_be_in_viewport()
    _screenshot(page, f"{shot}-created")


@pytest.mark.parametrize(
    "viewport",
    [pytest.param("desktop", marks=_DESKTOP), pytest.param("phone", marks=_PHONE)],
)
@pytest.mark.timeout(300)
def test_assign_to_offers_boards_not_yet_on_and_confirms_the_new_task(
    page: Page, board_server: str, viewport: str
) -> None:
    base_url = board_server
    suffix = uuid.uuid4().hex[:6]
    agent = _post(base_url, "/v1/omni-agents", {"name": f"Kv agent {suffix}", "description": "x"})
    project = _post(
        base_url,
        "/v1/projects",
        {"name": f"Automation {suffix}", "config": {"host_type": "managed"}},
    )
    agent_name, agent_board = str(agent["name"]), str(agent["project_id"])
    project_name, project_id = str(project["name"]), str(project["id"])

    agent_task = f"Rotate the keys {suffix}"
    _file_task(page, base_url, agent_name, "Agents", agent_task, f"{viewport}-agent")
    assert agent_task in _titles(base_url, agent_board)

    project_task = f"Tidy the runbook {suffix}"
    _file_task(page, base_url, project_name, "Projects", project_task, f"{viewport}-project")
    assert project_task in _titles(base_url, project_id)
    factory = httpx.get(f"{base_url}/v1/projects/{project_id}/factory", timeout=20.0)
    factory.raise_for_status()
    assert factory.json()["enabled"] is True
