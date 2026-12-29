"""What became of a hand-off's request in the receiving thread, said on the task.

A request can sit in a thread's queue without failing, and nothing on the task said so.
Each delivery attempt notes where the request is, so the task's activity shows why a
hand-off hasn't started without anyone reading the server's logs.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from omnigent.omni_agents.hand_offs import hand_off_echo, hand_off_item_id
from omnigent.stores.conversation_store import PENDING_INPUT_RESPONSE_ID, runner_seen_is_fresh

if TYPE_CHECKING:
    from omnigent.entities import Project
    from omnigent.factory.runtime import FactoryRuntime
    from omnigent.stores.conversation_store import ConversationStore

#: Marks a delivery note among a task's activity.
DELIVERY_NOTE_KIND = "hand_off_delivery"


def delivery_state(store: ConversationStore, ticket_id: str, thread_id: str) -> str:
    """Where a hand-off's request is in *thread_id*, in plain words."""
    item_id = hand_off_item_id(ticket_id, thread_id)
    item = store.get_item(thread_id, item_id)
    if item is None:
        if hand_off_echo(store, ticket_id, thread_id) is not None:
            return "its thread took the request"
        if store.factory_delivery_saved(thread_id, item_id):
            return "the request was saved, but it's no longer queued in its thread"
        return "the request isn't in its thread"
    if item.response_id != PENDING_INPUT_RESPONSE_ID:
        return "its thread took the request"
    liveness = store.get_runner_liveness(thread_id)
    online = liveness is not None and liveness[0] is not None and runner_seen_is_fresh(liveness[1])
    if item.status == "failed":
        return "its thread couldn't take the request"
    if item.status == "incomplete":
        # Sent to the runner, whose agent hasn't shown it in the transcript yet.
        return "the request went to its runner, which hasn't confirmed it"
    return "the request is queued; its runner is " + ("online" if online else "offline")


def note_delivery(
    factory: FactoryRuntime,
    project: Project,
    ticket_id: str,
    text: str,
    *,
    actor_name: str,
    marker_key: str,
    agent_id: str,
) -> bool:
    """Add *text* to the task's activity once; a later attempt in the same state adds nothing.

    It's an activity line, not a comment, so it wakes no one.

    :returns: Whether a note was written.
    """
    from omnigent.planes.project_records import EventActor

    event = factory.tickets.append_event(
        project.id,
        ticket_id,
        kind="execution",
        payload={
            "text": text,
            "system_actor": actor_name,
            marker_key: {"kind": DELIVERY_NOTE_KIND},
        },
        actor=EventActor(user_id=project.user_id, agent_id=agent_id),
        event_id=uuid.uuid5(
            uuid.NAMESPACE_URL, f"omnigent:{DELIVERY_NOTE_KIND}:{ticket_id}:{text}"
        ).hex,
    )
    if event is None:
        return False
    factory.ticket_activity_hinted(project.id, (ticket_id,))
    return True
