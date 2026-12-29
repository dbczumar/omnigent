"""A report the receiving agent couldn't deliver shows in the chat that handed it the task."""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import Any

from omnigent.entities import MessageData, NewConversationItem
from omnigent.factory.ticket_store import EventActor
from omnigent.omni_agents.hand_offs import (
    HAND_OFF_CHAT_LABEL,
    HAND_OFF_THREAD_LABEL,
    hand_off_item_id,
)
from omnigent.omni_agents.task_outcomes import post_undelivered_report
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.omni_agents.test_task_outcomes import _OWNER, _chat, _factory, _omni_project, _texts


def _runtime(db_uri: str) -> SimpleNamespace:
    factory = _factory(db_uri)
    projects = SqlAlchemyProjectStore(db_uri)
    store = SqlAlchemyConversationStore(db_uri)
    factory.project = lambda project_id, **_: projects.get(project_id, user_id=_OWNER)
    factory.session_conversation = lambda session_id, **_: store.get_conversation(session_id)
    return factory


def _handed_off(db_uri: str, *, delivered: bool = True) -> tuple[SimpleNamespace, str, Any, Any]:
    """Omni's chat, a task it handed to Deploys, and a session on Deploys' board."""
    factory = _runtime(db_uri)
    omni = _omni_project(db_uri)
    deploys = _omni_project(db_uri)
    chat_id = _chat(db_uri, omni.id)
    thread = factory.conversation_store.get_conversation(_chat(db_uri, deploys.id))
    task = factory.tickets.create_ticket(
        omni.id,
        title="Deploy the spring release",
        description="",
        stage_id="open",
        actor=EventActor(),
        labels=[
            {"key": HAND_OFF_CHAT_LABEL, "value": chat_id},
            {"key": HAND_OFF_THREAD_LABEL, "value": thread.id},
        ],
    )
    if delivered:
        factory.conversation_store.append(
            thread.id,
            [
                NewConversationItem(
                    response_id="hand-off",
                    type="message",
                    stable_id=hand_off_item_id(task.id, thread.id),
                    data=MessageData(
                        role="user", content=[{"type": "input_text", "text": "Deploy it."}]
                    ),
                )
            ],
        )
    back_office = factory.conversation_store.get_conversation(_chat(db_uri, deploys.id))
    return factory, chat_id, task, (back_office, deploys)


def test_a_refused_report_shows_once_in_the_chat_that_handed_off_the_task(db_uri: str) -> None:
    factory, chat_id, task, (back_office, deploys) = _handed_off(db_uri)
    for _ in range(2):
        post_undelivered_report(factory, back_office, chat_id)

    assert _texts(db_uri, chat_id) == [
        f"{deploys.name} tried to report back here on T-{task.number}, but the message was "
        f"refused. Open T-{task.number} for its latest."
    ]


def test_a_chat_that_handed_off_nothing_hears_nothing(db_uri: str) -> None:
    factory, chat_id, _task, (back_office, _deploys) = _handed_off(db_uri)
    other_id = _chat(db_uri, _omni_project(db_uri).id)
    post_undelivered_report(factory, back_office, other_id)
    stranger = factory.conversation_store.get_conversation(_chat(db_uri, uuid.uuid4().hex))
    post_undelivered_report(factory, stranger, chat_id)

    assert _texts(db_uri, other_id) == []
    assert _texts(db_uri, chat_id) == []


def test_labels_alone_are_no_hand_off(db_uri: str) -> None:
    """A board ticket can carry any labels; only the request the server sent counts."""
    factory, chat_id, _task, (back_office, _deploys) = _handed_off(db_uri, delivered=False)
    post_undelivered_report(factory, back_office, chat_id)

    assert _texts(db_uri, chat_id) == []
