"""The Tasks page orders each group by priority, then by when a task last moved, and keeps
the order picked from its Sort menu across a reload.

Real server, built web app: one board gets tasks of different priorities, filed and moved
a second apart so their times differ.
"""

from __future__ import annotations

import os
import time
import uuid
from pathlib import Path

import httpx
import pytest
from playwright.sync_api import Page, expect

from tests.e2e_ui.projects.test_global_tasks_page import (  # noqa: F401
    _board,
    _post,
    board_server,
)

_DESKTOP = pytest.mark.browser_context_args(viewport={"width": 1400, "height": 900})
_PHONE = pytest.mark.browser_context_args(
    viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True
)


def _expect_order(page: Page, suffix: str, titles: list[str]) -> None:
    """This test's tasks are listed in exactly this order."""
    # The title text alone: the row's title wrapper also holds its priority mark.
    rows = page.locator('[data-testid^="task-row-title-text-"]').filter(has_text=suffix)
    expect(rows).to_have_text([f"{title} {suffix}" for title in titles])


def _file_tasks(base_url: str) -> tuple[str, dict[str, str]]:
    """Files four tasks of mixed priority a second apart; returns the title suffix and ids."""
    suffix = uuid.uuid4().hex[:6]
    board = _board(base_url, f"sorted-{suffix}")
    filed: dict[str, str] = {}
    # Times are in seconds, so each step waits one out.
    # The API takes priority levels: 1 Urgent, 2 High.
    for title, priority in [
        ("Tidy the docs", None),
        ("Fix the login bug", 2),
        ("Rotate the keys", 1),
        ("Update the changelog", 2),
    ]:
        body: dict[str, object] = {"title": f"{title} {suffix}"}
        if priority:
            body["priority"] = priority
        filed[title] = str(_post(base_url, f"/v1/projects/{board}/tickets", body)["id"])
        time.sleep(1.1)
    # The login bug moves last, so it leads the other High task.
    httpx.patch(
        f"{base_url}/v1/projects/{board}/tickets/{filed['Fix the login bug']}",
        json={"description": "Found the failing check."},
        timeout=20.0,
    ).raise_for_status()
    return suffix, filed


_DEFAULT_ORDER = ["Rotate the keys", "Fix the login bug", "Update the changelog", "Tidy the docs"]


@_DESKTOP
@pytest.mark.timeout(300)
def test_tasks_list_by_priority_then_last_moved_and_the_sort_survives_a_reload(
    page: Page,
    board_server: tuple[str, str],  # noqa: F811 — pytest injects the imported fixture
) -> None:
    base_url, _db_uri = board_server
    suffix, filed = _file_tasks(base_url)

    page.goto(f"{base_url}/inbox")
    first = page.get_by_test_id(f"task-row-title-{filed['Tidy the docs']}")
    expect(first).to_be_visible(timeout=60_000)
    _expect_order(page, suffix, _DEFAULT_ORDER)
    if shots := os.environ.get("GLOBAL_TASKS_SCREENSHOT_DIR"):
        page.screenshot(path=str(Path(shots) / "tasks-sort-default.png"), full_page=True)

    page.get_by_test_id("global-tasks-sort").click()
    page.get_by_role("menuitemradio", name="Date created").click()
    newest_first = [
        "Update the changelog",
        "Rotate the keys",
        "Fix the login bug",
        "Tidy the docs",
    ]
    _expect_order(page, suffix, newest_first)

    page.reload()
    expect(first).to_be_visible(timeout=60_000)
    _expect_order(page, suffix, newest_first)
    page.get_by_test_id("global-tasks-sort").click()
    expect(page.get_by_role("menuitemradio", name="Date created")).to_have_attribute(
        "aria-checked", "true"
    )
    expect(page.get_by_role("menu")).to_be_visible()
    # The menu fades in; let it settle before the screenshot.
    page.wait_for_timeout(300)
    if shots:
        page.screenshot(path=str(Path(shots) / "tasks-sort-menu.png"))


@_PHONE
@pytest.mark.timeout(300)
def test_phone_the_sort_menu_is_in_reach_and_reorders_the_list(
    page: Page,
    board_server: tuple[str, str],  # noqa: F811 — pytest injects the imported fixture
) -> None:
    base_url, _db_uri = board_server
    suffix, filed = _file_tasks(base_url)
    page.goto(f"{base_url}/inbox")
    expect(page.get_by_test_id(f"task-row-title-{filed['Tidy the docs']}")).to_be_visible(
        timeout=60_000
    )
    _expect_order(page, suffix, _DEFAULT_ORDER)
    shots = os.environ.get("GLOBAL_TASKS_SCREENSHOT_DIR")
    if shots:
        page.screenshot(path=str(Path(shots) / "tasks-sort-phone.png"))
    sort = page.get_by_test_id("global-tasks-sort")
    assert (sort.bounding_box() or {"height": 0})["height"] >= 44
    sort.tap()
    expect(page.get_by_role("menu")).to_be_visible()
    # The menu fades in; let it settle before the screenshot.
    page.wait_for_timeout(300)
    if shots:
        page.screenshot(path=str(Path(shots) / "tasks-sort-phone-menu.png"))
    page.get_by_role("menuitemradio", name="Last updated").tap()
    _expect_order(
        page,
        suffix,
        ["Fix the login bug", "Update the changelog", "Rotate the keys", "Tidy the docs"],
    )
