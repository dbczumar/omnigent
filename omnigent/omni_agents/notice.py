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
from omnigent.runner.launch_failure import short_model_name
from omnigent.server.auth import LEVEL_MANAGE, RESERVED_USER_LOCAL, RESERVED_USER_PUBLIC

if TYPE_CHECKING:
    from omnigent.entities import Conversation
    from omnigent.factory.runtime import FactoryRuntime
    from omnigent.stores.conversation_store import ConversationStore

_logger = logging.getLogger(__name__)

#: The ``event_type`` of the ``resource_event`` thread item the web renders.
TASK_VISIBILITY_NOTICE_EVENT_TYPE = "omni.task.visibility_notice"

#: The thread label recording that the notice was shown.
TASK_VISIBILITY_NOTICE_LABEL_KEY = "omni-task-notice"

#: The ``event_type`` of the notice that an automation's run stopped on the model's budget.
BUDGET_STOP_NOTICE_EVENT_TYPE = "omni.agent.budget_stop_notice"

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


def budget_stop_notice_text(automation: str, model: str | None) -> str:
    """The notice that an automation stopped because the model's budget ran out."""
    budget = f"the model's budget ({short_model_name(model)})" if model else "the model's budget"
    return f"{automation} stopped: {budget} is used up. Pick another model for it to keep going."


def cost_cap_notice_text(automation: str, outcome: str) -> str:
    """The notice that an automation's run stopped at its cost budget, saying what it filed."""
    return f"{automation}: {outcome} Raise its budget if it needs more for each run."


def unchecked_notice_text(automation: str, reason: str) -> str:
    """The notice that an automation's run couldn't do its check."""
    reason = reason.strip().rstrip(".")
    return (
        f"{automation} couldn't do its check: {reason}. "
        "Its run is marked failed; it tries again at its next run."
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
    try:
        item_id = _append_notice(store, thread.id, item_data)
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
    _publish_notice(thread.id, item_id, item_data)
    return text


def record_budget_stop_notice(
    store: ConversationStore, thread_id: str, label_key: str, text: str
) -> bool:
    """Put an automation notice in *thread_id* once per *label_key*; returns whether it was put.

    The label is set atomically first, so repeated runs that hit the same budget don't
    repeat the notice. A failed append clears the label, so the next run tries again.
    """
    if not store.set_labels_if_match(thread_id, {label_key: None}, {label_key: "shown"}):
        return False
    item_data: dict[str, Any] = {
        "event_type": BUDGET_STOP_NOTICE_EVENT_TYPE,
        "resource_id": "",
        "resource_type": "automation",
        "resource": {"text": text},
    }
    try:
        item_id = _append_notice(store, thread_id, item_data)
    except Exception:
        _logger.exception("omni budget notice: could not record it for session=%s", thread_id)
        try:
            store.delete_label(thread_id, label_key)
        except Exception:
            _logger.exception("omni budget notice: could not clear the mark on %s", thread_id)
        return False
    _publish_notice(thread_id, item_id, item_data)
    return True


def _append_notice(
    store: ConversationStore, thread_id: str, item_data: dict[str, Any]
) -> tuple[str | None, str]:
    """Append a notice item to *thread_id*; returns its item id and response id."""
    response_id = f"task_notice_{uuid.uuid4().hex}"
    persisted = store.append(
        thread_id,
        [
            NewConversationItem(
                type="resource_event",
                response_id=response_id,
                data=parse_item_data("resource_event", item_data),
            )
        ],
    )
    return (persisted[0].id if persisted else None), response_id


def _publish_notice(
    thread_id: str, ids: tuple[str | None, str], item_data: dict[str, Any]
) -> None:
    """Show an appended notice in the open chat. It's saved either way, so a failed
    publish keeps its mark: the next reload shows it."""
    from omnigent.runtime import session_stream

    item_id, response_id = ids
    session_stream.publish(
        thread_id,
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


#: The line a chat shows the moment its agent starts recording a task.
RECORDING_NOTICE_EVENT_TYPE = "omni.task.recording_notice"
#: Marks a recording line's record call as finished, so the line gives way to what followed.
RECORDING_SETTLED_EVENT_TYPE = "omni.task.recording_settled"


def recording_line(title: str, via: str | None = None) -> str:
    """What the chat says while *title* is being recorded, or handed to the agent *via*."""
    if via is not None:
        return f"Handing \u201c{title}\u201d to {via}\u2026"
    return f"On it: recording \u201c{title}\u201d\u2026"


def post_recording_notice(
    store: ConversationStore, chat_id: str, text: str, *, hand_off: bool = False
) -> str | None:
    """Show *text* in *chat_id* at once; returns the line's id, or ``None`` if it wasn't saved.

    The model's reply waits on the whole record call, so without it the chat shows nothing
    until filing ends. A *hand_off* line is marked so the chat shows the task's New card
    below the reply that announces the hand-off. Best effort: the task is recorded either way.
    """
    recording_id = uuid.uuid4().hex
    resource: dict[str, Any] = {"text": text}
    if hand_off:
        resource["hand_off"] = True
    item_data: dict[str, Any] = {
        "event_type": RECORDING_NOTICE_EVENT_TYPE,
        "resource_id": recording_id,
        "resource_type": "task_recording",
        "resource": resource,
    }
    try:
        ids = _append_notice(store, chat_id, item_data)
    except Exception:  # the task is recorded either way
        _logger.warning("Couldn't show a task's recording line in %s", chat_id, exc_info=True)
        return None
    try:
        _publish_notice(chat_id, ids, item_data)
    except Exception:  # saved, so a reload shows it
        _logger.warning("Couldn't publish a task's recording line in %s", chat_id, exc_info=True)
    return recording_id


def post_recording_settled(
    store: ConversationStore, chat_id: str, recording_id: str, ticket_id: str | None
) -> None:
    """Mark the recording line *recording_id* finished: filed as *ticket_id*, or not filed."""
    item_data: dict[str, Any] = {
        "event_type": RECORDING_SETTLED_EVENT_TYPE,
        "resource_id": recording_id,
        "resource_type": "task_recording",
        "resource": {"ticket_id": ticket_id},
    }
    try:
        ids = _append_notice(store, chat_id, item_data)
    except Exception:  # a reload still shows what followed the line
        _logger.warning("Couldn't settle a task's recording line in %s", chat_id, exc_info=True)
        return
    try:
        _publish_notice(chat_id, ids, item_data)
    except Exception:  # saved, so a reload settles it
        _logger.warning("Couldn't publish a task's settled line in %s", chat_id, exc_info=True)
