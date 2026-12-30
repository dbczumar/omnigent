"""An Urgent task sorts first, carries a red mark, and its question raises one notice.

Real server, built web app: a Low task is filed first, then a task set Urgent in the
New task modal. The Urgent one leads the list with its mark. An agent then asks the
person a question on each, and only the Urgent question raises a desktop notice,
once, however often the list refreshes.
"""

from __future__ import annotations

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
from tests.e2e_ui.conftest import _BUILD_OUTPUT, _REPO_ROOT

_DESKTOP = pytest.mark.browser_context_args(viewport={"width": 1400, "height": 900})

# The desktop app's notices, recorded: a browser under test can't show real ones.
_RECORD_NOTICES = """
window.__notices = [];
window.Notification = class {
  static permission = "granted";
  static requestPermission() { return Promise.resolve("granted"); }
  constructor(title, options) { window.__notices.push({ title, body: options && options.body }); }
  close() {}
};
"""


@pytest.fixture
def board_server(
    built_spa: None, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[tuple[str, str]]:
    """A server with project boards on; yields its URL and database URI.

    One per attempt: the inbox lists every project's tasks, and a rerun must not see
    the tasks and noticed questions of the attempt before it.
    """
    root: Path = tmp_path_factory.mktemp("task_priority_server")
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


def _ask(db_uri: str, project_id: str, ticket_id: str, person: str, question: str) -> None:
    """An agent's question, as a worker session raises it: routed to the person who filed."""
    ask = Ask(QUESTION, (person,), question)
    SqlAlchemyProjectTicketStore(db_uri).edit_ticket(
        project_id,
        ticket_id,
        actor=EventActor(user_id=person, session_id=uuid.uuid4().hex),
        edit=lambda _project, ticket, _event: TicketChange(
            labels=[*ticket.labels, {"key": "needs-human", "value": question}],
            events=[(ASK_EVENT, ask.payload())],
        ),
    )


def _notices(page: Page) -> list[dict[str, str]]:
    return page.evaluate("window.__notices")


@_DESKTOP
@pytest.mark.timeout(300)
def test_an_urgent_task_sorts_first_is_marked_and_its_question_notifies_once(
    page: Page, board_server: tuple[str, str]
) -> None:
    base_url, db_uri = board_server
    project_name = f"ops-{uuid.uuid4().hex[:6]}"
    project_id = str(
        _post(
            base_url,
            "/v1/projects",
            {"name": project_name, "config": {"host_type": "managed"}},
        )["id"]
    )
    httpx.put(
        f"{base_url}/v1/projects/{project_id}/factory", json={"enabled": True}, timeout=30.0
    ).raise_for_status()
    low = _post(
        base_url,
        f"/v1/projects/{project_id}/tickets",
        {"title": "Tidy the runbook", "priority": 4},  # Low
    )
    me = str(low["requested_by"])

    page.add_init_script(_RECORD_NOTICES)
    page.goto(f"{base_url}/inbox")
    # New tasks nobody has picked up yet wait under To do.
    to_do = page.get_by_test_id("global-tasks-group-to-do")
    expect(to_do.get_by_text("Tidy the runbook")).to_be_visible(timeout=60_000)

    page.get_by_test_id("global-tasks-new").click()
    dialog = page.get_by_test_id("new-task-dialog")
    dialog.get_by_label("Task title").fill("Checkout is down")
    # Assign to leads with the agents; file this one on the Low task's project.
    dialog.get_by_test_id("new-task-assign").click()
    page.get_by_test_id("new-task-assign-options").get_by_role(
        "group", name="Projects"
    ).get_by_text(project_name, exact=True).click()
    expect(dialog.get_by_test_id("new-task-assign")).to_contain_text(project_name)
    dialog.get_by_label("Priority").click()
    page.get_by_role("option", name="Urgent", exact=True).click()
    dialog.get_by_role("button", name="Create task").click()
    expect(dialog).to_be_hidden(timeout=30_000)

    rows = to_do.locator('[data-testid^="global-task-"]')
    expect(rows).to_have_count(2, timeout=30_000)
    expect(rows.first).to_contain_text("Checkout is down")
    expect(rows.first.get_by_test_id("urgent-mark")).to_be_visible()
    expect(rows.nth(1).get_by_test_id("urgent-mark")).to_have_count(0)
    tickets = httpx.get(f"{base_url}/v1/projects/{project_id}/tickets", timeout=20.0).json()
    urgent = next(t for t in tickets["data"] if t["title"] == "Checkout is down")
    assert urgent["priority"] == 1  # Urgent

    _ask(db_uri, project_id, str(low["id"]), me, "Keep the old section?")
    _ask(db_uri, project_id, str(urgent["id"]), me, "Roll back or patch forward?")

    needs_you = page.get_by_test_id("global-tasks-needs-you")
    expect(needs_you.get_by_text("Roll back or patch forward?")).to_be_visible(timeout=30_000)
    expect(needs_you.locator('[data-testid^="global-task-"]').first).to_contain_text(
        "Checkout is down"
    )
    page.wait_for_function("window.__notices.length > 0", timeout=30_000)
    # Several refreshes later there's still the one notice, and none for the Low question.
    page.wait_for_timeout(12_000)  # custom-lint: disable=sleep-then-assert -- no extra notice
    assert _notices(page) == [
        {"title": "Urgent: Checkout is down", "body": "Roll back or patch forward?"}
    ]
    # A reload remembers the question was noticed.
    page.reload()
    expect(needs_you.get_by_text("Roll back or patch forward?")).to_be_visible(timeout=30_000)
    page.wait_for_timeout(12_000)
    assert _notices(page) == []
