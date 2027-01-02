"""Live server adapters for Omni Agents plain-task execution.

Three small factories connect the orchestration core to the running server: one
starts an ephemeral worker session, one posts progress cards into the requester's
session, and one delivers a Needs-you answer to the prompt that is waiting on it.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from omnigent.db.db_models import current_workspace_id, workspace_scope
from omnigent.entities.conversation import Conversation, MessageData, NewConversationItem
from omnigent.omni_agents.models import ProgressCardPayload, TaskLifecycle
from omnigent.omni_agents.plain_execution import (
    ProgressCardSink,
    WorkerLauncher,
    WorkerLaunchResult,
)
from omnigent.omni_agents.routes import PromptAnswerSink
from omnigent.planes.api import TurnDeliveryRequest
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
    from fastapi import FastAPI

    from omnigent.omni_agents.agent_threads import OmniAgentThreads
    from omnigent.stores.conversation_store import ConversationStore
    from omnigent.stores.permission_store import PermissionStore
    from omnigent.stores.project_store import ProjectStore

WorkerTurnDeliverer = Callable[[TaskLifecycle, str, str], bool | None]

__all__ = [
    "WorkerTurnDeliverer",
    "build_app_turn_deliverer",
    "build_ephemeral_worker_launcher",
    "build_progress_card_sink",
    "build_prompt_answer_sink",
    "format_progress_card",
]

_logger = logging.getLogger(__name__)

_TITLE_MAX_CHARS = 120
_CARD_AGENT_NAME = "omni-agents"
_CARD_NAMESPACE = uuid.UUID("5d0c2d4e-8a3f-4c57-9d62-3b1f0a7e6c11")
_TURN_DELIVERY_TIMEOUT_SECONDS = 30.0


def _worker_title(task: TaskLifecycle) -> str:
    """A title unique among the requester's sub-agents, so a relaunch never collides."""
    suffix = f" ({uuid.uuid4().hex[:8]})"
    return f"Task: {task.title}"[: _TITLE_MAX_CHARS - len(suffix)] + suffix


def _worker_prompt(task: TaskLifecycle, *, agent_name: str | None = None) -> str:
    """Build the initial prompt delivered to a plain-task worker session."""
    lines = ["Complete the following task directly and return your concise final answer."]
    if agent_name:
        lines.append(f"Assigned agent: {agent_name} ({task.agent_id})")
    else:
        lines.append(f"Assigned agent ID: {task.agent_id}")
    lines.append(f"Task ID: {task.id}")
    lines.append(f"Title: {task.title}")
    description = (task.description or "").strip()
    if description:
        lines.append(f"Description / What done looks like:\n{description}")
    elif task.change_summary:
        lines.append(f"Context: {task.change_summary}")
    lines.append(
        "Report findings, deliverables, and any verification limits in plain user-facing "
        "first-person terms without mentioning internal helpers, sub-agents, or scratch cleanup."
    )
    return "\n\n".join(lines)


def _resolve_agent_name(
    project_store: ProjectStore | None, agent_id: str, owner_user_id: str | None
) -> str | None:
    if project_store is None:
        return None
    try:
        project = project_store.get(agent_id, user_id=owner_user_id or None)
    except Exception:  # noqa: BLE001 - best-effort label lookup must never block dispatch
        return None
    if project is None:
        return None
    name = getattr(project, "name", None)
    return name.strip() if isinstance(name, str) and name.strip() else None


def _resolve_source_conversation(
    task: TaskLifecycle,
    conversation_store: ConversationStore,
    threads: OmniAgentThreads | None,
) -> Conversation | None:
    """Find the best existing conversation to inherit host/workspace/harness settings from."""
    candidate_ids: list[str] = []
    if task.requester_session_id:
        candidate_ids.append(task.requester_session_id)
    owner_id = task.owner_user_id or None
    if threads is not None:
        task_chat_id = threads.get_task_chat(task.project_id, task.id, owner_id)
        if task_chat_id and task_chat_id not in candidate_ids:
            candidate_ids.append(task_chat_id)
        thread_id = threads.get_thread(task.project_id, owner_id, peek=True)
        if thread_id and thread_id not in candidate_ids:
            candidate_ids.append(thread_id)

    fallback: Conversation | None = None
    for cid in candidate_ids:
        conv = conversation_store.get_conversation(cid)
        if conv is None or conv.archived:
            continue
        if conv.host_id:
            return conv
        if fallback is None:
            fallback = conv
    return fallback


def build_app_turn_deliverer(
    app: FastAPI,
    conversation_store: ConversationStore,
) -> WorkerTurnDeliverer:
    """Bridge synchronous worker dispatch to ``app.state.turn_delivery.deliver``."""

    def deliver(task: TaskLifecycle, worker_session_id: str, prompt: str) -> bool | None:
        turn_delivery = getattr(app.state, "turn_delivery", None)
        if turn_delivery is None:
            return False
        conv = conversation_store.get_conversation(worker_session_id)
        if conv is None or not conv.host_id or not conv.agent_id or not conv.project_id:
            return False

        loop: asyncio.AbstractEventLoop | None = getattr(app.state, "omni_agents_loop", None)
        if loop is None or loop.is_closed():
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                return False

        ws_id = current_workspace_id()
        stable_id = uuid.uuid5(
            _CARD_NAMESPACE, f"omni-task-dispatch:{task.id}:{worker_session_id}"
        ).hex
        req = TurnDeliveryRequest(
            workspace_id=ws_id,
            project_id=conv.project_id,
            stable_id=stable_id,
            text=prompt,
            user_id=task.owner_user_id or None,
            automatic="task_dispatch",
        )

        async def _send() -> bool | None:
            with workspace_scope(ws_id):
                return await turn_delivery.deliver(worker_session_id, req)

        future = asyncio.run_coroutine_threadsafe(_send(), loop)
        return future.result(timeout=_TURN_DELIVERY_TIMEOUT_SECONDS)

    return deliver


def build_ephemeral_worker_launcher(
    conversation_store: ConversationStore,
    permission_store: PermissionStore | None,
    *,
    launch_defaults: LaunchDefaults | None = None,
    turn_deliverer: WorkerTurnDeliverer | None = None,
    threads: OmniAgentThreads | None = None,
    project_store: ProjectStore | None = None,
) -> WorkerLauncher:
    """Build a launcher that starts each task on its own ephemeral sub-agent session.

    The worker is a real conversation under the requester's session, in the task's
    project and agent, so it shows up and runs like any other session. When
    *turn_deliverer* is provided, the launcher inherits host/workspace/harness
    settings from the requester session, task chat, or agent main thread and returns
    a ``start_turn`` callback so the dispatcher delivers the task prompt after
    persisting ``worker_session_id``.
    """
    defaults = resolve_launch_defaults(launch_defaults)

    def launch(task: TaskLifecycle) -> WorkerLaunchResult:
        if permission_store is not None:
            permission_store.ensure_user(task.owner_user_id)
        source = _resolve_source_conversation(task, conversation_store, threads)
        host_id = (source.host_id if source is not None and source.host_id else None) or (
            defaults.host_id
        )
        workspace = (source.workspace if source is not None and source.workspace else None) or (
            defaults.workspace
        )
        git_branch = (source.git_branch if source is not None and source.git_branch else None) or (
            defaults.base_branch
        )
        harness_override = (
            source.harness_override if source is not None and source.harness_override else None
        ) or defaults.harness
        model_override = (
            source.model_override if source is not None and source.model_override else None
        ) or defaults.model
        reasoning_effort = (
            source.reasoning_effort if source is not None and source.reasoning_effort else None
        ) or defaults.reasoning_effort
        worker_agent_id = (
            source.agent_id if source is not None and source.agent_id else task.agent_id
        )
        conversation = conversation_store.create_conversation(
            kind="sub_agent",
            title=_worker_title(task),
            parent_conversation_id=task.requester_session_id
            or (source.id if source is not None else None),
            agent_id=worker_agent_id,
            project_id=task.project_id,
            host_id=host_id,
            workspace=workspace,
            git_branch=git_branch,
            harness_override=harness_override,
            model_override=model_override,
            reasoning_effort=reasoning_effort,
        )
        # Mark orchestrated task workers so the runner suppresses the generic
        # sys_read_inbox parent wake; results are delivered directly via progress cards.
        if hasattr(conversation_store, "set_labels"):
            conversation_store.set_labels(conversation.id, {"omnigent.wrapper": "task-worker"})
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

        requester_session_id = task.requester_session_id or (
            source.id if source is not None else None
        )
        if turn_deliverer is None:
            return WorkerLaunchResult(
                worker_session_id=conversation.id,
                host_id=conversation.host_id,
                requester_session_id=requester_session_id,
            )

        if not conversation.host_id:
            return WorkerLaunchResult(
                worker_session_id=conversation.id,
                host_id=None,
                requester_session_id=requester_session_id,
                turn_delivered=False,
            )

        agent_name = _resolve_agent_name(project_store, task.agent_id, task.owner_user_id)
        prompt = _worker_prompt(task, agent_name=agent_name)
        return WorkerLaunchResult(
            worker_session_id=conversation.id,
            host_id=conversation.host_id,
            requester_session_id=requester_session_id,
            turn_delivered=True,
            start_turn=lambda: turn_deliverer(task, conversation.id, prompt),
        )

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
