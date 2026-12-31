"""A task's permission prompt is answered from its Waiting on you row on the Tasks page.

Real server, built web app: a session working a board task parks a gated Bash call, the
Tasks page lists the task under Needs you with Approve and Deny, and the answer reaches
the parked call itself, which returns allow or deny. The row and the nav count clear.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from playwright.sync_api import Page, expect

from tests._helpers.compat import compat_server_cwd, server_executable, server_pythonpath
from tests._helpers.live_server import isolated_local_server
from tests._helpers.session import post_session_bundle
from tests.e2e_ui.approvals.test_answered_prompt_tag_hold import _RESOLVE_URL, _park_prompt
from tests.e2e_ui.conftest import _BUILD_OUTPUT, _REPO_ROOT, _build_hello_world_bundle

_DESKTOP = pytest.mark.browser_context_args(viewport={"width": 1400, "height": 900})
_PHONE = pytest.mark.browser_context_args(
    viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True
)
_SCREENSHOT_DIR_ENV = "TASK_APPROVAL_SCREENSHOT_DIR"


@pytest.fixture(scope="module")
def board_server(built_spa: None, tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    """A server with project boards on; yields its URL."""
    root: Path = tmp_path_factory.mktemp("task_approval_server")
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


def _gated_task(base_url: str) -> tuple[str, str]:
    """A board task linked to a session working it; returns the task title and session id."""
    project = httpx.post(
        f"{base_url}/v1/projects",
        json={"name": f"buttons-{uuid.uuid4().hex[:6]}", "config": {"host_type": "managed"}},
        timeout=30.0,
    )
    project.raise_for_status()
    project_id = project.json()["id"]
    httpx.put(
        f"{base_url}/v1/projects/{project_id}/factory", json={"enabled": True}, timeout=30.0
    ).raise_for_status()
    title = f"Move the buttons {uuid.uuid4().hex[:4]}"
    ticket = httpx.post(
        f"{base_url}/v1/projects/{project_id}/tickets", json={"title": title}, timeout=20.0
    )
    ticket.raise_for_status()
    created = post_session_bundle(
        httpx.post, f"{base_url}/v1/sessions", _build_hello_world_bundle(), timeout=30.0
    )
    created.raise_for_status()
    session_id = str(created.json()["session_id"])
    httpx.patch(
        f"{base_url}/v1/sessions/{session_id}", json={"project_id": project_id}, timeout=30.0
    ).raise_for_status()
    httpx.put(
        f"{base_url}/v1/projects/{project_id}/tickets/{ticket.json()['id']}/sessions/{session_id}",
        json={},
        timeout=20.0,
    ).raise_for_status()
    return title, session_id


def _answer_from_the_row(page: Page, base_url: str, button: str, shot: str) -> str:
    """Park a prompt on a task's session, answer it on the Tasks page; returns the decision."""
    title, session_id = _gated_task(base_url)
    parked, outcome = _park_prompt(base_url, session_id)
    page.goto(f"{base_url}/inbox")
    needs_you = page.get_by_test_id("global-tasks-needs-you")
    row = needs_you.locator('[data-testid^="global-task-"]').filter(has_text=title)
    wait = row.get_by_text("Waiting on you · approve rm")
    expect(wait).to_be_visible(timeout=60_000)
    # The line wraps rather than being cut off.
    assert wait.evaluate("el => el.scrollWidth <= el.clientWidth + 1")
    badge = page.get_by_test_id("inbox-button").get_by_label("1 thing needs you")
    expect(badge).to_have_text("1", timeout=30_000)
    row.get_by_role("button", name="Reply", exact=True).click()
    answer = row.get_by_role("button", name=button, exact=True)
    expect(answer).to_be_visible(timeout=30_000)
    expect(row.get_by_role("button", name="Review", exact=True)).to_be_visible()
    if page.viewport_size and page.viewport_size["width"] < 768:
        for name in ("Approve", "Deny"):
            # Drawn at the desktop size, with a 44px hit area around it.
            hit = row.get_by_role("button", name=name, exact=True).evaluate(
                "el => parseFloat(getComputedStyle(el, '::before').height)"
            )
            assert hit >= 44, f"{name}'s hit area is {hit}px on a phone"
        # Centered hit areas: a tap between the rows must land on exactly one button.
        reply_box = row.get_by_role("button", name="Reply", exact=True).bounding_box()
        answer_box = answer.bounding_box()
        assert reply_box and answer_box
        gap = answer_box["y"] - (reply_box["y"] + reply_box["height"])
        reach = (44 - reply_box["height"]) / 2 + (44 - answer_box["height"]) / 2
        assert gap >= reach, f"Reply's and {button}'s hit areas overlap by {reach - gap:.0f}px"
    if shots := os.environ.get(_SCREENSHOT_DIR_ENV):
        page.screenshot(path=str(Path(shots) / shot))

    with page.expect_response(_RESOLVE_URL) as resolved:
        answer.click()
    assert resolved.value.ok, f"the answer returned HTTP {resolved.value.status}"
    parked.join(timeout=30)
    assert not parked.is_alive(), "the parked prompt never got the answer"
    assert "error" not in outcome, f"the parked prompt failed: {outcome.get('error')}"
    expect(row).to_have_count(0, timeout=30_000)
    expect(badge).to_be_hidden()
    return str(outcome["response"]["hookSpecificOutput"]["decision"]["behavior"])


@_DESKTOP
@pytest.mark.timeout(300)
def test_approve_on_the_row_lets_the_waiting_call_run(page: Page, board_server: str) -> None:
    assert _answer_from_the_row(page, board_server, "Approve", "row-desktop.png") == "allow"


@_PHONE
@pytest.mark.timeout(300)
def test_deny_on_the_row_stops_the_waiting_call_on_a_phone(page: Page, board_server: str) -> None:
    assert _answer_from_the_row(page, board_server, "Deny", "row-phone.png") == "deny"
