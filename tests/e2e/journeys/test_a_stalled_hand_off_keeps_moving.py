"""Journeys: a hand-off the other agent never starts keeps moving, with no question.

The person's chat handed a task to a newly made agent whose session never started. Once
the stall window passes, the server's failure watch tells the chat. The chat makes the
call itself: it re-routes the task to another agent or takes it on with its own workers,
and tells the person after. Nothing waits in Needs you for the person to choose.
"""

from __future__ import annotations

import time
from typing import Any

import pytest
import sqlalchemy as sa

from omnigent.db.db_models import SqlProjectTicket
from omnigent.entities import MessageData, NewConversationItem
from omnigent.entities.conversation import FAILURE_WATCH_ORIGIN
from omnigent.factory.project_settings import factory_settings
from omnigent.factory.stages import project_stages
from omnigent.factory.stall import HANDED_OFF_LABEL
from omnigent.factory.ticket_store import EventActor, SqlAlchemyProjectTicketStore
from omnigent.factory.ticket_workers import WORKER_INVOLVEMENTS
from omnigent.omni_agents.hand_offs import (
    HAND_OFF_CHAT_LABEL,
    HAND_OFF_STALL_SECONDS,
    HAND_OFF_THREAD_LABEL,
    hand_off_item_id,
)
from omnigent.omni_agents.scope import TASK_LABEL_KEY
from omnigent.stores.conversation_store import STARTUP_LABEL
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.e2e.journeys.conftest import OWNER
from tests.e2e.learning._stack import TURN_TIMEOUT_S, AgentStack

_RECEIVER = "Docs Writing"
_TITLE = "Write the export guide"
_DESCRIPTION = (
    "Write a short guide, docs/export.md, on exporting a report as CSV: one paragraph and "
    "three numbered steps."
)
#: The seeded task is already a window and a minute old. The watch's first note may only
#: offer to send it once more; the second, two windows after the hand-off, is the one that
#: has the chat take it on. So the loop covers both notes, then the chat's turn after them.
_MOVE_WITHIN_S = 2 * HAND_OFF_STALL_SECONDS + TURN_TIMEOUT_S
_POLL_S = 5.0


def _new_agent(agent: AgentStack, name: str) -> str:
    """Make and activate an agent as the owner, the way the Agents page does."""
    created = agent.client(OWNER).post(
        "/v1/omni-agents", json={"name": name, "instructions": "You write product docs."}
    )
    assert created.status_code == 200, created.text
    agent_id = str(created.json()["id"])
    activated = agent.client(OWNER).post(f"/v1/omni-agents/{agent_id}/activate")
    assert activated.status_code == 200, activated.text
    return agent_id


def _stalled_hand_off(agent: AgentStack, chat_id: str) -> tuple[str, str]:
    """A task *chat_id* handed to the receiver past the stall window, whose start failed.

    Returns the task's id and the receiver's thread.
    """
    db_uri = agent.stack.database_uri
    conversations = SqlAlchemyConversationStore(db_uri)
    # A receiver's thread runs the handing chat's session agent, as a real hand-off's does.
    chat = agent.client(OWNER).get(f"/v1/sessions/{chat_id}", params={"include_items": "false"})
    assert chat.status_code == 200, chat.text
    thread = conversations.create_conversation(
        title=_RECEIVER, agent_id=str(chat.json()["agent_id"]), labels={STARTUP_LABEL: "failed"}
    )
    project = SqlAlchemyProjectStore(db_uri).get(agent.project_id, user_id=OWNER)
    assert project is not None
    ticket = SqlAlchemyProjectTicketStore(db_uri).create_ticket(
        agent.project_id,
        title=_TITLE,
        description=_DESCRIPTION,
        actor=EventActor(user_id=OWNER),
        stage_id=project_stages(factory_settings(project.config)).stages[0].id,
        labels=[
            # Only a task (not a bare ticket) can be taken over.
            {"key": TASK_LABEL_KEY, "value": ""},
            {"key": HANDED_OFF_LABEL, "value": _RECEIVER},
            {"key": "waiting", "value": f"on {_RECEIVER}, which does it"},
            {"key": HAND_OFF_THREAD_LABEL, "value": thread.id},
            {"key": HAND_OFF_CHAT_LABEL, "value": chat_id},
        ],
    )
    conversations.append(
        thread.id,
        [
            NewConversationItem(
                response_id="hand-off",
                type="message",
                stable_id=hand_off_item_id(ticket.id, thread.id),
                data=MessageData(
                    role="user",
                    content=[{"type": "input_text", "text": f"{_TITLE}\n\n{_DESCRIPTION}"}],
                ),
            )
        ],
    )
    engine = sa.create_engine(db_uri)
    try:
        with engine.begin() as connection:
            connection.execute(
                sa.update(SqlProjectTicket)
                .where(
                    SqlProjectTicket.project_id == agent.project_id,
                    SqlProjectTicket.id == ticket.id,
                )
                .values(created_at=int(time.time()) - HAND_OFF_STALL_SECONDS - 60)
            )
    finally:
        engine.dispose()
    return ticket.id, thread.id


def _labels(ticket: dict[str, Any]) -> dict[str, str]:
    return {str(label.get("key")): str(label.get("value", "")) for label in ticket["labels"]}


def _tickets(agent: AgentStack, **params: str) -> list[dict[str, Any]]:
    """Every ticket on the agent's board, as the owner lists it, with *params* as filters."""
    found: list[dict[str, Any]] = []
    after: str | None = None
    while True:
        response = agent.client(OWNER).get(
            f"/v1/projects/{agent.project_id}/tickets",
            params={**params, "limit": 100, **({"after": after} if after else {})},
        )
        assert response.status_code == 200, response.text
        body = response.json()
        found.extend(body.get("data", []))
        after = body.get("next_cursor")
        if not after:
            return found


def _re_routed(
    agent: AgentStack, ticket_id: str, chat_id: str, stalled_thread: str, seeded_at: int
) -> bool:
    """Whether the chat sent the task on: a new thread on it, or a new hand-off filed.

    Handing it to an agent files a new task carrying the chat, so a re-send to the same
    receiver counts as well as one to another agent.
    """
    thread = _labels(agent.ticket(OWNER, ticket_id)).get(HAND_OFF_THREAD_LABEL)
    if thread and thread != stalled_thread:
        return True
    return any(
        str(ticket["id"]) != ticket_id
        and int(ticket.get("created_at") or 0) >= seeded_at
        and _labels(ticket).get(HAND_OFF_CHAT_LABEL) == chat_id
        for ticket in _tickets(agent)
    )


def _moved(
    agent: AgentStack, ticket_id: str, chat_id: str, stalled_thread: str, seeded_at: int
) -> str | None:
    """How the task moved on: ``"taken on"`` by a worker, ``"re-routed"``, or None yet."""
    if any(
        link.get("involvement") in WORKER_INVOLVEMENTS
        for link in agent.task_session_links(OWNER, ticket_id)
    ):
        return "taken on"
    if _re_routed(agent, ticket_id, chat_id, stalled_thread, seeded_at):
        return "re-routed"
    return None


def _chat_items(agent: AgentStack, chat_id: str) -> list[dict[str, Any]]:
    response = agent.client(OWNER).get(f"/v1/sessions/{chat_id}")
    assert response.status_code == 200, response.text
    return list(response.json().get("items", []))


def _last_watch_note(items: list[dict[str, Any]]) -> int | None:
    """The index of the failure watch's last note to the chat, if it sent one."""
    found = None
    for index, item in enumerate(items):
        data = item.get("data") if isinstance(item.get("data"), dict) else item
        if FAILURE_WATCH_ORIGIN in (data.get("origin"), item.get("origin")):
            found = index
    return found


def _needs_you(agent: AgentStack) -> list[dict[str, Any]]:
    return _tickets(agent, needs="you")


@pytest.mark.timeout(int(HAND_OFF_STALL_SECONDS + _MOVE_WITHIN_S + TURN_TIMEOUT_S) + 600)
def test_a_hand_off_the_receiver_never_starts_moves_on_with_no_question(
    agent: AgentStack,
) -> None:
    _new_agent(agent, _RECEIVER)
    chat = agent.chat(OWNER)
    agent.send(OWNER, chat, "Hi. Nothing to do yet; reply in one line.")
    seeded_at = int(time.time())
    ticket_id, stalled_thread = _stalled_hand_off(agent, chat)

    deadline = time.monotonic() + _MOVE_WITHIN_S
    how: str | None = None
    while time.monotonic() < deadline:
        ask = agent.open_ask(OWNER, ticket_id)
        assert ask is None, f"the stalled hand-off waits on the person: {ask}"
        how = _moved(agent, ticket_id, chat, stalled_thread, seeded_at)
        if how:
            break
        time.sleep(_POLL_S)
    assert how, (
        f"the stalled hand-off {ticket_id} never moved on: {agent.ticket(OWNER, ticket_id)}\n"
        f"{agent.stack.log_tail()}"
    )
    # Moving on is the agent's call: nothing waits on the person for it.
    assert agent.open_ask(OWNER, ticket_id) is None
    assert not _needs_you(agent), f"the move left a question for the person: {_needs_you(agent)}"
    # The person hears about it after, in the chat, as a reply to the watch's note that
    # tells rather than asks.
    note = _last_watch_note(_chat_items(agent, chat))
    assert note is not None, f"the failure watch never told the chat: {_chat_items(agent, chat)}"
    reply = agent.wait_turn(OWNER, chat, after=note + 1).text.strip()
    assert reply, f"the task was {how} without a word to the person"
    assert not reply.endswith("?"), f"the chat asked the person instead of telling them: {reply}"
