"""Keeps task lifecycles in step with Factory session signals.

Factory tells this extension when a worker's turn ends, its runner goes away, its
host comes back, or a permission prompt opens or closes. Each signal is typed (a
session id, a status value, a failure code, a prompt id), so the reconciler maps it
straight onto a lifecycle transition without reading any message text. A turn that
fails or stops short never leaves its task silently stuck: the task is held behind
a grouped notice and "Needs you" item. ``reconcile_once`` is the backstop for
signals that never arrive: a task that stops making progress is restarted once (the
count is stored on the task, so it survives server restarts), then marked stuck.

The dependency is one-way: this module imports Factory's extension base class, and
Factory never imports ``omnigent.omni_agents``.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from omnigent.db.omni_agents_models import OMNI_GROUP_KEY_MAX_CHARS
from omnigent.factory.extensions import FactoryExtension

if TYPE_CHECKING:
    from omnigent.stores.conversation_store import ConversationStore
from omnigent.omni_agents.lifecycle_graph import (
    BLOCKED_TASK_STATES,
    InvalidTransitionError,
    is_valid_task_transition,
)
from omnigent.omni_agents.models import (
    TERMINAL_TASK_STATES,
    NeedsYouItem,
    NeedsYouItemKind,
    NeedsYouStatus,
    NoticeActionKind,
    ProgressCardPayload,
    SystemNoticeKind,
    TaskLifecycle,
    TaskLifecycleState,
)
from omnigent.omni_agents.plain_execution import PlainTaskDispatcher, ProgressCardSink
from omnigent.omni_agents.records import CapacityExceededError
from omnigent.omni_agents.state_machine import TaskStateMachine
from omnigent.omni_agents.store import SqlAlchemyOmniOrchestrationStore
from omnigent.util.uuid import nonsecret_uuid4_hex

__all__ = ["OmniOrchestrationReconciler", "ReconcileReport", "TurnFailureCode"]

_logger = logging.getLogger(__name__)
_State = TaskLifecycleState


class TurnFailureCode(StrEnum):
    """Typed failure codes reported on ``SessionTurnEnd.failure_code``."""

    BUDGET_EXHAUSTED = "budget_exhausted"
    AUTH_EXPIRED = "auth_expired"
    RATE_LIMITED = "rate_limited"
    HOST_OFFLINE = "host_offline"


# ``SessionTurnEnd.status`` values, as Factory reports them.
TURN_COMPLETED = "completed"
TURN_FAILED = "failed"
TURN_CANCELLED = "cancelled"
TURN_INCOMPLETE = "incomplete"
# The typed ``failure_code`` of a failed turn that pauses its task for budget.
BUDGET_FAILURE_CODE = TurnFailureCode.BUDGET_EXHAUSTED
# Notice kinds for other typed failure codes; any other failure is grouped as the harness's.
FAILURE_NOTICE_KINDS: dict[str, SystemNoticeKind] = {
    TurnFailureCode.AUTH_EXPIRED: SystemNoticeKind.AUTH_EXPIRED,
    TurnFailureCode.RATE_LIMITED: SystemNoticeKind.RATE_LIMITED,
    TurnFailureCode.HOST_OFFLINE: SystemNoticeKind.HOST_OFFLINE,
}

# A task whose host went offline waits on the host when the lifecycle graph lets a
# systemic blocker hold tasks there, and is held as stuck otherwise.
HOST_OFFLINE_HOLD_STATE = (
    _State.WAITING_ON_DEPENDENCY
    if _State.WAITING_ON_DEPENDENCY in BLOCKED_TASK_STATES
    else _State.STUCK
)
# The notice kind stalled tasks are grouped under.
STALLED_NOTICE_KIND = SystemNoticeKind.HARNESS_UNAVAILABLE
# Automatic restarts a stalled task gets before it is marked stuck.
MAX_STALL_RESTARTS = 1
# Tolerated failures while one backstop pass walks its tasks.
_RECONCILE_ERRORS = (InvalidTransitionError, KeyError, CapacityExceededError)
# Cap extracted worker answers so they stay comfortably within the enveloped result column.
_MAX_RESULT_SUMMARY_CHARS = 2_000
# Tool items at the conversation tail mean any earlier assistant message is pre-tool narration.
_TOOL_ITEM_TYPES = frozenset({"function_call", "function_call_output"})
# Bounded daemon recheck delays when TURN_COMPLETED fires slightly before final message commit.
_COMPLETION_RECHECK_DELAYS_SECONDS: tuple[float, ...] = (1.5, 3.0, 5.0)


def _extract_message_text(data: Any) -> str:
    content = getattr(data, "content", None)
    if content is None and isinstance(data, Mapping):
        content = data.get("content")
    if isinstance(content, str):
        return content.strip()
    if not isinstance(content, list):
        return ""
    parts: list[str] = []
    for block in content:
        if isinstance(block, str):
            text = block.strip()
        elif isinstance(block, Mapping):
            block_type = block.get("type")
            if block_type in (None, "output_text", "text"):
                raw = block.get("text")
                text = raw.strip() if isinstance(raw, str) else ""
            else:
                text = ""
        else:
            raw = getattr(block, "text", None)
            text = raw.strip() if isinstance(raw, str) else ""
        if text:
            parts.append(text)
    return "\n\n".join(parts).strip()


@dataclass(frozen=True)
class ReconcileReport:
    """What one backstop pass did."""

    scanned: int = 0
    restarted_task_ids: list[str] = field(default_factory=list)
    stuck_task_ids: list[str] = field(default_factory=list)


def _group_key(prefix: str, value: str) -> str:
    return f"{prefix}:{value}"[:OMNI_GROUP_KEY_MAX_CHARS]


def _host_group(host_id: str | None) -> str:
    return _group_key("host_offline", host_id or "unknown")


class OmniOrchestrationReconciler(FactoryExtension):
    """Maps Factory session signals onto task lifecycle transitions."""

    def __init__(
        self,
        store: SqlAlchemyOmniOrchestrationStore,
        state_machine: TaskStateMachine,
        *,
        dispatcher: PlainTaskDispatcher | None = None,
        card_sink: ProgressCardSink | None = None,
        conversation_store: ConversationStore | None = None,
        stall_timeout_seconds: int = 300,
        clock: Callable[[], int] | None = None,
        completion_recheck_delays: tuple[float, ...] = _COMPLETION_RECHECK_DELAYS_SECONDS,
    ) -> None:
        self._store = store
        self._state_machine = state_machine
        # A dispatcher posts the cards of its own transitions; this sink posts the rest.
        self._dispatcher = dispatcher or PlainTaskDispatcher(
            state_machine, store=store, card_sink=card_sink
        )
        self._card_sink = card_sink
        self._conversation_store = conversation_store
        self._stall_timeout_seconds = stall_timeout_seconds
        self._clock = clock or store.now
        self._completion_recheck_delays = completion_recheck_delays
        self._pending_completions: set[str] = set()
        self._pending_lock = threading.Lock()

    def _extract_worker_result_summary(self, session_id: str) -> str | None:
        """Read the worker session's final post-tool assistant message text as a result summary.

        Walks the newest items without filtering out tool calls: if a ``function_call`` or
        ``function_call_output`` sits at the tail after an earlier assistant message, that
        earlier message is intermediate pre-tool narration rather than the final answer.
        """
        if self._conversation_store is None:
            return None
        try:
            page = self._conversation_store.list_items(session_id, limit=25, order="desc")
        except Exception:
            _logger.warning(
                "Could not read worker session %s items for task result summary",
                session_id,
                exc_info=True,
            )
            return None
        for item in page.data:
            item_type = getattr(item, "type", None)
            if item_type in _TOOL_ITEM_TYPES:
                return None
            if item_type is not None and item_type != "message":
                continue
            data = getattr(item, "data", None)
            role = getattr(data, "role", None)
            if role is None and isinstance(data, Mapping):
                role = data.get("role")
            if role == "user":
                return None
            if role != "assistant":
                continue
            text = _extract_message_text(data)
            if not text:
                continue
            if len(text) > _MAX_RESULT_SUMMARY_CHARS:
                return f"{text[: _MAX_RESULT_SUMMARY_CHARS - 1].rstrip()}…"
            return text
        return None

    def _complete_pending_worker(self, session_id: str) -> bool:
        """Complete a deferred worker once its final post-tool assistant answer is persisted."""
        task = self._live_task(session_id)
        if task is None:
            with self._pending_lock:
                self._pending_completions.discard(session_id)
            return True
        result_summary = self._extract_worker_result_summary(session_id)
        if result_summary is None:
            return False
        with self._pending_lock:
            self._pending_completions.discard(session_id)
        self._dispatcher.complete_worker(
            session_id,
            result_summary=result_summary,
            succeeded=True,
        )
        return True

    def _schedule_completion_recheck(self, session_id: str, attempt: int = 0) -> None:
        if attempt >= len(self._completion_recheck_delays):
            return
        delay = self._completion_recheck_delays[attempt]

        def _tick() -> None:
            with self._pending_lock:
                if session_id not in self._pending_completions:
                    return
            try:
                if self._complete_pending_worker(session_id):
                    return
            except Exception:
                _logger.warning(
                    "Recheck for deferred worker completion %s failed",
                    session_id,
                    exc_info=True,
                )
            self._schedule_completion_recheck(session_id, attempt + 1)

        timer = threading.Timer(delay, _tick)
        timer.daemon = True
        timer.start()

    # ── Factory hooks ──────────────────────────────────

    def on_turn_ended(self, event: Any) -> None:
        conversation = getattr(event, "conversation", None)
        session_id = conversation.id if conversation is not None else None
        session_id = session_id or getattr(event, "session_id", None)
        status = getattr(event, "status", None)
        if not session_id or not isinstance(status, str):
            return
        task = self._live_task(session_id)
        if task is None:
            return
        failure_code = getattr(event, "failure_code", None)
        if status == TURN_COMPLETED:
            raw_summary = getattr(event, "result_summary", None)
            explicit_summary = (
                raw_summary.strip()
                if isinstance(raw_summary, str) and raw_summary.strip()
                else None
            )
            if explicit_summary is not None:
                result_summary: str | None = explicit_summary
            elif self._conversation_store is not None:
                result_summary = self._extract_worker_result_summary(session_id)
                if result_summary is None:
                    _logger.info(
                        "Deferring completed turn for worker %s (task %s): "
                        "no post-tool assistant message persisted yet",
                        session_id,
                        task.id,
                    )
                    with self._pending_lock:
                        first_defer = session_id not in self._pending_completions
                        self._pending_completions.add(session_id)
                    if first_defer:
                        self._schedule_completion_recheck(session_id, 0)
                    return
            else:
                result_summary = None
            with self._pending_lock:
                self._pending_completions.discard(session_id)
            self._dispatcher.complete_worker(
                session_id,
                result_summary=result_summary,
                succeeded=True,
            )
        elif status == TURN_CANCELLED:
            self._transition(task, _State.CANCELED, "The worker's turn was canceled")
        elif status == TURN_FAILED and failure_code == BUDGET_FAILURE_CODE:
            model_key = getattr(conversation, "model_override", None) or "default"
            self._hold(
                task,
                SystemNoticeKind.BUDGET_EXHAUSTED,
                _group_key("budget", model_key),
                _State.PAUSED_BUDGET,
                title="Model budget used up",
                message=f"Tasks using {model_key} are paused until more budget is available.",
            )
        elif status in (TURN_FAILED, TURN_INCOMPLETE):
            kind = FAILURE_NOTICE_KINDS.get(
                failure_code or "", SystemNoticeKind.HARNESS_UNAVAILABLE
            )
            if kind is SystemNoticeKind.AUTH_EXPIRED:
                self._hold(
                    task,
                    kind,
                    _group_key("auth_expired", task.agent_id),
                    _State.STUCK,
                    action_kind=NoticeActionKind.REAUTHENTICATE,
                    title="Sign-in required to continue",
                    message=(
                        "Sign-in or service access expired. Sign in through Settings "
                        "(/settings/integrations or /settings/mcp), then retry these tasks."
                    ),
                )
                return
            if self._dispatcher.can_launch and task.stall_restart_count < MAX_STALL_RESTARTS:
                try:
                    self._dispatcher.dispatch(
                        task.id, allow_restart=True, count_stall_restart=True
                    )
                except (RuntimeError, ValueError):
                    _logger.warning(
                        "Could not auto-retry task %s after %s turn (%s); marking stuck",
                        task.id,
                        status,
                        failure_code or kind,
                        exc_info=True,
                    )
                else:
                    _logger.info(
                        "Auto-retrying task %s after %s turn (%s; attempt %d/%d)",
                        task.id,
                        status,
                        failure_code or kind,
                        task.stall_restart_count + 1,
                        MAX_STALL_RESTARTS,
                    )
                    return
            ended = "failed" if status == TURN_FAILED else "stopped before finishing"
            self._hold(
                task,
                kind,
                _group_key(f"turn_{status}:{kind}", task.agent_id),
                _State.STUCK,
                title=f"A worker's turn {ended}",
                message="These tasks stopped without a result. Retry them when ready.",
            )

    def on_runner_disconnected(self, session_id: str, host_id: str | None = None) -> None:
        task = self._live_task(session_id)
        if task is None or task.state in BLOCKED_TASK_STATES:
            return
        self._hold(
            task,
            SystemNoticeKind.HOST_OFFLINE,
            _host_group(host_id or task.host_id),
            HOST_OFFLINE_HOLD_STATE,
            title="A host went offline",
            message="Tasks on this host wait until it reconnects.",
        )

    def on_host_reconnected(self, host_id: str) -> None:
        group_key = _host_group(host_id)
        held = self._store.list_tasks_by_blocker_group(group_key)
        for owner_user_id in sorted({task.owner_user_id for task in held}):
            result = self._state_machine.bulk_unblock(owner_user_id, group_key)
            if not self._dispatcher.can_launch:
                continue
            for task_id in result.resumed_task_ids:
                try:
                    self._dispatcher.dispatch(task_id, owner_user_id=owner_user_id)
                except Exception:
                    _logger.exception("Could not resume task %s after its host returned", task_id)

    def on_permission_prompt_changed(
        self,
        session_id: str,
        prompt_id: str | None,
        pending: bool,
        payload: Mapping[str, Any] | None = None,
    ) -> None:
        task = self._live_task(session_id)
        if task is None:
            return
        matching = [
            item
            for item in self._store.list_open_needs_you_for_session(session_id)
            if item.task_id == task.id and (prompt_id is None or item.prompt_ref == prompt_id)
        ]
        if pending:
            self._open_prompt(task, session_id, prompt_id, payload or {}, matching)
            if task.state == _State.RUNNING:
                self._transition(task, _State.WAITING_ON_USER, "Waiting for your answer")
            return
        now = self._clock()
        for item in matching:
            cleared = replace(item, status=NeedsYouStatus.CLEARED, updated_at=now, resolved_at=now)
            self._store.create_or_update_needs_you_item(cleared)
        remaining = self._store.list_open_needs_you_for_task(task.id)
        if task.state == _State.WAITING_ON_USER and not remaining:
            self._transition(task, _State.RUNNING, "Resumed after your answer")

    def should_suppress_coordinator_wake(
        self, project_id: str, ticket_id: str, event_kind: str
    ) -> bool:
        # Typed notices live in the "Needs you" feed, never on boards, so no wake is noise.
        del project_id, ticket_id, event_kind
        return False

    # ── Backstop ───────────────────────────────────────

    def reconcile_once(self, now: int | None = None) -> ReconcileReport:
        """Restart each stalled running task once, then mark it stuck if it stalls again.

        The restart count lives on the task row, so a new reconciler (after a server
        restart) still marks a twice-stalled task stuck. Idempotent: a task that is no
        longer running and stale is left alone.
        """
        current = self._clock() if now is None else now
        with self._pending_lock:
            pending_sessions = list(self._pending_completions)
        for pending_sid in pending_sessions:
            try:
                self._complete_pending_worker(pending_sid)
            except _RECONCILE_ERRORS:
                _logger.warning(
                    "Skipped deferred completion for worker %s that changed meanwhile",
                    pending_sid,
                )
        # Only worker-backed tasks have a worker process that can stall or restart;
        # chat-tracked tasks (worker_session_id is None) are progressed directly in chat.
        stale = [
            task
            for task in self._store.list_stale_running_tasks(current - self._stall_timeout_seconds)
            if task.worker_session_id is not None
        ]
        restarted: list[str] = []
        stuck: list[str] = []
        for task in stale:
            retry = self._dispatcher.can_launch and task.stall_restart_count < MAX_STALL_RESTARTS
            try:
                if retry:
                    try:
                        self._dispatcher.dispatch(
                            task.id, allow_restart=True, count_stall_restart=True
                        )
                    except (RuntimeError, ValueError):
                        _logger.warning(
                            "Could not restart stalled task %s; marking stuck",
                            task.id,
                            exc_info=True,
                        )
                    else:
                        restarted.append(task.id)
                        continue
                held = self._hold(
                    task,
                    STALLED_NOTICE_KIND,
                    _group_key("stalled", task.agent_id),
                    _State.STUCK,
                    title="Tasks stopped making progress",
                    message="These tasks made no progress for a while. Retry them when ready.",
                )
            except _RECONCILE_ERRORS:
                _logger.warning("Skipped stalled task %s that changed meanwhile", task.id)
                continue
            if held:
                stuck.append(task.id)
        return ReconcileReport(
            scanned=len(stale), restarted_task_ids=restarted, stuck_task_ids=stuck
        )

    # ── Helpers ────────────────────────────────────────

    def _live_task(self, session_id: str) -> TaskLifecycle | None:
        task = self._store.get_task_by_worker_session(session_id)
        return None if task is None or task.state in TERMINAL_TASK_STATES else task

    def _transition(
        self, task: TaskLifecycle, new_state: TaskLifecycleState, summary: str
    ) -> None:
        if not is_valid_task_transition(task.state, new_state):
            return
        updated, card = self._state_machine.transition_task(
            task.id, new_state, change_summary=summary
        )
        self._emit(updated, card)

    def _hold(
        self,
        task: TaskLifecycle,
        notice_kind: SystemNoticeKind,
        group_key: str,
        target_state: TaskLifecycleState,
        *,
        title: str,
        message: str,
        action_kind: NoticeActionKind | None = NoticeActionKind.BULK_UNBLOCK,
    ) -> bool:
        if task.state != target_state and not is_valid_task_transition(task.state, target_state):
            return False
        self._state_machine.record_systemic_blocker(
            task.owner_user_id,
            notice_kind,
            group_key,
            title,
            message,
            [task.id],
            agent_id=task.agent_id,
            action_kind=action_kind,
            target_state=target_state,
        )
        return True

    def _open_prompt(
        self,
        task: TaskLifecycle,
        session_id: str,
        prompt_id: str | None,
        payload: Mapping[str, Any],
        existing: list[NeedsYouItem],
    ) -> None:
        is_question = payload.get("kind") == "question"
        kind = NeedsYouItemKind.QUESTION if is_question else NeedsYouItemKind.APPROVAL
        default_title = "A worker has a question" if is_question else "A worker needs approval"
        title, body = payload.get("title"), payload.get("body")
        now = self._clock()
        item = NeedsYouItem(
            id=existing[0].id if existing else nonsecret_uuid4_hex(),
            owner_user_id=task.owner_user_id,
            item_kind=kind,
            status=NeedsYouStatus.OPEN,
            title=title if isinstance(title, str) and title else default_title,
            body=body if isinstance(body, str) and body else f"For task: {task.title}",
            created_at=existing[0].created_at if existing else now,
            updated_at=now,
            agent_id=task.agent_id,
            task_id=task.id,
            session_id=session_id,
            requester_session_id=task.requester_session_id,
            prompt_ref=prompt_id,
            options=payload.get("options") or [],
        )
        self._store.create_or_update_needs_you_item(item)

    def _emit(self, task: TaskLifecycle, card: ProgressCardPayload | None) -> None:
        if card is not None and self._card_sink is not None:
            self._card_sink(task, card)
