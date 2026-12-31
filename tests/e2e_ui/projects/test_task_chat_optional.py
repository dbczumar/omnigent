"""A task's chat is optional: opening the task stays in the agent's thread, and the chat is
started and left from the task's detail and the chat's tray.

Real server, built web app, stub harness: the agent's thread is a chat the viewer has with
the agent; its board holds a task. Opening the task from the thread shows its detail beside
the thread, starting its chat goes to that chat, the tray's back button returns to the
thread, the task's detail then opens the same chat again, and the browser's Back returns
to the thread.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from playwright.sync_api import Page, expect

from omnigent.factory.ticket_store import EventActor, SqlAlchemyProjectTicketStore, TicketChange
from omnigent.omni_agents.scope import TASK_LABEL_KEY
from tests._helpers.compat import compat_server_cwd, server_executable, server_pythonpath
from tests._helpers.live_server import isolated_local_server
from tests._helpers.session import post_session_bundle
from tests.e2e_ui.conftest import _BUILD_OUTPUT, _REPO_ROOT, _build_hello_world_bundle

_DESKTOP = pytest.mark.browser_context_args(viewport={"width": 1400, "height": 900})
_PHONE = pytest.mark.browser_context_args(
    viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True
)
#: The label an agent's thread carries; its value is the agent's (and its board's) id.
_AGENT_THREAD_LABEL = "omni_agent_thread"


@pytest.fixture(scope="module")
def board_server(
    built_spa: None, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[tuple[str, str]]:
    """A server with project boards on; yields its URL and database URI."""
    root: Path = tmp_path_factory.mktemp("optional_task_chat_server")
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


def _agent_thread_with_task(base_url: str, db_uri: str, suffix: str) -> tuple[dict, str, str, str]:
    """An agent with its thread, and a task on its board.

    Returns the agent, the thread's session id and the task's id and title.
    """
    agent = _post(base_url, "/v1/omni-agents", {"name": f"Helper {suffix}"})
    board = str(agent["project_id"])
    # Reading the thread first sets the agent's board up, as opening its chat does.
    httpx.get(f"{base_url}/v1/omni-agents/{board}/thread", timeout=20.0).raise_for_status()
    title = f"Rotate the build keys {suffix}"
    task = _post(base_url, f"/v1/projects/{board}/tickets", {"title": title})
    # Marked as a task, as the agent's task tool files it; only tasks get a chat of their own.
    SqlAlchemyProjectTicketStore(db_uri).edit_ticket(
        board,
        str(task["id"]),
        actor=EventActor(user_id=str(task["requested_by"]), session_id=uuid.uuid4().hex),
        edit=lambda _project, ticket, _event: TicketChange(
            labels=[*ticket.labels, {"key": TASK_LABEL_KEY, "value": ""}]
        ),
    )
    created = post_session_bundle(
        httpx.post,
        f"{base_url}/v1/sessions",
        _build_hello_world_bundle(),
        metadata={"project_id": board, "labels": {_AGENT_THREAD_LABEL: board}},
        timeout=30.0,
    )
    created.raise_for_status()
    thread_id = str(created.json()["session_id"])
    httpx.put(
        f"{base_url}/v1/omni-agents/{board}/thread",
        json={"conversation_id": thread_id},
        timeout=20.0,
    ).raise_for_status()
    return agent, thread_id, str(task["id"]), title


def _chat_about(base_url: str, agent: dict, task_id: str) -> str | None:
    chat = httpx.get(
        f"{base_url}/v1/omni-agents/{agent['id']}/tasks/{task_id}/chat", timeout=20.0
    ).json()
    return chat["conversation_id"]


def _flow(page: Page, base_url: str, db_uri: str, *, phone: bool) -> None:
    """Open a task from its thread, start its chat, go back, and reopen the same chat.

    On a phone the task's detail is a sheet over the thread, from the Tasks page's row, and a
    row is tapped rather than clicked.
    """
    suffix = uuid.uuid4().hex[:6]
    agent, thread_id, task_id, title = _agent_thread_with_task(base_url, db_uri, suffix)
    name = str(agent["name"])
    thread_url = re.compile(rf"/c/{re.escape(thread_id)}$")
    # On a phone the detail is the Tasks drawer's, over the chat; the page also holds a copy of
    # the panel that stays hidden.
    sheet = page.get_by_test_id("tasks-panel-drawer")
    scope = sheet if phone else page
    detail = scope.get_by_test_id("task-detail")

    if phone:
        # On a phone the Tasks page is where a task is opened; the thread opens with its sheet.
        page.goto(f"{base_url}/inbox")
        row = page.get_by_test_id(f"global-task-{task_id}")
        expect(row).to_be_visible(timeout=60_000)
        row.tap()
        expect(page).to_have_url(thread_url, timeout=60_000)
        expect(detail).to_be_visible(timeout=60_000)
    else:
        # Opening the task from the thread shows its detail beside the thread.
        page.goto(f"{base_url}/c/{thread_id}")
        row = page.get_by_test_id(f"global-task-{task_id}")
        expect(row).to_be_visible(timeout=60_000)
        row.click()
        expect(detail).to_be_visible(timeout=60_000)
        expect(page).to_have_url(thread_url)
    assert _chat_about(base_url, agent, task_id) is None

    # The detail starts the task's chat, which opens its own conversation.
    start = scope.get_by_role("button", name="Chat about this task", exact=True)
    expect(start).to_be_visible(timeout=60_000)
    start.click()
    # The thread's own URL matches the chat pattern too, so wait until it is a different chat.
    page.wait_for_url(lambda url: url.rsplit("/", 1)[-1] not in ("", thread_id), timeout=60_000)
    chat_id = page.url.rsplit("/", 1)[-1]
    assert re.fullmatch(r"[A-Za-z0-9_-]+", chat_id)
    assert _chat_about(base_url, agent, task_id) == chat_id
    tray = page.get_by_test_id("composer-task-tray")
    expect(tray).to_have_text(re.compile(rf"Chatting about\s*{re.escape(title)}"), timeout=60_000)
    if phone:
        # The thread's sheet doesn't stay over the task's chat; a click on the tray below would
        # be intercepted by it. A closed drawer slides off-screen rather than leaving the DOM,
        # so it is checked by its state, not by visibility.
        expect(sheet).to_have_attribute("data-state", "closed")

    # Going back is the tray's one way out, and the chat stays about its task.
    back = tray.get_by_role("button", name=f"← Back to {name}", exact=True)
    expect(back).to_be_visible()
    back.click()
    expect(page).to_have_url(thread_url, timeout=60_000)
    if phone:
        expect(sheet).to_have_attribute("data-state", "closed")

    # Opening the task again, from the thread, offers the same chat.
    if phone:
        page.goto(f"{base_url}/inbox")
        expect(row).to_be_visible(timeout=60_000)
        row.tap()
        expect(page).to_have_url(thread_url, timeout=60_000)
    expect(detail).to_be_visible(timeout=60_000)
    open_chat = scope.get_by_role("button", name="Open task chat", exact=True)
    expect(open_chat).to_be_visible(timeout=60_000)
    open_chat.click()
    expect(page).to_have_url(re.compile(rf"/c/{re.escape(chat_id)}$"), timeout=60_000)
    assert _chat_about(base_url, agent, task_id) == chat_id

    # The browser's Back leaves the task chat for the thread too.
    page.go_back()
    expect(page).to_have_url(thread_url, timeout=60_000)


@_DESKTOP
@pytest.mark.timeout(300)
def test_a_task_opens_beside_the_thread_and_its_chat_is_started_and_left_optionally(
    page: Page, board_server: tuple[str, str]
) -> None:
    base_url, db_uri = board_server
    _flow(page, base_url, db_uri, phone=False)


@_PHONE
@pytest.mark.timeout(300)
def test_on_a_phone_a_task_sheet_does_not_cover_its_chat_or_the_way_back(
    page: Page, board_server: tuple[str, str]
) -> None:
    base_url, db_uri = board_server
    _flow(page, base_url, db_uri, phone=True)
