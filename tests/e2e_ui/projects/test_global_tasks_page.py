"""The Tasks page lists tickets from every board and answers an agent's ask in place.

Real server, built web app: two projects each get a ticket, an agent asks this
user a question on one, and the page shows both tickets with the ask on top.
Replying from the row writes a comment that answers the ask.
"""

from __future__ import annotations

import os
import re
import uuid
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from playwright.sync_api import Page, expect

from omnigent.factory.asks import ASK_EVENT, QUESTION, Ask
from omnigent.factory.ticket_store import EventActor, SqlAlchemyProjectTicketStore, TicketChange
from tests._helpers.compat import compat_server_cwd, server_executable, server_pythonpath
from tests._helpers.live_server import isolated_local_server
from tests._helpers.session import post_session_bundle
from tests.e2e_ui.conftest import _BUILD_OUTPUT, _REPO_ROOT, _build_hello_world_bundle

_DESKTOP = pytest.mark.browser_context_args(viewport={"width": 1400, "height": 900})
_PHONE = pytest.mark.browser_context_args(
    viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True
)


@pytest.fixture(scope="module")
def board_server(
    built_spa: None, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[tuple[str, str]]:
    """A server with project boards on; yields its URL and database URI."""
    root: Path = tmp_path_factory.mktemp("global_tasks_server")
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


def _board(base_url: str, name: str) -> str:
    project_id = str(
        _post(base_url, "/v1/projects", {"name": name, "config": {"host_type": "managed"}})["id"]
    )
    httpx.put(
        f"{base_url}/v1/projects/{project_id}/factory", json={"enabled": True}, timeout=30.0
    ).raise_for_status()
    return project_id


@_DESKTOP
@pytest.mark.timeout(300)
def test_tasks_page_lists_both_boards_and_answers_an_ask_in_place(
    page: Page, board_server: tuple[str, str]
) -> None:
    base_url, db_uri = board_server
    suffix = uuid.uuid4().hex[:6]
    launch = _board(base_url, f"launch-{suffix}")
    exports = _board(base_url, f"exports-{suffix}")
    _post(base_url, f"/v1/projects/{launch}/tickets", {"title": "Draft the launch post"})
    asked = _post(base_url, f"/v1/projects/{exports}/tickets", {"title": "Pick the export format"})
    me = str(asked["requested_by"])

    # An agent's ask, as a worker session raises it: routed to the person who filed.
    question = "CSV or JSON for the first export?"
    ask = Ask(QUESTION, (me,), question)
    SqlAlchemyProjectTicketStore(db_uri).edit_ticket(
        exports,
        str(asked["id"]),
        actor=EventActor(user_id=me, session_id=uuid.uuid4().hex),
        edit=lambda _project, ticket, _event: TicketChange(
            labels=[*ticket.labels, {"key": "needs-human", "value": "export format"}],
            events=[(ASK_EVENT, ask.payload())],
        ),
    )

    page.goto(f"{base_url}/inbox")
    needs_you = page.get_by_test_id("global-tasks-needs-you")
    expect(needs_you.get_by_text("Pick the export format")).to_be_visible(timeout=60_000)
    expect(needs_you.get_by_text(question)).to_be_visible()
    not_started = page.get_by_test_id("global-tasks-group-not-started")
    expect(not_started.get_by_text("Draft the launch post")).to_be_visible()
    # The nav's Tasks row counts what needs you, not the old Inbox's sources.
    tasks_badge = page.get_by_test_id("inbox-button").get_by_label("1 thing needs you")
    expect(tasks_badge).to_have_text("1")
    if shots := os.environ.get("GLOBAL_TASKS_SCREENSHOT_DIR"):
        page.screenshot(path=str(Path(shots) / "tasks-page.png"), full_page=True)

    needs_you.get_by_role("button", name="Reply", exact=True).click()
    page.get_by_label("Reply to Pick the export format").fill("JSON, please.")
    page.get_by_role("button", name="Send", exact=True).click()

    expect(needs_you).to_be_hidden(timeout=30_000)
    expect(tasks_badge).to_be_hidden()
    expect(page.get_by_text("Pick the export format")).to_be_visible()
    events = httpx.get(
        f"{base_url}/v1/projects/{exports}/tickets/{asked['id']}/events", timeout=20.0
    ).json()["data"]
    assert any(
        e["kind"] == "comment" and e["payload"].get("text") == "JSON, please." for e in events
    )


@_PHONE
@pytest.mark.timeout(300)
def test_phone_tapping_an_agent_task_shows_its_detail_with_a_way_back(
    page: Page, board_server: tuple[str, str]
) -> None:
    base_url, _db_uri = board_server
    suffix = uuid.uuid4().hex[:6]
    agent = _post(base_url, "/v1/omni-agents", {"name": f"Helper {suffix}", "description": "x"})
    # Reading the thread first sets the agent's board up, as opening its chat does.
    httpx.get(f"{base_url}/v1/omni-agents/{agent['id']}/thread", timeout=20.0).raise_for_status()
    title = f"Rotate the build keys {suffix}"
    task = _post(base_url, f"/v1/projects/{agent['project_id']}/tickets", {"title": title})
    created = post_session_bundle(
        httpx.post, f"{base_url}/v1/sessions", _build_hello_world_bundle(), timeout=30.0
    )
    created.raise_for_status()
    thread_id = str(created.json()["session_id"])
    httpx.patch(
        f"{base_url}/v1/sessions/{thread_id}",
        json={"project_id": agent["project_id"], "labels": {"omni_agent_thread": agent["id"]}},
        timeout=20.0,
    ).raise_for_status()
    httpx.put(
        f"{base_url}/v1/omni-agents/{agent['id']}/thread",
        json={"conversation_id": thread_id},
        timeout=20.0,
    ).raise_for_status()

    page.goto(f"{base_url}/inbox")
    row = page.get_by_test_id(f"global-task-{task['id']}")
    expect(row).to_be_visible(timeout=60_000)
    row.tap()

    expect(page).to_have_url(re.compile(rf"/c/{thread_id}$"), timeout=30_000)
    sheet = page.get_by_test_id("tasks-panel-drawer")
    expect(sheet).to_have_attribute("data-state", "open", timeout=30_000)
    detail = sheet.get_by_test_id("agent-task-detail-panel")
    expect(detail.get_by_text(title).first).to_be_visible(timeout=30_000)
    page.wait_for_function(
        """() => {
            const r = document.querySelector('[data-testid="tasks-panel-drawer"]')
                .getBoundingClientRect();
            return Math.abs(r.left) < 1 && Math.abs(r.width - innerWidth) < 1;
        }"""
    )
    if shots := os.environ.get("GLOBAL_TASKS_SCREENSHOT_DIR"):
        page.screenshot(path=str(Path(shots) / "tasks-page-phone-task-detail.png"))

    # The browser's back gesture returns to the Tasks page.
    page.go_back()
    expect(page).to_have_url(re.compile(r"/inbox$"), timeout=30_000)
    expect(row).to_be_visible(timeout=30_000)


def _ask_with_context(page: Page, board_server: tuple[str, str]) -> str:
    """Raises an ask that carries Waiting/Meanwhile context; returns the ticket id."""
    base_url, db_uri = board_server
    board = _board(base_url, f"keys-{uuid.uuid4().hex[:6]}")
    asked = _post(base_url, f"/v1/projects/{board}/tickets", {"title": "Rotate the signing key"})
    me = str(asked["requested_by"])
    ask = Ask(
        QUESTION,
        (me,),
        "Rotate the key tonight or after the release? "
        "Waiting: the rotation step. Meanwhile: drafting the runbook.",
    )
    SqlAlchemyProjectTicketStore(db_uri).edit_ticket(
        board,
        str(asked["id"]),
        actor=EventActor(user_id=me, session_id=uuid.uuid4().hex),
        edit=lambda _project, ticket, _event: TicketChange(
            labels=[*ticket.labels, {"key": "needs-human", "value": "rotation time"}],
            events=[(ASK_EVENT, ask.payload())],
        ),
    )
    page.goto(f"{base_url}/inbox")
    return str(asked["id"])


def _expect_question_then_context(page: Page, ticket_id: str, shot: str) -> None:
    question = page.get_by_test_id(f"task-row-subtitle-{ticket_id}")
    expect(question).to_have_text("Rotate the key tonight or after the release?", timeout=60_000)
    expect(question).to_have_css("font-weight", "600")
    context = page.get_by_test_id(f"task-row-ask-context-{ticket_id}")
    expect(context).to_have_text("Waiting: the rotation step. Meanwhile: drafting the runbook.")
    if shots := os.environ.get("GLOBAL_TASKS_SCREENSHOT_DIR"):
        page.screenshot(path=str(Path(shots) / shot), full_page=True)


@_DESKTOP
@pytest.mark.timeout(300)
def test_an_asks_waiting_and_meanwhile_sit_muted_under_its_question(
    page: Page, board_server: tuple[str, str]
) -> None:
    ticket_id = _ask_with_context(page, board_server)
    _expect_question_then_context(page, ticket_id, "tasks-page-ask-context.png")


@_PHONE
@pytest.mark.timeout(300)
def test_phone_an_asks_context_wraps_to_at_most_two_lines(
    page: Page, board_server: tuple[str, str]
) -> None:
    ticket_id = _ask_with_context(page, board_server)
    _expect_question_then_context(page, ticket_id, "tasks-page-phone-ask-context.png")
    context = page.get_by_test_id(f"task-row-ask-context-{ticket_id}")
    expect(context).to_have_css("-webkit-line-clamp", "2")
