"""A task's detail reads like the ticket panel: its own select for State, plain rows.

Real server, built web app: an agent's task opens from the Tasks page into its
detail, where State lists only the person's moves. Finishing it as Done moves the
ticket to the board's done stage, and Reopen moves it back to where tickets start.
"""

from __future__ import annotations

import os
import re
import uuid
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from playwright.sync_api import Locator, Page, expect

from tests._helpers.compat import compat_server_cwd, server_executable, server_pythonpath
from tests._helpers.live_server import isolated_local_server
from tests._helpers.session import post_session_bundle
from tests.e2e_ui.conftest import _BUILD_OUTPUT, _REPO_ROOT, _build_hello_world_bundle

_DESKTOP = pytest.mark.browser_context_args(viewport={"width": 1400, "height": 900})
_PHONE = pytest.mark.browser_context_args(
    viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True
)


@pytest.fixture(scope="module")
def board_server(built_spa: None, tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    """A server with project boards on; yields its URL."""
    root: Path = tmp_path_factory.mktemp("task_state_server")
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


def _agent_task(base_url: str, title: str) -> tuple[str, str]:
    """An agent with a chat and one task on its board; returns the project and task ids."""
    suffix = uuid.uuid4().hex[:6]
    agent = _post(base_url, "/v1/omni-agents", {"name": f"Helper {suffix}", "description": "x"})
    # Reading the thread first sets the agent's board up, as opening its chat does.
    httpx.get(f"{base_url}/v1/omni-agents/{agent['id']}/thread", timeout=20.0).raise_for_status()
    project_id = str(agent["project_id"])
    task = _post(base_url, f"/v1/projects/{project_id}/tickets", {"title": title})
    created = post_session_bundle(
        httpx.post, f"{base_url}/v1/sessions", _build_hello_world_bundle(), timeout=30.0
    )
    created.raise_for_status()
    thread_id = str(created.json()["session_id"])
    httpx.patch(
        f"{base_url}/v1/sessions/{thread_id}",
        json={"project_id": project_id, "labels": {"omni_agent_thread": agent["id"]}},
        timeout=20.0,
    ).raise_for_status()
    httpx.put(
        f"{base_url}/v1/omni-agents/{agent['id']}/thread",
        json={"conversation_id": thread_id},
        timeout=20.0,
    ).raise_for_status()
    return project_id, str(task["id"])


def _stage(base_url: str, project_id: str, ticket_id: str) -> dict[str, object]:
    ticket = httpx.get(f"{base_url}/v1/projects/{project_id}/tickets/{ticket_id}", timeout=20.0)
    ticket.raise_for_status()
    board = httpx.get(f"{base_url}/v1/projects/{project_id}/factory", timeout=20.0).json()
    stages = board["stages"]["stages"]
    return next(stage for stage in stages if stage["id"] == ticket.json()["stage_id"])


def _open_detail(page: Page, base_url: str, ticket_id: str, title: str, phone: bool) -> Locator:
    page.goto(f"{base_url}/inbox")
    row = page.get_by_test_id(f"global-task-{ticket_id}")
    expect(row).to_be_visible(timeout=60_000)
    row.click()
    # On a phone the detail opens in the Tasks sheet.
    scope = page.get_by_test_id("tasks-panel-drawer") if phone else page
    detail = scope.get_by_test_id("agent-task-detail-panel")
    expect(detail.get_by_text(title).first).to_be_visible(timeout=30_000)
    return detail


def _shoot_project_ticket(page: Page, base_url: str, path: Path) -> None:
    """A project ticket's panel, to compare a task's detail against."""
    name = f"launch-{uuid.uuid4().hex[:6]}"
    project = _post(base_url, "/v1/projects", {"name": name, "config": {"host_type": "managed"}})
    project_id = str(project["id"])
    httpx.put(
        f"{base_url}/v1/projects/{project_id}/factory", json={"enabled": True}, timeout=30.0
    ).raise_for_status()
    ticket = _post(base_url, f"/v1/projects/{project_id}/tickets", {"title": "Draft the post"})
    page.goto(f"{base_url}/projects/{name}?projectId={project_id}&ticket={ticket['id']}")
    panel = page.get_by_test_id("factory-ticket-panel")
    expect(panel.get_by_text("Draft the post").first).to_be_visible(timeout=60_000)
    page.screenshot(path=str(path))


def _finish_then_reopen(page: Page, base_url: str, shot: str, phone: bool = False) -> None:
    title = f"Rotate the build keys {uuid.uuid4().hex[:6]}"
    project_id, ticket_id = _agent_task(base_url, title)
    first = _stage(base_url, project_id, ticket_id)
    detail = _open_detail(page, base_url, ticket_id, title, phone)

    # The person filed it, so no row only says "you" again, and the activity says the task.
    expect(detail.get_by_text("created the task")).to_be_visible(timeout=30_000)
    expect(detail.get_by_text("Requested by", exact=True)).to_have_count(0)
    expect(detail.get_by_text("filed the ticket")).to_have_count(0)
    state = detail.get_by_role("combobox", name="State")
    expect(state).to_have_text(re.compile("To do|In progress"), timeout=30_000)
    if phone:
        comment = detail.get_by_role("textbox", name="Comment")
        comment.scroll_into_view_if_needed()
        box = comment.bounding_box()
        assert box is not None and box["height"] >= 44, box
    if shots := os.environ.get("TASK_STATE_SCREENSHOT_DIR"):
        page.screenshot(path=str(Path(shots) / f"{shot}.png"))
        _shoot_project_ticket(page, base_url, Path(shots) / f"{shot}-project-ticket.png")
        detail = _open_detail(page, base_url, ticket_id, title, phone)
    state.click()
    listbox = page.get_by_role("listbox")
    expect(listbox.get_by_text("Finish as")).to_be_visible()
    expect(listbox.get_by_role("option")).to_have_text(["Done", "Canceled"])
    listbox.get_by_role("option", name="Done").click()

    expect(state).to_have_text("Done", timeout=30_000)
    finished = _stage(base_url, project_id, ticket_id)
    assert finished["is_complete"] and finished.get("outcome") != "cancelled"

    state.click()
    page.get_by_role("listbox").get_by_role("option", name="Reopen").click()
    expect(state).not_to_have_text("Done", timeout=30_000)
    assert _stage(base_url, project_id, ticket_id)["id"] == first["id"]


@_DESKTOP
@pytest.mark.timeout(300)
def test_finishing_a_task_from_its_state_then_reopening_it(page: Page, board_server: str) -> None:
    _finish_then_reopen(page, board_server, "task-state-desktop")


@_PHONE
@pytest.mark.timeout(300)
def test_phone_finishing_a_task_from_its_state_then_reopening_it(
    page: Page, board_server: str
) -> None:
    _finish_then_reopen(page, board_server, "task-state-phone", phone=True)
