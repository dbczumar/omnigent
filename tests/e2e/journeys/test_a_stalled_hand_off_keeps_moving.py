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
#: How long the watch's pass and the chat's turn get, past the stall window.
_MOVE_WITHIN_S = TURN_TIMEOUT_S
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


def _stalled_hand_off(agent: AgentStack, chat_id: str, receiver_id: str) -> tuple[str, str]:
    """A task *chat_id* handed to the receiver past the stall window, whose start failed.

    Returns the task's id and the receiver's thread.
    """
    db_uri = agent.stack.database_uri
    conversations = SqlAlchemyConversationStore(db_uri)
    thread = conversations.create_conversation(
        title=_RECEIVER, agent_id=receiver_id, labels={STARTUP_LABEL: "failed"}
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


def _moved(agent: AgentStack, ticket_id: str, stalled_thread: str) -> str | None:
    """How the task moved on: ``"taken on"`` by a worker, ``"re-routed"``, or None yet."""
    ticket = agent.ticket(OWNER, ticket_id)
    if any(
        link.get("involvement") in WORKER_INVOLVEMENTS
        for link in agent.task_session_links(OWNER, ticket_id)
    ):
        return "taken on"
    thread = _labels(ticket).get(HAND_OFF_THREAD_LABEL)
    if thread and thread != stalled_thread:
        return "re-routed"
    if ticket.get("completed_at") is not None:
        return "finished"
    return None


@pytest.mark.timeout(int(HAND_OFF_STALL_SECONDS + _MOVE_WITHIN_S) + 600)
def test_a_hand_off_the_receiver_never_starts_moves_on_with_no_question(
    agent: AgentStack,
) -> None:
    receiver_id = _new_agent(agent, _RECEIVER)
    chat = agent.chat(OWNER)
    agent.send(OWNER, chat, "Hi. Nothing to do yet; reply in one line.")
    ticket_id, stalled_thread = _stalled_hand_off(agent, chat, receiver_id)

    deadline = time.monotonic() + _MOVE_WITHIN_S
    how: str | None = None
    while time.monotonic() < deadline:
        ask = agent.open_ask(OWNER, ticket_id)
        assert ask is None, f"the stalled hand-off waits on the person: {ask}"
        how = _moved(agent, ticket_id, stalled_thread)
        if how:
            break
        time.sleep(_POLL_S)
    assert how, (
        f"the stalled hand-off {ticket_id} never moved on: {agent.ticket(OWNER, ticket_id)}\n"
        f"{agent.stack.log_tail()}"
    )
    # Moving on is the agent's call, and the person hears about it after, on the task.
    assert agent.open_ask(OWNER, ticket_id) is None
    assert agent.comments(OWNER, ticket_id) or agent.ticket(OWNER, ticket_id).get(
        "latest_update"
    ), f"the task was {how} without a word to the person"
