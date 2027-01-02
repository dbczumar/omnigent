"""FastAPI server registration for the Omni Agents v2 orchestration core.

Keeps wiring in ``omnigent/server/app.py`` to a single ``register(...)`` call and
attaches the event-driven reconciler to ``FactoryRuntime`` through the one-way
``FactoryExtension`` interface (zero reverse imports from ``factory/``).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from omnigent.db.utils import get_or_create_engine
from omnigent.errors import ErrorCode, OmnigentError
from omnigent.omni_agents.agent_routes import create_omni_agent_crud_router
from omnigent.omni_agents.agent_service import (
    TASK_CHAT_LABEL_KEY,
    THREAD_LABEL_KEY,
    OmniAgentService,
)
from omnigent.omni_agents.agent_threads import OmniAgentThreads
from omnigent.omni_agents.models import (
    TERMINAL_TASK_STATES,
    SystemNoticeKind,
    TaskLifecycleState,
)
from omnigent.omni_agents.plain_execution import (
    PlainTaskDispatcher,
    ProgressCardSink,
    WorkerLauncher,
)
from omnigent.omni_agents.reconciler import OmniOrchestrationReconciler
from omnigent.omni_agents.routes import PromptAnswerSink, create_omni_agents_router
from omnigent.omni_agents.state_machine import TaskStateMachine
from omnigent.omni_agents.store import SqlAlchemyOmniOrchestrationStore

if TYPE_CHECKING:
    from fastapi import FastAPI
    from sqlalchemy import Engine

    from omnigent.entities import Conversation
    from omnigent.server.auth import AuthProvider
    from omnigent.stores.agent_store import AgentStore
    from omnigent.stores.conversation_store import ConversationStore
    from omnigent.stores.permission_store import PermissionStore
    from omnigent.stores.project_store import ProjectStore

__all__ = ["OmniAgentsRuntime", "register"]

_logger = logging.getLogger(__name__)


def _format_budget_exhausted_message(spent_micros: int, limit_micros: int) -> tuple[str, str]:
    spent_usd = spent_micros / 1_000_000
    limit_usd = limit_micros / 1_000_000
    title = "Monthly spend limit reached"
    message = (
        f"This agent reached its monthly spend limit "
        f"(${spent_usd:.2f} / ${limit_usd:.2f}). Raise the limit in Agent settings "
        f"or wait until next month, then retry."
    )
    return title, message


@dataclass(frozen=True)
class OmniAgentsRuntime:
    """Live orchestration components attached to ``app.state.omni_agents``."""

    store: SqlAlchemyOmniOrchestrationStore
    state_machine: TaskStateMachine
    dispatcher: PlainTaskDispatcher
    reconciler: OmniOrchestrationReconciler
    agent_service: OmniAgentService | None = None
    agent_threads: OmniAgentThreads | None = None

    def check_agent_budget(
        self, agent_id: str, user_id: str | None = None
    ) -> tuple[int, int] | None:
        """Return ``(spent_micros, limit_micros)`` if *agent_id* exceeded its monthly cap."""
        if self.agent_service is None or self.agent_threads is None:
            return None
        record = self.agent_service.get_agent(agent_id, user_id)
        if record is None and user_id is not None:
            record = self.agent_service.get_agent(agent_id, None)
        if record is None:
            return None
        limit_micros = record.to_dict().get("monthly_limit_micros")
        if not isinstance(limit_micros, int) or limit_micros <= 0:
            return None
        spend = self.agent_threads.monthly_spend(agent_id, limit_micros=limit_micros)
        if spend.get("over_limit"):
            return int(spend["spent_micros"]), limit_micros
        return None

    def enforce_session_budget(
        self,
        conv: Conversation,
        *,
        user_id: str | None = None,
    ) -> None:
        """Refuse interactive or task-chat turns when *conv*'s Omni Agent hit its monthly cap.

        Uses structured task links only (``omni_agent_task_chat`` label plus queued tasks owned
        by the caller on this agent) to pause non-terminal tasks into
        :attr:`TaskLifecycleState.PAUSED_BUDGET` behind the agent's grouped budget blocker.
        """
        if self.agent_service is None or self.agent_threads is None:
            return
        labels = conv.labels if isinstance(conv.labels, dict) else {}
        agent_id = labels.get(THREAD_LABEL_KEY) or conv.project_id
        if not isinstance(agent_id, str) or not agent_id:
            return
        record = self.agent_service.get_agent(agent_id, user_id)
        if record is None and user_id is not None:
            record = self.agent_service.get_agent(agent_id, None)
        if record is None:
            return
        exceeded = self.check_agent_budget(agent_id, user_id)
        if exceeded is None:
            return

        spent_micros, limit_micros = exceeded
        title, message = _format_budget_exhausted_message(spent_micros, limit_micros)

        candidate_task_ids: list[str] = []
        task_chat_id = labels.get(TASK_CHAT_LABEL_KEY)
        if isinstance(task_chat_id, str) and task_chat_id:
            candidate_task_ids.append(task_chat_id)

        # Group affected tasks by owner so record_systemic_blocker preserves ownership invariants.
        blocker_owner = user_id or record.project.user_id or ""
        tasks_by_owner: dict[str, list[str]] = {}
        seen_task_ids: set[str] = set()
        for tid in candidate_task_ids:
            task = self.store.get_task(tid)
            if (
                task is None
                or task.agent_id != agent_id
                or task.state in TERMINAL_TASK_STATES
                or task.state == TaskLifecycleState.PAUSED_BUDGET
            ):
                continue
            if task.id not in seen_task_ids:
                seen_task_ids.add(task.id)
                tasks_by_owner.setdefault(task.owner_user_id, []).append(task.id)

        # Monthly spend caps are per-agent: pause any queued tasks owned by this caller on
        # the same agent (covers "Chat about this task" when reusing the agent's main thread).
        queued_page = self.store.list_tasks(
            owner_user_id=blocker_owner,
            agent_id=agent_id,
            states=(TaskLifecycleState.QUEUED,),
        )
        for queued_task in queued_page.tasks:
            if queued_task.id not in seen_task_ids:
                seen_task_ids.add(queued_task.id)
                tasks_by_owner.setdefault(queued_task.owner_user_id, []).append(queued_task.id)

        group_key = f"budget:agent:{agent_id}"
        if tasks_by_owner:
            for owner_id, task_ids in tasks_by_owner.items():
                self.state_machine.record_systemic_blocker(
                    owner_id,
                    SystemNoticeKind.BUDGET_EXHAUSTED,
                    group_key,
                    title,
                    message,
                    task_ids,
                    agent_id=agent_id,
                    target_state=TaskLifecycleState.PAUSED_BUDGET,
                )
        else:
            self.state_machine.record_systemic_blocker(
                blocker_owner,
                SystemNoticeKind.BUDGET_EXHAUSTED,
                group_key,
                title,
                message,
                [],
                agent_id=agent_id,
                target_state=TaskLifecycleState.PAUSED_BUDGET,
            )

        raise OmnigentError(message, code=ErrorCode.MONTHLY_SPEND_LIMIT)

    def start_reconciler_loop(
        self,
        *,
        gate: Callable[[], bool],
        interval_seconds: float = 60.0,
    ) -> asyncio.Task[None]:
        """Run the idempotent stall backstop periodically while *gate* is open."""

        async def _loop() -> None:
            while True:
                await asyncio.sleep(interval_seconds)
                try:
                    if not await asyncio.to_thread(gate):
                        continue
                    await asyncio.to_thread(self.reconciler.reconcile_once)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    _logger.exception("Omni Agents stall reconciler tick failed")

        return asyncio.create_task(_loop(), name="omni-agents-reconciler")


def register(
    app: FastAPI,
    *,
    auth_provider: AuthProvider | None,
    db_uri: str | None = None,
    engine: Engine | None = None,
    worker_launcher: WorkerLauncher | None = None,
    card_sink: ProgressCardSink | None = None,
    enabled_for: Callable[[str], bool] | None = None,
    session_owner: Callable[[str], str | None] | None = None,
    prompt_answer_sink: PromptAnswerSink | None = None,
    project_store: ProjectStore | None = None,
    conversation_store: ConversationStore | None = None,
    permission_store: PermissionStore | None = None,
    agent_store: AgentStore | None = None,
) -> OmniAgentsRuntime:
    """Mount Omni Agents v2 orchestration and CRUD routes and register the reconciler.

    *enabled_for*, *session_owner* and *prompt_answer_sink* are passed to
    :func:`~omnigent.omni_agents.routes.create_omni_agents_router`. When
    *project_store* is supplied, the ``/v1/omni-agents`` lifecycle and thread
    routes are mounted as well.
    """
    resolved_engine = engine
    if resolved_engine is None:
        if not db_uri:
            raise ValueError("register() requires either db_uri or engine")
        resolved_engine = get_or_create_engine(db_uri)

    store = SqlAlchemyOmniOrchestrationStore(resolved_engine)
    state_machine = TaskStateMachine(store)
    factory_runtime = getattr(app.state, "factory", None)

    agent_service = (
        OmniAgentService(project_store, factory=factory_runtime)
        if project_store is not None
        else None
    )
    agent_threads = (
        OmniAgentThreads(
            conversation_store,
            permission_store=permission_store,
            agent_store=agent_store,
        )
        if project_store is not None and conversation_store is not None
        else None
    )

    def _budget_guard(task) -> tuple[int, int] | None:
        if agent_service is None or agent_threads is None:
            return None
        record = agent_service.get_agent(task.agent_id, task.owner_user_id or None)
        if record is None:
            return None
        limit_micros = record.to_dict().get("monthly_limit_micros")
        if not isinstance(limit_micros, int) or limit_micros <= 0:
            return None
        spend = agent_threads.monthly_spend(task.agent_id, limit_micros=limit_micros)
        if spend.get("over_limit"):
            return int(spend["spent_micros"]), limit_micros
        return None

    dispatcher = PlainTaskDispatcher(
        state_machine,
        store=store,
        worker_launcher=worker_launcher,
        card_sink=card_sink,
        budget_guard=(
            _budget_guard if agent_service is not None and agent_threads is not None else None
        ),
    )
    reconciler = OmniOrchestrationReconciler(
        store,
        state_machine,
        dispatcher=dispatcher,
        card_sink=card_sink,
        conversation_store=conversation_store,
    )

    if factory_runtime is not None and hasattr(factory_runtime, "register_extension"):
        factory_runtime.register_extension(reconciler, join_session_hooks=False)

    active_agent_ids = (
        (lambda owner: {agent.id for agent in agent_service.list_agents(owner)})
        if agent_service is not None
        else None
    )

    app.include_router(
        create_omni_agents_router(
            store=store,
            state_machine=state_machine,
            auth_provider=auth_provider,
            plain_dispatcher=dispatcher,
            enabled_for=enabled_for,
            session_owner=session_owner,
            prompt_answer_sink=prompt_answer_sink,
            active_agent_ids=active_agent_ids,
        ),
        prefix="/v1",
        tags=["omni-agents"],
    )

    if agent_service is not None:
        app.include_router(
            create_omni_agent_crud_router(
                service=agent_service,
                threads=agent_threads,
                auth_provider=auth_provider,
                orchestration_store=store,
                state_machine=state_machine,
                dispatcher=dispatcher,
            ),
            prefix="/v1",
            tags=["omni-agents"],
        )

    runtime = OmniAgentsRuntime(
        store=store,
        state_machine=state_machine,
        dispatcher=dispatcher,
        reconciler=reconciler,
        agent_service=agent_service,
        agent_threads=agent_threads,
    )
    app.state.omni_agents = runtime
    return runtime
