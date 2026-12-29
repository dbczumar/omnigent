"""The one-time notice a person gets when they first give a shared Omni Agent a task.

A person's chat reads only their own tasks, but the agent's Managers see every task
on its board. So the first task someone records puts a notice in their thread
saying so. A label on the thread, set atomically, records that it was shown, so it
shows once per person and agent (each person has one thread with an agent).
"""

from __future__ import annotations

import logging
import time
import uuid
from typing import TYPE_CHECKING, Any

from omnigent.entities.conversation import NewConversationItem, parse_item_data
from omnigent.omni_agents.scope import _root, front_lead_scope

if TYPE_CHECKING:
    from omnigent.entities import Conversation
    from omnigent.factory.runtime import FactoryRuntime

_logger = logging.getLogger(__name__)

#: The ``event_type`` of the ``resource_event`` thread item the web renders.
TASK_VISIBILITY_NOTICE_EVENT_TYPE = "omni.task.visibility_notice"

#: The thread label recording that the notice was shown.
TASK_VISIBILITY_NOTICE_LABEL_KEY = "omni-task-notice"

TASK_VISIBILITY_NOTICE_TEXT = (
    "Your tasks are private to you in this chat, but this agent's Managers can see "
    "every task on its board, including this one."
)


def record_first_task_notice(
    factory: FactoryRuntime, conversation: Conversation, ticket_id: str | None
) -> str | None:
    """Put the notice in the person's thread if this is their first task; return its text.

    Returns ``None`` when the notice was already shown, couldn't be saved (the next
    task tries again), or the session isn't a
    person's chat (a team session, or a server without sign-in, where the one user
    is the only Manager). Runs off the event loop.

    :param factory: The server's Factory runtime.
    :param conversation: The session that recorded the task.
    :param ticket_id: The new task's id, kept on the item for the web.
    """
    from omnigent.runtime import session_stream

    scope = front_lead_scope(factory, conversation)
    store = factory.conversation_store
    if scope is None or scope.person is None or store is None:
        return None
    thread = _root(factory, conversation)
    if thread is None:
        return None
    if not store.set_labels_if_match(
        thread.id,
        {TASK_VISIBILITY_NOTICE_LABEL_KEY: None},
        {TASK_VISIBILITY_NOTICE_LABEL_KEY: "shown"},
    ):
        return None
    item_data: dict[str, Any] = {
        "event_type": TASK_VISIBILITY_NOTICE_EVENT_TYPE,
        "resource_id": ticket_id or "",
        "resource_type": "ticket",
        "resource": {"text": TASK_VISIBILITY_NOTICE_TEXT},
    }
    response_id = f"task_notice_{uuid.uuid4().hex}"
    try:
        persisted = store.append(
            thread.id,
            [
                NewConversationItem(
                    type="resource_event",
                    response_id=response_id,
                    data=parse_item_data("resource_event", item_data),
                )
            ],
        )
    except Exception:  # the task is recorded either way
        _logger.exception(
            "omni task notice: could not record it for session=%s",
            thread.id,
            extra={"session_id": thread.id},
        )
        # Clear the mark so the person's next task shows it; a repeat beats never.
        try:
            store.delete_label(thread.id, TASK_VISIBILITY_NOTICE_LABEL_KEY)
        except Exception:
            _logger.exception("omni task notice: could not clear the mark on %s", thread.id)
        return None
    item_id = persisted[0].id if persisted else None
    session_stream.publish(
        thread.id,
        {
            "type": "response.output_item.done",
            "item": {
                "id": item_id,
                "type": "resource_event",
                "response_id": response_id,
                "created_at": int(time.time()),
                **item_data,
            },
        },
    )
    return TASK_VISIBILITY_NOTICE_TEXT
