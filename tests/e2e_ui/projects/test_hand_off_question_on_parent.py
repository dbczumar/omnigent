"""A question asked down a task's hand-off shows on the task, and is answered there.

Real server, built web app: a task on one board asks nothing itself, and is handed off to a
ticket on another board, linked by that ticket's reference. That ticket asks the viewer a
question with choices. Opening the task shows the question in its "Question for you" card,
naming the other board's ticket, and a choice clicked there resolves the ask on that ticket,
not the task.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from playwright.sync_api import Page, expect

from omnigent.entities import MessageData, NewConversationItem
from omnigent.factory.asks import ASK_EVENT, QUESTION, Ask
from omnigent.factory.stall import HANDED_OFF_LABEL
from omnigent.factory.ticket_store import EventActor, SqlAlchemyProjectTicketStore, TicketChange
from omnigent.omni_agents.hand_off_link import HAND_OFF_TASK_LABEL
from omnigent.omni_agents.hand_offs import (
    ASKED_BY_LABEL,
    HAND_OFF_CHAT_LABEL,
    HAND_OFF_REF_LABEL,
    HAND_OFF_THREAD_LABEL,
    hand_off_item_id,
)
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from tests._helpers.compat import compat_server_cwd, server_executable, server_pythonpath
from tests._helpers.live_server import isolated_local_server
from tests.e2e_ui.conftest import _BUILD_OUTPUT, _REPO_ROOT

_DESKTOP = pytest.mark.browser_context_args(viewport={"width": 1400, "height": 900})
_QUESTION = "Ship the build to production tonight, or hold it for the morning freeze review?"
_CHOICE = "Hold it"


@pytest.fixture(scope="module")
def board_server(
    built_spa: None, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[tuple[str, str]]:
    """A server with project boards on; yields its URL and database URI."""
    root: Path = tmp_path_factory.mktemp("hand_off_question_server")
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
    board = str(
        _post(base_url, "/v1/projects", {"name": name, "config": {"host_type": "managed"}})["id"]
    )
    httpx.put(
        f"{base_url}/v1/projects/{board}/factory", json={"enabled": True}, timeout=30.0
    ).raise_for_status()
    return board


def _ticket(base_url: str, board: str, ticket_id: str) -> dict[str, object]:
    resp = httpx.get(f"{base_url}/v1/projects/{board}/tickets/{ticket_id}", timeout=20.0)
    resp.raise_for_status()
    return resp.json()


def _handed_off_task(base_url: str, db_uri: str) -> dict[str, object]:
    """A task without an ask, handed off to a ticket on another board that asks the viewer."""
    home = _board(base_url, f"home-{uuid.uuid4().hex[:6]}")
    other_name = f"Deploys {uuid.uuid4().hex[:6]}"
    other = _board(base_url, other_name)
    # A ticket on the other board first, so the two tickets' numbers differ.
    _post(base_url, f"/v1/projects/{other}/tickets", {"title": "Earlier work"})
    task = _post(base_url, f"/v1/projects/{home}/tickets", {"title": "Ship the build"})
    task_id, me = str(task["id"]), str(task["requested_by"])
    conversations = SqlAlchemyConversationStore(db_uri)
    chat = conversations.create_conversation(title="Home chat", project_id=home)
    thread = conversations.create_conversation(title="Deploys thread", project_id=other)
    # The request the server delivered into the other board's thread is the hand-off's proof.
    conversations.append(
        thread.id,
        [
            NewConversationItem(
                response_id="turn-1",
                type="message",
                stable_id=hand_off_item_id(task_id, thread.id),
                data=MessageData(
                    role="user", content=[{"type": "input_text", "text": "Ship the build"}]
                ),
            )
        ],
    )
    receiver = _post(base_url, f"/v1/projects/{other}/tickets", {"title": "Ship the build"})
    receiver_id = str(receiver["id"])
    tickets = SqlAlchemyProjectTicketStore(db_uri)
    actor = EventActor(user_id=me, session_id=uuid.uuid4().hex)
    tickets.edit_ticket(
        home,
        task_id,
        actor=actor,
        edit=lambda _project, ticket, _event: TicketChange(
            labels=[
                *ticket.labels,
                {"key": HANDED_OFF_LABEL, "value": other_name},
                {"key": HAND_OFF_CHAT_LABEL, "value": chat.id},
                {"key": HAND_OFF_THREAD_LABEL, "value": thread.id},
                {"key": HAND_OFF_TASK_LABEL, "value": f"{other}:{receiver_id}"},
            ]
        ),
    )
    tickets.edit_ticket(
        other,
        receiver_id,
        actor=actor,
        edit=lambda _project, ticket, _event: TicketChange(
            labels=[
                *ticket.labels,
                {"key": ASKED_BY_LABEL, "value": chat.id},
                {"key": HAND_OFF_REF_LABEL, "value": f"{home}:{task_id}"},
                {"key": "needs-human", "value": "ship"},
            ],
            events=[
                (
                    ASK_EVENT,
                    Ask(QUESTION, (me,), _QUESTION, options=("Ship tonight", _CHOICE)).payload(),
                )
            ],
        ),
    )
    return {
        "home": home,
        "number": task["number"],
        "task_id": task_id,
        "other": other,
        "other_name": other_name,
        "receiver_id": receiver_id,
        "receiver_number": receiver["number"],
    }


def _comments(base_url: str, board: str, ticket_id: str) -> list[str]:
    events = httpx.get(
        f"{base_url}/v1/projects/{board}/tickets/{ticket_id}/events", timeout=20.0
    ).json()["data"]
    return [str(e["payload"].get("text")) for e in events if e["kind"] == "comment"]


@_DESKTOP
@pytest.mark.timeout(300)
def test_a_hand_off_question_is_answered_from_the_handed_off_task(
    page: Page, board_server: tuple[str, str]
) -> None:
    base_url, db_uri = board_server
    seeded = _handed_off_task(base_url, db_uri)
    home, other, receiver_id = seeded["home"], seeded["other"], seeded["receiver_id"]
    assert _ticket(base_url, str(other), str(receiver_id))["ask"] is not None

    page.goto(f"{base_url}/projects/{home}/T-{seeded['number']}")
    card = page.get_by_test_id("factory-ticket-decision")
    expect(card).to_be_visible(timeout=60_000)
    expect(card.get_by_text("Question for you")).to_be_visible()
    expect(card.get_by_test_id("factory-ticket-decision-asked-on")).to_contain_text(
        f"On T-{seeded['receiver_number']} in {seeded['other_name']}"
    )
    expect(card.get_by_text(_QUESTION, exact=True)).to_be_visible()

    card.get_by_role("button", name=_CHOICE, exact=True).click()
    expect(page.get_by_test_id("factory-ticket-decision")).to_have_count(0, timeout=30_000)
    assert f"Decision: {_CHOICE}" in _comments(base_url, str(other), str(receiver_id))
    assert f"Decision: {_CHOICE}" not in _comments(base_url, str(home), str(seeded["task_id"]))
    assert _ticket(base_url, str(other), str(receiver_id))["ask"] is None
