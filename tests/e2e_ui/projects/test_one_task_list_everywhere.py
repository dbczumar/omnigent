"""One task list everywhere: a task on an agent's board, realized through a project, shows
the same on the Tasks page, in the agent chat's Tasks tab and on the project page's List.

Real server, built web app. The agent's board holds a task the viewer asked for; a project
names that task back, as scaling a task up leaves it. A rename on the task then shows on
all three lists.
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
from tests._helpers.session import post_session_bundle
from tests.e2e_ui.conftest import _BUILD_OUTPUT, _REPO_ROOT, _build_hello_world_bundle

_DESKTOP = pytest.mark.browser_context_args(viewport={"width": 1400, "height": 900})
_AGENT_THREAD_LABEL = "omni_agent_thread"


@pytest.fixture(scope="module")
def board_server(built_spa: None, tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    """A server with project boards on; yields its URL."""
    root: Path = tmp_path_factory.mktemp("one_task_list_server")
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


def _send(base_url: str, method: str, path: str, body: dict[str, object]) -> dict[str, object]:
    resp = httpx.request(method, f"{base_url}{path}", json=body, timeout=30.0)
    resp.raise_for_status()
    return resp.json()


def _factory_project(base_url: str, name: str, config: dict[str, object]) -> str:
    project = str(
        _send(
            base_url,
            "POST",
            "/v1/projects",
            {"name": name, "config": {"host_type": "managed", **config}},
        )["id"]
    )
    _send(base_url, "PUT", f"/v1/projects/{project}/factory", {"enabled": True})
    return project


def _row(list_: Locator, task_id: str) -> Locator:
    return list_.get_by_test_id(f"global-task-{task_id}")


@_DESKTOP
@pytest.mark.timeout(300)
def test_a_task_realized_through_a_project_shows_the_same_on_all_three_lists(
    page: Page, board_server: str
) -> None:
    base_url = board_server
    suffix = uuid.uuid4().hex[:6]
    # The agent-thread label is kept only on an agent's own board, so the board is an agent's.
    board = str(
        _send(base_url, "POST", "/v1/omni-agents", {"name": f"agent-{suffix}"})["project_id"]
    )
    # Reading the thread first sets the agent's board up, as opening its chat does.
    httpx.get(f"{base_url}/v1/omni-agents/{board}/thread", timeout=20.0).raise_for_status()
    task = _send(
        base_url, "POST", f"/v1/projects/{board}/tickets", {"title": "Move to the new build"}
    )
    task_id = str(task["id"])
    project_name = f"build-{suffix}"
    project = _factory_project(
        base_url, project_name, {"omni_task": {"board": board, "ticket_id": task_id}}
    )
    # The task names its project back, as scaling it up leaves it.
    _send(
        base_url,
        "PATCH",
        f"/v1/projects/{board}/tickets/{task_id}",
        {"add_labels": [{"key": "project", "value": project}]},
    )
    own = _send(
        base_url, "POST", f"/v1/projects/{project}/tickets", {"title": "Pick the build tool"}
    )

    created = post_session_bundle(
        httpx.post,
        f"{base_url}/v1/sessions",
        _build_hello_world_bundle(),
        metadata={"project_id": board, "labels": {_AGENT_THREAD_LABEL: board}},
        timeout=30.0,
    )
    created.raise_for_status()
    session_id = str(created.json()["session_id"])
    httpx.put(
        f"{base_url}/v1/omni-agents/{board}/thread",
        json={"conversation_id": session_id},
        timeout=20.0,
    ).raise_for_status()

    shots = os.environ.get("ONE_TASK_LIST_SCREENSHOT_DIR")

    def tasks_page() -> Locator:
        page.goto(f"{base_url}/inbox")
        return page.get_by_test_id("global-tasks-list")

    def agent_tab() -> Locator:
        page.goto(f"{base_url}/c/{session_id}")
        return page.get_by_test_id("agent-tasks-panel").get_by_test_id("global-tasks-list")

    def project_list() -> Locator:
        page.goto(f"{base_url}/projects/{project_name}")
        # The board is the default; the List is one switch away and then remembered.
        layout = page.get_by_test_id("project-layout-list")
        expect(layout).to_be_visible(timeout=60_000)
        if layout.get_attribute("aria-pressed") != "true":
            expect(page.get_by_test_id("factory-ticket-board")).to_be_visible()
            layout.click()
        return page.get_by_test_id("project-task-list").get_by_test_id("global-tasks-list")

    rendered: dict[str, str] = {}
    for name, open_list in (
        ("tasks-page", tasks_page),
        ("agent-tab", agent_tab),
        ("project-list", project_list),
    ):
        list_ = open_list()
        row = _row(list_, task_id)
        expect(row).to_be_visible(timeout=60_000)
        expect(row).to_contain_text("Move to the new build")
        expect(row).to_have_count(1)
        rendered[name] = row.get_by_test_id(f"task-row-title-{task_id}").inner_text()
        if name == "project-list":
            expect(_row(list_, str(own["id"]))).to_contain_text("Pick the build tool")
        if shots:
            page.screenshot(path=str(Path(shots) / f"{name}.png"))
    assert len(set(rendered.values())) == 1, rendered

    _send(
        base_url,
        "PATCH",
        f"/v1/projects/{board}/tickets/{task_id}",
        {"title": "Move everyone to the new build"},
    )
    for open_list in (tasks_page, agent_tab, project_list):
        expect(_row(open_list(), task_id)).to_contain_text(
            "Move everyone to the new build", timeout=60_000
        )


@_DESKTOP
@pytest.mark.timeout(300)
def test_the_tasks_filter_counts_the_rows_it_shows_in_one_column(
    page: Page, board_server: str
) -> None:
    base_url = board_server
    suffix = uuid.uuid4().hex[:6]
    short = _factory_project(base_url, f"ops-{suffix}", {})
    long = _factory_project(base_url, f"a much longer project name {suffix}", {})
    for title in ("Rotate the keys", "Renew the certificate"):
        _send(base_url, "POST", f"/v1/projects/{short}/tickets", {"title": title})
    done = _send(
        base_url, "POST", f"/v1/projects/{short}/tickets", {"title": "Close the old bucket"}
    )
    _send(base_url, "PATCH", f"/v1/projects/{short}/tickets/{done['id']}", {"stage_id": "done"})
    _send(base_url, "POST", f"/v1/projects/{long}/tickets", {"title": "Write the runbook"})

    page.goto(f"{base_url}/inbox")
    expect(page.get_by_test_id("global-tasks-list")).to_be_visible(timeout=60_000)
    page.get_by_test_id("global-tasks-filter").click()
    page.get_by_test_id("global-tasks-filter-project").click()
    # The done task folds away, so the count is what picking the project shows.
    short_count = page.get_by_test_id(f"global-tasks-filter-count-project-{short}")
    long_count = page.get_by_test_id(f"global-tasks-filter-count-project-{long}")
    expect(short_count).to_have_text("2")
    expect(long_count).to_have_text("1")
    # Measured once the submenu has finished sliding in.
    page.wait_for_function("() => document.getAnimations().length === 0")
    rights = {
        round(box["x"] + box["width"])
        for box in (short_count.bounding_box(), long_count.bounding_box())
        if box is not None
    }
    assert len(rights) == 1, rights
    if shots := os.environ.get("ONE_TASK_LIST_SCREENSHOT_DIR"):
        page.screenshot(path=str(Path(shots) / "tasks-filter-counts.png"))


_PHONE = pytest.mark.browser_context_args(
    viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True
)
#: The app's phone tap-target floor.
_TAP_PX = 44


def _height(locator: Locator) -> float:
    # Layout height, so a menu's open animation (a brief scale) doesn't shrink the reading.
    return locator.evaluate("el => el.offsetHeight || el.getBoundingClientRect().height")


@_PHONE
@pytest.mark.timeout(300)
def test_the_tasks_page_fits_a_thumb_on_a_phone(page: Page, board_server: str) -> None:
    base_url = board_server
    suffix = uuid.uuid4().hex[:6]
    name = f"Organize and keep moving the long migration for every service we run {suffix}"
    long = _factory_project(base_url, name, {})
    _send(base_url, "POST", f"/v1/projects/{long}/tickets", {"title": "Write the runbook"})
    shelved = _factory_project(base_url, f"shelved-{suffix}", {})
    done = _send(base_url, "POST", f"/v1/projects/{shelved}/tickets", {"title": "Old cleanup"})
    _send(base_url, "PATCH", f"/v1/projects/{shelved}/tickets/{done['id']}", {"stage_id": "done"})
    shots = os.environ.get("ONE_TASK_LIST_SCREENSHOT_DIR")

    page.goto(f"{base_url}/inbox")
    expect(page.get_by_test_id("global-tasks-list")).to_be_visible(timeout=60_000)
    close = page.get_by_role("button", name="Close sidebar")
    if close.is_visible():
        close.click()
    if shots:
        page.screenshot(path=str(Path(shots) / "phone-tasks.png"))
    # The subtitle runs full width under the title row: two lines at most.
    subtitle = page.get_by_text("Work you've handed to agents, and what they need from you.")
    line = subtitle.evaluate("el => parseFloat(getComputedStyle(el).lineHeight)")
    assert _height(subtitle) <= 2 * line + 1, (_height(subtitle), line)
    assert _height(page.get_by_test_id("global-tasks-search")) >= _TAP_PX

    for menu, role in (("show", "menuitemradio"), ("display", "menuitemradio")):
        page.get_by_test_id(f"global-tasks-{menu}").click()
        rows = page.get_by_role(role)
        expect(rows.first).to_be_visible()
        for index in range(rows.count()):
            assert _height(rows.nth(index)) >= _TAP_PX, (menu, index)
        page.keyboard.press("Escape")
        expect(rows.first).to_be_hidden()

    page.get_by_test_id("global-tasks-filter").click()
    for key in ("project", "agent", "state"):
        assert _height(page.get_by_test_id(f"global-tasks-filter-{key}")) >= _TAP_PX
    page.get_by_test_id("global-tasks-filter-project").click()
    # Its choices replace the Filter menu rather than overlap it.
    expect(page.get_by_test_id("global-tasks-filter-back")).to_be_visible()
    expect(page.get_by_role("menu")).to_have_count(1)
    row = page.get_by_role("menuitemcheckbox", name=name)
    expect(row).to_be_visible()
    page.wait_for_function("() => document.getAnimations().length === 0")
    assert _height(row) >= _TAP_PX
    lines = row.evaluate(
        """(row) => {
            const label = [...row.querySelectorAll('span')]
                .find((el) => el.textContent.length > 40);
            const icon = row.querySelector('svg.lucide-folder').getBoundingClientRect();
            const box = label.getBoundingClientRect();
            const line = parseFloat(getComputedStyle(label).lineHeight);
            return [Math.round(box.height / line), Math.round(icon.top - box.top)];
        }"""
    )
    assert lines[0] <= 2, lines
    assert lines[1] <= 4, lines
    # A project whose only task is done (folded away) would only empty the list.
    expect(page.get_by_role("menuitemcheckbox", name=f"shelved-{suffix}")).to_have_count(0)
    if shots:
        page.screenshot(path=str(Path(shots) / "phone-filter-project.png"))
    page.keyboard.press("Escape")

    page.get_by_test_id("global-tasks-new").click()
    dialog = page.get_by_test_id("new-task-dialog")
    expect(dialog).to_be_visible()
    assert _height(page.get_by_test_id("new-task-title")) >= _TAP_PX
    assert _height(page.get_by_test_id("new-task-create")) >= _TAP_PX
    assert _height(dialog.get_by_role("button", name="Cancel")) >= _TAP_PX
    if shots:
        page.screenshot(path=str(Path(shots) / "phone-new-task.png"))
