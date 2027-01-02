"""Continue a turn once after its host restarted and lost the runner running it."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING
from uuid import uuid4

from omnigent.debug_logging import debug_event
from omnigent.entities import MessageData
from omnigent.server.runner_session_init import SESSION_HANDSHAKE_DEADLINE_S
from omnigent.session_recovery import RECOVERY_PROMPT

if TYPE_CHECKING:
    from omnigent.entities import Conversation, ConversationItem
    from omnigent.runner.routing import RunnerRouter
    from omnigent.runner.transports.ws_tunnel.registry import TunnelRegistry
    from omnigent.server.runner_session_init import RunnerSessionInitializer
    from omnigent.stores.conversation_store import ConversationStore

_logger = logging.getLogger(__name__)

# The user input a host-restart continuation already resumed, and that
# continuation's own prompt id. Together they allow one continuation per input.
CONTINUED_INPUT_LABEL = "omnigent.host_restart_continued_input"
CONTINUATION_ID_LABEL = "omnigent.host_restart_continuation_id"
# How many recent messages to search for the interrupted input.
_INPUT_SCAN_LIMIT = 50


def _interrupted_input(
    items: list[ConversationItem], continuation_id: str | None
) -> ConversationItem | None:
    """The latest user-authored input, skipping meta context and the continuation prompt."""
    for item in items:
        data = item.data
        if (
            item.type == "message"
            and isinstance(data, MessageData)
            and data.role == "user"
            and not data.is_meta
            and item.id != continuation_id
        ):
            return item
    return None


def claim_continuation(store: ConversationStore, session_id: str) -> str | None:
    """
    Reserve the single automatic continuation of *session_id*'s interrupted input.

    The claim is a compare-and-set on the session's labels, so concurrent
    replicas and a second restart during the continuation itself cannot
    continue the same input again.

    :returns: The continuation id to dispatch, or ``None`` when the input was
        already continued, no input exists, or another caller won the claim.
    """
    labels = store.get_labels(session_id, (CONTINUED_INPUT_LABEL, CONTINUATION_ID_LABEL))
    items = store.list_items(session_id, limit=_INPUT_SCAN_LIMIT, order="desc", type="message")
    interrupted = _interrupted_input(items.data, labels.get(CONTINUATION_ID_LABEL))
    if interrupted is None or labels.get(CONTINUED_INPUT_LABEL) == interrupted.id:
        return None
    continuation_id = uuid4().hex
    claimed = store.set_labels_if_match(
        session_id,
        {
            CONTINUED_INPUT_LABEL: labels.get(CONTINUED_INPUT_LABEL),
            CONTINUATION_ID_LABEL: labels.get(CONTINUATION_ID_LABEL),
        },
        {CONTINUED_INPUT_LABEL: interrupted.id, CONTINUATION_ID_LABEL: continuation_id},
    )
    return continuation_id if claimed else None


async def continue_after_host_restart(
    session_id: str,
    runner_id: str,
    *,
    store: ConversationStore,
    tunnel_registry: TunnelRegistry,
    runner_router: RunnerRouter,
    initializer: RunnerSessionInitializer,
) -> bool:
    """
    Resume *session_id*'s interrupted turn on *runner_id*, the runner relaunched for it.

    Runs only while the session still shows the restart's interruption on the
    relaunched runner: a Stop, new input, or another binding supersedes it.
    The runner starts the continuation only when no other turn is active.

    :returns: Whether the runner was asked to continue the turn.
    """
    from omnigent.server.routes._sessions.common import _session_status_cache
    from omnigent.server.routes._sessions.helpers import _last_task_error_from_labels

    if (
        await tunnel_registry.wait_for_runner(runner_id, timeout_s=SESSION_HANDSHAKE_DEADLINE_S)
        is None
    ):
        return False
    routed = await asyncio.to_thread(runner_router.client_for_existing_conversation, session_id)
    conv: Conversation | None = await asyncio.to_thread(store.get_conversation, session_id)
    if routed is None or conv is None or routed.runner_id != runner_id:
        return False
    last_error = _last_task_error_from_labels(conv.labels)
    if (
        conv.runner_id != runner_id
        or conv.pending_elicitation_count
        or _session_status_cache.get(session_id, conv.live_status) != "failed"
        or last_error is None
        or last_error["code"] != "runner_interrupted"
    ):
        return False
    continuation_id = await asyncio.to_thread(claim_continuation, store, session_id)
    if continuation_id is None:
        return False
    _logger.info(
        "Continuing session=%s after its host restarted",
        session_id,
        extra=debug_event(
            "host_restart_continuation",
            session_id=session_id,
            runner_id=runner_id,
            recovery_id=continuation_id,
        ),
    )
    response = await initializer.initialize(
        conv,
        routed.client,
        timeout=SESSION_HANDSHAKE_DEADLINE_S,
        resume_interrupted_turn=True,
        recovery_id=continuation_id,
        recovery_prompt=RECOVERY_PROMPT,
        trigger="host_restart_continuation",
    )
    response.raise_for_status()
    return True
