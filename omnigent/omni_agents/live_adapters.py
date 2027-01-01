"""Live server adapters for Omni Agents plain-task execution.

Three small factories connect the orchestration core to the running server: one
starts an ephemeral worker session, one posts progress cards into the requester's
session, and one delivers a Needs-you answer to the prompt that is waiting on it.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from typing import TYPE_CHECKING, Any

from omnigent.entities.conversation import MessageData, NewConversationItem
from omnigent.omni_agents.models import ProgressCardPayload, TaskLifecycle
from omnigent.omni_agents.plain_execution import (
    ProgressCardSink,
    WorkerLauncher,
    WorkerLaunchResult,
)
from omnigent.omni_agents.routes import PromptAnswerSink
from omnigent.runtime import pending_elicitations
from omnigent.runtime.launch_defaults import LaunchDefaults, resolve_launch_defaults
from omnigent.server._elicitation_registry import (
    _harness_elicitation_owners,
    _harness_elicitation_registry,
)
from omnigent.server.auth import LEVEL_OWNER
from omnigent.server.schemas import ElicitationResult
from omnigent.stores.conversation_store import ConversationNotFoundError

if TYPE_CHECKING:
    from omnigent.stores.conversation_store import ConversationStore
    from omnigent.stores.permission_store import PermissionStore

__all__ = [
    "build_ephemeral_worker_launcher",
    "build_progress_card_sink",
    "build_prompt_answer_sink",
    "format_progress_card",
]

_logger = logging.getLogger(__name__)

_TITLE_MAX_CHARS = 120
_CARD_AGENT_NAME = "omni-agents"
_CARD_NAMESPACE = uuid.UUID("5d0c2d4e-8a3f-4c57-9d62-3b1f0a7e6c11")


def _worker_title(task: TaskLifecycle) -> str:
    """A title unique among the requester's sub-agents, so a relaunch never collides."""
    suffix = f" ({uuid.uuid4().hex[:8]})"
    return f"Task: {task.title}"[: _TITLE_MAX_CHARS - len(suffix)] + suffix


def build_ephemeral_worker_launcher(
    conversation_store: ConversationStore,
    permission_store: PermissionStore | None,
    *,
    launch_defaults: LaunchDefaults | None = None,
) -> WorkerLauncher:
    """Build a launcher that starts each task on its own ephemeral sub-agent session.

    The worker is a real conversation under the requester's session, in the task's
    project and agent, so it shows up and runs like any other session. The task's
    owner owns it.
    """
    defaults = resolve_launch_defaults(launch_defaults)

    def launch(task: TaskLifecycle) -> WorkerLaunchResult:
        if permission_store is not None:
            permission_store.ensure_user(task.owner_user_id)
        conversation = conversation_store.create_conversation(
            kind="sub_agent",
            title=_worker_title(task),
            parent_conversation_id=task.requester_session_id,
            agent_id=task.agent_id,
            project_id=task.project_id,
            host_id=defaults.host_id,
            workspace=defaults.workspace,
            git_branch=defaults.base_branch,
            harness_override=defaults.harness,
            model_override=defaults.model,
            reasoning_effort=defaults.reasoning_effort,
        )
        if permission_store is not None:
            try:
                permission_store.grant(task.owner_user_id, conversation.id, LEVEL_OWNER)
            except Exception:
                try:
                    asyncio.run(conversation_store.delete_conversation(conversation.id))
                except Exception:
                    _logger.exception(
                        "Could not clean up unowned worker conversation %s", conversation.id
                    )
                raise
        return WorkerLaunchResult(worker_session_id=conversation.id, host_id=conversation.host_id)

    return launch


def format_progress_card(task: TaskLifecycle, card: ProgressCardPayload) -> str:
    """Render *card* as the text the requester reads: state and title, then the changes."""
    lines = [f"[{card.state.value}] {task.title}", card.change_summary]
    if card.result_summary:
        lines.append(card.result_summary)
    return "\n".join(line for line in lines if line)


def build_progress_card_sink(conversation_store: ConversationStore) -> ProgressCardSink:
    """Build a sink that appends each card to the task's requester session.

    A card is keyed by its hash, so a repeated card adds no second item. A requester
    session that no longer exists is logged and skipped; a sink never raises.
    """

    def post(task: TaskLifecycle, card: ProgressCardPayload) -> None:
        session_id = card.requester_session_id or task.requester_session_id
        if session_id is None:
            return
        item = NewConversationItem(
            type="message",
            response_id=task.id,
            data=MessageData(
                role="assistant",
                agent=_CARD_AGENT_NAME,
                content=[{"type": "output_text", "text": format_progress_card(task, card)}],
            ),
            stable_id=uuid.uuid5(_CARD_NAMESPACE, f"{session_id}:{card.card_hash}").hex,
        )
        try:
            conversation_store.append(session_id, [item])
        except ConversationNotFoundError:
            _logger.info("Requester session %s is gone; dropped card for %s", session_id, task.id)
        except Exception:
            _logger.exception("Could not post a progress card for task %s", task.id)

    return post


def _to_elicitation_result(answer: dict[str, Any]) -> ElicitationResult:
    """Map a Needs-you answer payload to an MCP :class:`ElicitationResult`."""
    raw_action = answer.get("action")
    action = raw_action if raw_action in ("accept", "decline", "cancel") else "accept"
    raw_content = answer.get("content")
    if isinstance(raw_content, dict):
        content: dict[str, Any] | None = raw_content
    else:
        extras = {k: v for k, v in answer.items() if k != "action"}
        content = extras or None
    return ElicitationResult(action=action, content=content)


def _deliver_verdict(session_id: str, elicitation_id: str, result: ElicitationResult) -> None:
    """Resolve the awaiting in-process Future (if any) and close the pending index entry."""
    owner_session = _harness_elicitation_owners.get(elicitation_id)
    if owner_session is not None and owner_session != session_id:
        return
    future = _harness_elicitation_registry.get(elicitation_id)
    if future is not None and not future.done():

        def _set_if_pending() -> None:
            if not future.done():
                future.set_result(result)

        try:
            future.get_loop().call_soon_threadsafe(_set_if_pending)
        except RuntimeError:
            _logger.info("Event loop closed before verdict reached elicitation %s", elicitation_id)
    pending_elicitations.resolve(session_id, elicitation_id)


def build_prompt_answer_sink() -> PromptAnswerSink:
    """Build a sink that delivers a Needs-you verdict to the waiting elicitation.

    With a *prompt_ref* it resolves that prompt; without one it resolves only when the
    session has a single unambiguous open prompt.
    """

    def deliver(session_id: str, prompt_ref: str | None, answer: dict[str, Any]) -> None:
        result = _to_elicitation_result(answer)
        if prompt_ref is not None:
            _deliver_verdict(session_id, prompt_ref, result)
            return
        open_ids = [
            eid
            for event in pending_elicitations.snapshot_for(session_id)
            if isinstance((eid := event.get("elicitation_id")), str) and eid
        ]
        if len(open_ids) == 1:
            _deliver_verdict(session_id, open_ids[0], result)

    return deliver
