"""A task's latest update reads as one plain line that wraps, and its question names no handle.

Real server, built web app: an agent's task gets a Markdown update with a long link to a file
the agent made and a list, plus a question that mentions the viewer. Its detail shows the
update as plain words that fit the panel on desktop and phone, the Tasks row's hover reads the
same words, and the question card drops the viewer's own mention.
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

from omnigent.factory.asks import ASK_EVENT, QUESTION, Ask
from omnigent.factory.ticket_store import EventActor, SqlAlchemyProjectTicketStore, TicketChange
from tests._helpers.compat import compat_server_cwd, server_executable, server_pythonpath
from tests._helpers.live_server import isolated_local_server
from tests._helpers.session import post_session_bundle
from tests.e2e_ui.conftest import _BUILD_OUTPUT, _REPO_ROOT, _build_hello_world_bundle

_DESKTOP = pytest.mark.browser_context_args(viewport={"width": 1440, "height": 900})
_PHONE = pytest.mark.browser_context_args(
    viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True
)
#: Long enough, as one unbroken token, to overflow a phone screen.
_FILE_NAME = "notes-for-the-weekly-release-checklist-and-its-rollback-steps.md"
_BARE_URL = "https://example.com/" + "release-checklist-" * 4 + "rollback"


@pytest.fixture(scope="module")
def board_server(
    built_spa: None, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[tuple[str, str]]:
    """A server with project boards on; yields its URL and database URI."""
    root: Path = tmp_path_factory.mktemp("latest_update_server")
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


def _agent_task_with_update(base_url: str, db_uri: str, title: str) -> str:
    """An agent's task whose agent wrote a Markdown update and asks the viewer; returns its id."""
    suffix = uuid.uuid4().hex[:6]
    agent = _post(base_url, "/v1/omni-agents", {"name": f"Helper {suffix}", "description": "x"})
    # Reading the thread first sets the agent's board up, as opening its chat does.
    httpx.get(f"{base_url}/v1/omni-agents/{agent['id']}/thread", timeout=20.0).raise_for_status()
    project_id = str(agent["project_id"])
    task = _post(base_url, f"/v1/projects/{project_id}/tickets", {"title": title})
    ticket_id = str(task["id"])
    created = post_session_bundle(
        httpx.post,
        f"{base_url}/v1/sessions",
        _build_hello_world_bundle(),
        metadata={"project_id": project_id, "labels": {"omni_agent_thread": agent["id"]}},
        timeout=30.0,
    )
    created.raise_for_status()
    thread_id = str(created.json()["session_id"])
    httpx.put(
        f"{base_url}/v1/omni-agents/{agent['id']}/thread",
        json={"conversation_id": thread_id},
        timeout=20.0,
    ).raise_for_status()

    me = str(task["requested_by"])
    file_link = f"/v1/projects/{project_id}/files/{uuid.uuid4().hex}{uuid.uuid4().hex}/content"
    update = (
        f"Wrote the checklist. [{_FILE_NAME}]({file_link})\n"
        f"- **Step one**: run `make check`\n- Step two: see {_BARE_URL}"
    )
    question = f"@{me} The checklist is ready. CI failed after @{me} reverted the flag. Ship it?"
    store = SqlAlchemyProjectTicketStore(db_uri)
    actor = EventActor(user_id=me, session_id=thread_id)
    store.edit_ticket(
        project_id,
        ticket_id,
        actor=actor,
        edit=lambda _project, ticket, _event: TicketChange(
            labels=[*ticket.labels, {"key": "needs-human", "value": "ship"}],
            events=[(ASK_EVENT, Ask(QUESTION, (me,), question).payload())],
        ),
    )
    store.append_event(
        project_id,
        ticket_id,
        kind="comment",
        payload={"text": update, "audience": "human"},
        actor=actor,
        latest_update=update,
    )
    return ticket_id


def _fits(locator: Locator) -> None:
    widths = locator.evaluate("el => [el.scrollWidth, el.clientWidth]")
    assert widths[0] <= widths[1], widths


def _assert_plain(text: str) -> None:
    assert "](/v1/" not in text, text
    assert "[" not in text and "**" not in text and "`" not in text, text
    assert _FILE_NAME in text and _BARE_URL in text, text


def _open_detail(page: Page, base_url: str, ticket_id: str, title: str, phone: bool) -> Locator:
    page.goto(f"{base_url}/inbox")
    row = page.get_by_test_id(f"global-task-{ticket_id}")
    expect(row).to_be_visible(timeout=60_000)
    # The row's hover reads the update as the detail does.
    hover = row.get_attribute("title") or ""
    _assert_plain(hover)
    _fits(page.locator("body"))
    if not phone and (shots := os.environ.get("OMNIGENT_E2E_SCREENSHOT_DIR")):
        Path(shots).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(shots) / "tasks-row-desktop.png"))
    row.click()
    # On a phone the detail opens in the Tasks sheet.
    scope = page.get_by_test_id("tasks-panel-drawer") if phone else page
    detail = scope.get_by_test_id("agent-task-detail-panel")
    expect(detail.get_by_text(title).first).to_be_visible(timeout=30_000)
    return detail


def _plain_update(page: Page, base_url: str, db_uri: str, shot: str, phone: bool) -> None:
    title = f"Ship the release checklist {uuid.uuid4().hex[:6]}"
    ticket_id = _agent_task_with_update(base_url, db_uri, title)
    detail = _open_detail(page, base_url, ticket_id, title, phone)

    line = detail.get_by_test_id("factory-ticket-latest-update")
    expect(line).to_contain_text(_FILE_NAME, timeout=30_000)
    text = line.inner_text()
    _assert_plain(text)
    assert text == (
        f"Wrote the checklist. {_FILE_NAME} · Step one: run make check · Step two: see {_BARE_URL}"
    ), text
    _fits(line)
    _fits(detail)

    # The question card drops the viewer's own mention, and a mid-sentence one reads "you".
    card = detail.get_by_test_id("factory-ticket-decision")
    expect(card).to_contain_text("The checklist is ready. CI failed after you reverted the flag.")
    assert not re.search(r"@\S", card.inner_text()), card.inner_text()

    if shots := os.environ.get("OMNIGENT_E2E_SCREENSHOT_DIR"):
        Path(shots).mkdir(parents=True, exist_ok=True)
        line.scroll_into_view_if_needed()
        page.screenshot(path=str(Path(shots) / shot))


@_DESKTOP
@pytest.mark.timeout(300)
def test_a_tasks_markdown_update_reads_as_one_plain_line(
    page: Page, board_server: tuple[str, str]
) -> None:
    base_url, db_uri = board_server
    _plain_update(page, base_url, db_uri, "task-detail-desktop.png", phone=False)


@_PHONE
@pytest.mark.timeout(300)
def test_phone_a_tasks_markdown_update_reads_as_one_plain_line(
    page: Page, board_server: tuple[str, str]
) -> None:
    base_url, db_uri = board_server
    _plain_update(page, base_url, db_uri, "task-detail-phone.png", phone=True)
