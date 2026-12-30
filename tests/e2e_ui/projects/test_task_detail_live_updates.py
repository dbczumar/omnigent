"""An open task's detail beside its agent's chat follows its sub-tasks and files live.

Real server, built web app: an agent's task has a sub-task on another project's board. With
the task open beside the agent's chat, the sub-task moves to In progress on its own board
and a file is attached to the task. The detail shows both
within a few seconds, with no reload and no wait for a poll. With the updates sockets
blocked, the detail falls back to re-reading its sub-tasks.
"""

from __future__ import annotations

import os
import time
import uuid
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from playwright.sync_api import Locator, Page, expect

from omnigent.factory.ticket_store import EventActor, SqlAlchemyProjectTicketStore, TicketRef
from tests._helpers.compat import compat_server_cwd, server_executable, server_pythonpath
from tests._helpers.live_server import isolated_local_server
from tests._helpers.session import post_session_bundle
from tests.e2e_ui.conftest import _BUILD_OUTPUT, _REPO_ROOT, _build_hello_world_bundle

_DESKTOP = pytest.mark.browser_context_args(viewport={"width": 1400, "height": 900})
_PHONE = pytest.mark.browser_context_args(
    viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True
)
_AGENT_THREAD_LABEL = "omni_agent_thread"
# Well under the list's 30 s poll; with sockets up only a pushed change can pass.
_LIVE_WITHIN_MS = 8_000


@pytest.fixture(scope="module")
def board_server(
    built_spa: None, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[tuple[str, str]]:
    """A server with project boards on; yields its URL and database URI."""
    root: Path = tmp_path_factory.mktemp("task_detail_live_server")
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
        yield base_url, f"sqlite:///{root / 'chat.db'}"


def _post(base_url: str, path: str, body: dict[str, object]) -> dict[str, object]:
    resp = httpx.post(f"{base_url}{path}", json=body, timeout=20.0)
    resp.raise_for_status()
    return resp.json()


def _task_with_subtask_elsewhere(base_url: str, db_uri: str) -> dict[str, str]:
    """An agent's task, with its chat thread, whose sub-task is on another project's board."""
    suffix = uuid.uuid4().hex[:6]
    agent = _post(base_url, "/v1/omni-agents", {"name": f"Payments {suffix}", "description": "x"})
    # Reading the thread first sets the agent's board up, as opening its chat does.
    httpx.get(f"{base_url}/v1/omni-agents/{agent['id']}/thread", timeout=20.0).raise_for_status()
    board = str(agent["project_id"])
    title = f"Retry failed payments {suffix}"
    task = _post(base_url, f"/v1/projects/{board}/tickets", {"title": title})

    other = str(
        _post(
            base_url,
            "/v1/projects",
            {"name": f"builds-{suffix}", "config": {"host_type": "managed"}},
        )["id"]
    )
    httpx.put(
        f"{base_url}/v1/projects/{other}/factory", json={"enabled": True}, timeout=30.0
    ).raise_for_status()
    sub_title = f"Bump the retry client {suffix}"
    sub = _post(base_url, f"/v1/projects/{other}/tickets", {"title": sub_title})
    assert SqlAlchemyProjectTicketStore(db_uri).place_child(
        TicketRef(board, str(task["id"])),
        TicketRef(other, str(sub["id"])),
        position=None,
        actor=EventActor(user_id=str(task["requested_by"])),
    )

    created = post_session_bundle(
        httpx.post,
        f"{base_url}/v1/sessions",
        _build_hello_world_bundle(),
        metadata={"project_id": board, "labels": {_AGENT_THREAD_LABEL: agent["id"]}},
        timeout=30.0,
    )
    created.raise_for_status()
    httpx.put(
        f"{base_url}/v1/omni-agents/{agent['id']}/thread",
        json={"conversation_id": str(created.json()["session_id"])},
        timeout=20.0,
    ).raise_for_status()
    return {
        "board": board,
        "task": str(task["id"]),
        "title": title,
        "other": other,
        "sub": str(sub["id"]),
        "sub_title": sub_title,
    }


def _open_beside_chat(page: Page, base_url: str, task: dict[str, str], phone: bool) -> Locator:
    page.goto(f"{base_url}/inbox")
    row = page.get_by_test_id(f"global-task-{task['task']}")
    expect(row).to_be_visible(timeout=60_000)
    if phone:
        row.tap()
    else:
        row.click()
    # On a phone the task opens on the Tasks sheet, over the chat.
    scope = page.get_by_test_id("tasks-panel-drawer") if phone else page
    detail = scope.get_by_test_id("agent-task-detail-panel")
    expect(detail.get_by_text(task["title"]).first).to_be_visible(timeout=30_000)
    return detail


def _shot(page: Page, name: str) -> None:
    if shots := os.environ.get("OMNIGENT_E2E_SCREENSHOT_DIR"):
        Path(shots).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(shots) / name))


def _follows_subtask_and_file(
    page: Page, board_server: tuple[str, str], phone: bool, shot: str
) -> None:
    base_url, db_uri = board_server
    task = _task_with_subtask_elsewhere(base_url, db_uri)
    frames: list[str] = []
    page.on(
        "websocket",
        lambda socket: socket.on(
            "framereceived",
            lambda payload: frames.append(payload if isinstance(payload, str) else ""),
        ),
    )
    detail = _open_beside_chat(page, base_url, task, phone)
    subtasks = detail.get_by_test_id("task-subtasks")
    sub_row = subtasks.get_by_role("listitem").filter(has_text=task["sub_title"])
    expect(sub_row.get_by_text("Not started")).to_be_visible(timeout=30_000)
    # A reload would drop this marker.
    page.evaluate("window.__taskDetailLive = true")
    # The sub-task's watch is acknowledged with its position before anything moves it, so
    # the move below can't become the watch's starting point.
    deadline = time.monotonic() + 30
    while not any('"ticket_activity"' in f and task["sub"] in f for f in frames):
        assert time.monotonic() < deadline, "the sub-task's watch was never acknowledged"
        page.wait_for_timeout(100)

    resp = httpx.patch(
        f"{base_url}/v1/projects/{task['other']}/tickets/{task['sub']}",
        json={"stage_id": "in_progress"},
        timeout=20.0,
    )
    resp.raise_for_status()
    moved = time.monotonic()
    expect(sub_row.get_by_text("In progress")).to_be_visible(timeout=_LIVE_WITHIN_MS)
    print(f"\nsub-task stage shown after {time.monotonic() - moved:.1f} s")

    httpx.post(
        f"{base_url}/v1/projects/{task['board']}/tickets/{task['task']}/attachments",
        files={"file": ("retry-report.md", b"# Retry report\n", "text/markdown")},
        data={"title": "Retry report"},
        timeout=20.0,
    ).raise_for_status()
    attached = time.monotonic()
    expect(detail.get_by_text("Retry report").first).to_be_visible(timeout=_LIVE_WITHIN_MS)
    print(f"file shown after {time.monotonic() - attached:.1f} s")

    assert page.evaluate("window.__taskDetailLive === true")
    _shot(page, shot)


@_DESKTOP
@pytest.mark.timeout(300)
def test_task_detail_follows_a_subtask_on_another_board_and_a_new_file(
    page: Page, board_server: tuple[str, str]
) -> None:
    _follows_subtask_and_file(page, board_server, False, "task-detail-live-desktop.png")


@_PHONE
@pytest.mark.timeout(300)
def test_phone_task_detail_follows_a_subtask_on_another_board_and_a_new_file(
    page: Page, board_server: tuple[str, str]
) -> None:
    _follows_subtask_and_file(page, board_server, True, "task-detail-live-phone.png")


@_DESKTOP
@pytest.mark.timeout(300)
def test_task_detail_follows_a_subtask_while_the_updates_sockets_are_blocked(
    page: Page, board_server: tuple[str, str]
) -> None:
    """With no updates sockets, as behind a proxy that refuses WebSockets, the detail still
    shows each of the sub-task's moves, from its fallback re-read.

    The first move also writes the task's progress note, which refreshes the detail on its
    own; the second leaves the note as it was, so only the sub-task re-read can show it."""
    base_url, db_uri = board_server
    task = _task_with_subtask_elsewhere(base_url, db_uri)
    # Every updates socket is pointed at a closed port, so each attempt fails and
    # no push can arrive.
    page.add_init_script(
        """(() => {
          const Real = window.WebSocket;
          window.WebSocket = function (url, protocols) {
            return /\\/(factory|sessions)\\/updates/.test(String(url))
              ? new Real("ws://127.0.0.1:9/", protocols)
              : new Real(url, protocols);
          };
          Object.assign(window.WebSocket, Real);
          window.WebSocket.prototype = Real.prototype;
        })();"""
    )
    detail = _open_beside_chat(page, base_url, task, False)
    sub_row = (
        detail.get_by_test_id("task-subtasks")
        .get_by_role("listitem")
        .filter(has_text=task["sub_title"])
    )
    expect(sub_row.get_by_text("Not started")).to_be_visible(timeout=30_000)
    page.evaluate("window.__taskDetailLive = true")

    for stage, shown in (("in_progress", "In progress"), ("open", "Not started")):
        httpx.patch(
            f"{base_url}/v1/projects/{task['other']}/tickets/{task['sub']}",
            json={"stage_id": stage},
            timeout=20.0,
        ).raise_for_status()
        moved = time.monotonic()
        expect(sub_row.get_by_text(shown)).to_be_visible(timeout=_LIVE_WITHIN_MS)
        print(f"\n{shown} shown with the sockets blocked after {time.monotonic() - moved:.1f} s")
    assert page.evaluate("window.__taskDetailLive === true")
