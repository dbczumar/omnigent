"""A sub-task's open question shows on its parent task, in full, and is answered there.

Real server, built web app: a task asks nothing itself, while one of its sub-tasks asks the
viewer a long question with choices. Opening the task shows that question in its
"Question for you" card, naming the sub-task, and a choice clicked there is written to the
sub-task, not the task.
"""

from __future__ import annotations

import os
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
_PHONE = pytest.mark.browser_context_args(
    viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True
)
#: Longer than a sub-task row's preview line, so only a full rendering shows all of it.
_QUESTION = (
    "Should the retry worker keep the old idempotency keys for a week after the migration, "
    "so in-flight payments that started before it still deduplicate, or drop them at once "
    "and accept a short window of possible double charges?"
)
_CHOICE = "Drop them now"


@pytest.fixture(scope="module")
def board_server(
    built_spa: None, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[tuple[str, str]]:
    """A server with project boards on; yields its URL and database URI."""
    root: Path = tmp_path_factory.mktemp("subtask_question_server")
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


def _task_with_asking_subtask(base_url: str, db_uri: str) -> tuple[str, int, str, str]:
    """A task without an ask whose sub-task asks the viewer; returns the board, the task's
    number, its id and the sub-task's id."""
    board = str(
        _post(
            base_url,
            "/v1/projects",
            {"name": f"board-{uuid.uuid4().hex[:6]}", "config": {"host_type": "managed"}},
        )["id"]
    )
    httpx.put(
        f"{base_url}/v1/projects/{board}/factory", json={"enabled": True}, timeout=30.0
    ).raise_for_status()
    task = _post(base_url, f"/v1/projects/{board}/tickets", {"title": "Migrate payment retries"})
    task_id = str(task["id"])
    added = _post(
        base_url, f"/v1/projects/{board}/tickets/{task_id}/sub-tasks", {"title": "Retire old keys"}
    )
    sub_id = str(added["data"][0]["ticket_id"])  # type: ignore[index]
    me = str(task["requested_by"])
    SqlAlchemyProjectTicketStore(db_uri).edit_ticket(
        board,
        sub_id,
        actor=EventActor(user_id=me, session_id=uuid.uuid4().hex),
        edit=lambda _project, ticket, _event: TicketChange(
            labels=[*ticket.labels, {"key": "needs-human", "value": "keys"}],
            events=[
                (
                    ASK_EVENT,
                    Ask(
                        QUESTION, (me,), _QUESTION, options=("Keep them a week", _CHOICE)
                    ).payload(),
                )
            ],
        ),
    )
    return board, int(task["number"]), task_id, sub_id  # type: ignore[call-overload]


def _comments(base_url: str, board: str, ticket_id: str) -> list[str]:
    events = httpx.get(
        f"{base_url}/v1/projects/{board}/tickets/{ticket_id}/events", timeout=20.0
    ).json()["data"]
    return [str(e["payload"].get("text")) for e in events if e["kind"] == "comment"]


def _open_and_answer(page: Page, base_url: str, db_uri: str, shot: str) -> None:
    board, number, task_id, sub_id = _task_with_asking_subtask(base_url, db_uri)
    page.goto(f"{base_url}/projects/{board}/T-{number}")
    card = page.get_by_test_id("factory-ticket-decision")
    expect(card).to_be_visible(timeout=60_000)
    expect(card.get_by_text("Question for you")).to_be_visible()
    expect(card.get_by_test_id("factory-ticket-decision-asked-on")).to_contain_text(
        "Retire old keys"
    )
    expect(card.get_by_text(_QUESTION, exact=True)).to_be_visible()
    if shots := os.environ.get("OMNIGENT_E2E_SCREENSHOT_DIR"):
        Path(shots).mkdir(parents=True, exist_ok=True)
        card.scroll_into_view_if_needed()
        page.screenshot(path=str(Path(shots) / shot))

    card.get_by_role("button", name=_CHOICE, exact=True).click()
    expect(page.get_by_test_id("factory-ticket-decision")).to_have_count(0, timeout=30_000)
    assert f"Decision: {_CHOICE}" in _comments(base_url, board, sub_id)
    assert f"Decision: {_CHOICE}" not in _comments(base_url, board, task_id)


@_DESKTOP
@pytest.mark.timeout(300)
def test_a_subtask_question_is_answered_from_its_parent_task(
    page: Page, board_server: tuple[str, str]
) -> None:
    base_url, db_uri = board_server
    _open_and_answer(page, base_url, db_uri, "subtask-question-on-parent-desktop.png")


@_PHONE
@pytest.mark.timeout(300)
def test_a_subtask_question_is_answered_from_its_parent_task_on_a_phone(
    page: Page, board_server: tuple[str, str]
) -> None:
    base_url, db_uri = board_server
    _open_and_answer(page, base_url, db_uri, "subtask-question-on-parent-phone.png")
