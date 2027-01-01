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

    from omnigent.server.auth import AuthProvider

__all__ = ["OmniAgentsRuntime", "register"]

_logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class OmniAgentsRuntime:
    """Live orchestration components attached to ``app.state.omni_agents``."""

    store: SqlAlchemyOmniOrchestrationStore
    state_machine: TaskStateMachine
    dispatcher: PlainTaskDispatcher
    reconciler: OmniOrchestrationReconciler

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
) -> OmniAgentsRuntime:
    """Mount Omni Agents v2 orchestration routes and register the reconciler.

    *enabled_for*, *session_owner* and *prompt_answer_sink* are passed to
    :func:`~omnigent.omni_agents.routes.create_omni_agents_router`.
    """
    resolved_engine = engine
    if resolved_engine is None:
        if not db_uri:
            raise ValueError("register() requires either db_uri or engine")
        resolved_engine = get_or_create_engine(db_uri)

    store = SqlAlchemyOmniOrchestrationStore(resolved_engine)
    state_machine = TaskStateMachine(store)
    dispatcher = PlainTaskDispatcher(
        state_machine,
        store=store,
        worker_launcher=worker_launcher,
        card_sink=card_sink,
    )
    reconciler = OmniOrchestrationReconciler(
        store,
        state_machine,
        dispatcher=dispatcher,
        card_sink=card_sink,
    )

    factory_runtime = getattr(app.state, "factory", None)
    if factory_runtime is not None and hasattr(factory_runtime, "register_extension"):
        factory_runtime.register_extension(reconciler, join_session_hooks=False)

    app.include_router(
        create_omni_agents_router(
            store=store,
            state_machine=state_machine,
            auth_provider=auth_provider,
            plain_dispatcher=dispatcher,
            enabled_for=enabled_for,
            session_owner=session_owner,
            prompt_answer_sink=prompt_answer_sink,
        ),
        prefix="/v1",
        tags=["omni-agents"],
    )

    runtime = OmniAgentsRuntime(
        store=store,
        state_machine=state_machine,
        dispatcher=dispatcher,
        reconciler=reconciler,
    )
    app.state.omni_agents = runtime
    return runtime
