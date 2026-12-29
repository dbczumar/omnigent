"""The one-time notice a person gets when they first give a shared Omni Agent a task.

A person's chat reads only their own tasks, but the agent's owner and Managers see
every task on its board. So the first task someone records, on an agent someone else
manages, puts a notice in their thread naming who can see it. A label on the thread,
set atomically, records that it was shown, so it shows once per person and agent
(each person has one thread with an agent). An agent only its person manages, such
as Omni, gets no notice: nobody else sees its tasks.
"""

from __future__ import annotations

import logging
import time
import uuid
from typing import TYPE_CHECKING, Any

from omnigent.entities.conversation import NewConversationItem, parse_item_data
from omnigent.factory.mentions import person_display_name
from omnigent.omni_agents.scope import _root, front_lead_scope
from omnigent.server.auth import LEVEL_MANAGE, RESERVED_USER_LOCAL, RESERVED_USER_PUBLIC

if TYPE_CHECKING:
    from omnigent.entities import Conversation
    from omnigent.factory.runtime import FactoryRuntime

_logger = logging.getLogger(__name__)

#: The ``event_type`` of the ``resource_event`` thread item the web renders.
TASK_VISIBILITY_NOTICE_EVENT_TYPE = "omni.task.visibility_notice"

#: The thread label recording that the notice was shown.
TASK_VISIBILITY_NOTICE_LABEL_KEY = "omni-task-notice"

#: The notice when who else manages the agent couldn't be read.
TASK_VISIBILITY_NOTICE_TEXT = (
    "Your tasks are private to you in this chat, but this agent's Managers can see "
    "every task it works on, including this one."
)

#: Most people the notice names; past it, it counts the rest.
NOTICE_NAMES_MAX = 3
_GRANTS_PAGE = 100
_GRANT_PAGES_MAX = 5


def task_visibility_notice_text(viewers: list[str]) -> str:
    """The notice naming *viewers*, the people other than this one who see every task."""
    names = [person_display_name(viewer) for viewer in viewers[:NOTICE_NAMES_MAX]]
    rest = len(viewers) - len(names)
    if rest:
        names.append(f"{rest} other{'s' if rest > 1 else ''}")
    listed = names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"
    verb = "manages" if len(viewers) == 1 else "manage"
    return (
        f"Your tasks are private to you in this chat, but {listed}, who {verb} this "
        "agent, can see every task it works on, including this one."
    )


def _other_viewers(factory: FactoryRuntime, project_id: str, person: str) -> list[str] | None:
    """Who besides *person* sees the agent's whole board: its owner and its Managers.

    Each must hold Manager now by the server's own access rules, so a stored share
    that doesn't apply (sharing off, say) names no one. ``None`` when they couldn't
    all be read, so the notice says so without names; it never fails the task.
    """
    try:
        project = factory.project(project_id, refresh_gate=False)
        if project is None:
            return None
        candidates: list[str] = [project.user_id] if project.user_id else []
        after = None
        for _ in range(_GRANT_PAGES_MAX):
            page = factory.project_grants(project, after=after, limit=_GRANTS_PAGE)
            candidates.extend(g.user_id for g in page.items if g.level == LEVEL_MANAGE)
            if page.next_cursor in (None, after):
                break
            after = page.next_cursor
        else:
            return None
        return [
            viewer
            for viewer in dict.fromkeys(candidates)
            if viewer != person
            and viewer not in (RESERVED_USER_LOCAL, RESERVED_USER_PUBLIC)
            and factory.project_level(project, viewer) == LEVEL_MANAGE
        ]
    except Exception:
        _logger.warning(
            "omni task notice: couldn't read the Managers of %s", project_id, exc_info=True
        )
        return None


def record_first_task_notice(
    factory: FactoryRuntime, conversation: Conversation, ticket_id: str | None
) -> str | None:
    """Put the notice in the person's thread if this is their first task; return its text.

    Returns ``None`` when the notice was already shown, couldn't be saved (the next
    task tries again), nobody else manages the agent (it stays unshown, so a task
    after someone else is made a Manager shows it), or the session isn't a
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
    if thread.labels.get(TASK_VISIBILITY_NOTICE_LABEL_KEY) is not None:
        return None
    viewers = _other_viewers(factory, scope.project_id, scope.person)
    if viewers == []:
        return None
    text = TASK_VISIBILITY_NOTICE_TEXT if viewers is None else task_visibility_notice_text(viewers)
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
        "resource": {"text": text},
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
    return text
