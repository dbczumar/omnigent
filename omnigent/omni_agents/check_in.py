"""Omni's daily check-in: a built-in weekday-morning automation in its owner's thread.

Each run sends one prompt into the owner's thread with Omni, so the summary of
what's waiting on them lands where they already talk to it. The task belongs to
the owner like any automation they made, so they can pause, edit or delete it;
a deleted one isn't made again until a reset starts a new thread.

It names no agent project, unlike automations aimed at an agent: those run in a
session of their own, are told to stay out of people's chats and report one
outcome line, while this one runs in the chat and answers there.
"""

from __future__ import annotations

import logging
import uuid
from typing import TYPE_CHECKING, Any

from omnigent.db.db_models import current_workspace_id

if TYPE_CHECKING:
    from omnigent.entities import ScheduledTask
    from omnigent.stores.conversation_store import ConversationStore

_logger = logging.getLogger(__name__)

CHECK_IN_TASK_NAME = "Daily check-in"
CHECK_IN_PROMPT = "Daily check-in: check my sources and tell me what's on my plate."
CHECK_IN_RRULE = "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR;BYHOUR=8;BYMINUTE=0"
# On a thread that had a check-in, so one its owner deleted isn't made again.
CHECK_IN_LABEL_KEY = "omni_agent.check_in"
_TASK_ID_NAMESPACE = uuid.UUID("5b0f3f8e-9a0e-4c8e-9f55-3c2d7e1a6b41")


def check_in_task_id(owner: str | None) -> str:
    """The owner's check-in task id, fixed so two tabs opening at once make one task."""
    return uuid.uuid5(_TASK_ID_NAMESPACE, f"{current_workspace_id()}:{owner or ''}").hex


def ensure_check_in(
    app_state: Any,
    conversations: ConversationStore,
    owner: str | None,
    thread_id: str,
    timezone: str,
) -> ScheduledTask | None:
    """Keep the owner's check-in pointed at *thread_id* (blocking).

    Made on the thread's first open, then kept in step with the thread's agent and
    host, which a harness switch or a host move changes in place. Skipped while the
    thread runs in a sandbox, since a run can only continue a sandbox session its
    automation started; a check-in already made is paused instead.

    :returns: A task this call created, which the caller arms with :func:`arm` on
        the event loop; ``None`` otherwise.
    """
    store = getattr(app_state, "scheduled_task_store", None)
    if store is None:
        return None
    thread = conversations.get_conversation(thread_id)
    if thread is None or thread.agent_id is None:
        return None
    task_id = check_in_task_id(owner)
    existing = store.get(task_id)
    in_sandbox = _in_sandbox(app_state, thread)
    if existing is None:
        # The store purges a deleted task's row, so the thread remembers it had one.
        if in_sandbox or conversations.get_labels(thread_id, (CHECK_IN_LABEL_KEY,)):
            return None
        # Labeled first, so a row never exists without its label, which would let a
        # deleted check-in come back.
        conversations.set_labels(thread_id, {CHECK_IN_LABEL_KEY: task_id})
        try:
            task = store.create(
                scheduled_task_id=task_id,
                name=CHECK_IN_TASK_NAME,
                prompt=CHECK_IN_PROMPT,
                rrule=CHECK_IN_RRULE,
                user_id=owner,
                agent_id=thread.agent_id,
                timezone=timezone,
                # A morning missed while the last one still runs isn't worth a second pass.
                overlap_mode="skip",
                session_mode="continue",
                session_id=thread_id,
                host_id=thread.host_id,
            )
        except Exception:
            # Another tab's open made it first; the next open keeps it in step.
            if store.get(task_id) is None:
                conversations.delete_label(thread_id, CHECK_IN_LABEL_KEY)
                raise
            return None
        _logger.info("Provisioned Omni's daily check-in %s", task.id)
        return task
    if existing.state == "deleted":
        return None
    if in_sandbox:
        if existing.state == "active":
            store.update(task_id, state="paused")
        return None
    if (existing.session_id, existing.agent_id, existing.host_id) != (
        thread_id,
        thread.agent_id,
        thread.host_id,
    ):
        # A reset gave the owner a new thread, or the thread's harness or host changed.
        # The legacy timers reread the row when they fire, so nothing is rearmed.
        store.update(
            task_id, agent_id=thread.agent_id, session_id=thread_id, host_id=thread.host_id
        )
    if existing.session_id != thread_id:
        conversations.set_labels(thread_id, {CHECK_IN_LABEL_KEY: task_id})
    return None


def arm(app_state: Any, task: ScheduledTask) -> None:
    """Start a new check-in's timer; call it on the event loop.

    Persistent dispatch reads the row, so only the legacy in-process timers need it.
    """
    if getattr(app_state, "scheduled_task_dispatch_enabled", False):
        return
    scheduler = getattr(app_state, "scheduled_task_scheduler", None)
    if scheduler is not None and task.state == "active":
        scheduler.add(task)


def _in_sandbox(app_state: Any, thread: Any) -> bool:
    if thread.host_id is None:
        return False
    hosts = getattr(app_state, "host_store", None)
    host = hosts.get_host(thread.host_id) if hosts is not None else None
    return host is not None and host.sandbox_provider is not None
