"""Single plugin registry for mounting Omni Agents routes and lifespan hooks.

``omnigent/server/app.py`` calls :func:`mount_omni_agents`,
:func:`start_omni_agents_lifespan`, and :func:`stop_omni_agents_lifespan` once
each. New Omni Agents sub-modules register themselves here instead of editing
``app.py``, eliminating cross-pillar merge conflicts and keeping changes scoped
to ``omnigent/omni_agents/``.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from omnigent.omni_agents import module as omni_agents_module
from omnigent.omni_agents.agent_threads import OmniAgentThreads
from omnigent.omni_agents.live_adapters import (
    build_app_turn_deliverer,
    build_ephemeral_worker_launcher,
    build_progress_card_sink,
    build_prompt_answer_sink,
)
from omnigent.omni_agents.server_wiring import register_omni_goals_from_project_store

if TYPE_CHECKING:
    from fastapi import FastAPI

    from omnigent.server.auth import AuthProvider
    from omnigent.stores.agent_store import AgentStore
    from omnigent.stores.conversation_store import ConversationStore
    from omnigent.stores.permission_store import PermissionStore
    from omnigent.stores.project_store import ProjectStore
    from omnigent.stores.project_store.access import ProjectAccessProvider
    from omnigent.stores.scheduled_task_store import ScheduledTaskStore

__all__ = [
    "LifespanHook",
    "OmniAgentsPlugin",
    "OmniAgentsServerContext",
    "PluginRegistrar",
    "list_plugins",
    "mount_omni_agents",
    "register_plugin",
    "start_omni_agents_lifespan",
    "stop_omni_agents_lifespan",
    "unregister_plugin",
]


@dataclass(frozen=True)
class OmniAgentsServerContext:
    """Server dependencies passed to every Omni Agents plugin during app assembly."""

    app: FastAPI
    auth_provider: AuthProvider | None
    project_store: ProjectStore | None
    conversation_store: ConversationStore
    permission_store: PermissionStore | None
    agent_store: AgentStore | None
    scheduled_task_store: ScheduledTaskStore | None
    project_access_provider: ProjectAccessProvider | None
    factory_enabled_for: Callable[[str | None], bool] | None
    session_owner: Callable[[str], str | None] | None


PluginRegistrar = Callable[[OmniAgentsServerContext], None]
LifespanHook = Callable[["FastAPI"], Any]


@dataclass(frozen=True)
class OmniAgentsPlugin:
    """Named Omni Agents server extension mounted via :func:`mount_omni_agents`."""

    name: str
    mount: PluginRegistrar
    on_startup: LifespanHook | None = None


_PLUGINS: dict[str, OmniAgentsPlugin] = {}


def register_plugin(
    name: str,
    mount: PluginRegistrar,
    *,
    on_startup: LifespanHook | None = None,
) -> None:
    """Register (or replace) a named Omni Agents plugin."""
    _PLUGINS[name] = OmniAgentsPlugin(name=name, mount=mount, on_startup=on_startup)


def unregister_plugin(name: str) -> None:
    """Remove a previously registered plugin (primarily for tests)."""
    _PLUGINS.pop(name, None)


def list_plugins() -> tuple[OmniAgentsPlugin, ...]:
    """Return registered plugins in registration order."""
    return tuple(_PLUGINS.values())


def _mount_goals(ctx: OmniAgentsServerContext) -> None:
    if ctx.project_store is None:
        return
    register_omni_goals_from_project_store(
        ctx.app,
        auth_provider=ctx.auth_provider,
        project_store=ctx.project_store,
        project_access_provider=ctx.project_access_provider,
        factory_enabled_for=ctx.factory_enabled_for,
        scheduled_task_store=ctx.scheduled_task_store,
    )


def _mount_core_runtime(ctx: OmniAgentsServerContext) -> None:
    if ctx.project_store is None or not getattr(ctx.project_store, "storage_location", None):
        return
    threads = OmniAgentThreads(ctx.conversation_store, ctx.permission_store)
    omni_agents_module.register(
        ctx.app,
        db_uri=ctx.project_store.storage_location,
        auth_provider=ctx.auth_provider,
        enabled_for=ctx.factory_enabled_for,
        session_owner=ctx.session_owner,
        worker_launcher=build_ephemeral_worker_launcher(
            ctx.conversation_store,
            ctx.permission_store,
            turn_deliverer=build_app_turn_deliverer(ctx.app, ctx.conversation_store),
            threads=threads,
            project_store=ctx.project_store,
        ),
        card_sink=build_progress_card_sink(ctx.conversation_store),
        prompt_answer_sink=build_prompt_answer_sink(),
        project_store=ctx.project_store,
        conversation_store=ctx.conversation_store,
        permission_store=ctx.permission_store,
        agent_store=ctx.agent_store,
    )


def _start_core_reconciler(app: FastAPI) -> asyncio.Task[None] | None:
    runtime = getattr(app.state, "omni_agents", None)
    if runtime is None:
        return None
    app.state.omni_agents_loop = asyncio.get_running_loop()
    task = runtime.start_reconciler_loop(gate=app.state.factory_background_gate)
    app.state.omni_reconciler_task = task
    return task


register_plugin("goals", _mount_goals)
register_plugin("core", _mount_core_runtime, on_startup=_start_core_reconciler)


def mount_omni_agents(ctx: OmniAgentsServerContext) -> None:
    """Mount all registered Omni Agents plugins onto *ctx.app*."""
    for plugin in _PLUGINS.values():
        plugin.mount(ctx)


def start_omni_agents_lifespan(app: FastAPI) -> list[asyncio.Task[Any]]:
    """Run startup hooks for all registered Omni Agents plugins and record background tasks."""
    tasks: list[asyncio.Task[Any]] = []
    for plugin in _PLUGINS.values():
        if plugin.on_startup is None:
            continue
        result = plugin.on_startup(app)
        if isinstance(result, asyncio.Task):
            tasks.append(result)
    app.state.omni_agents_lifespan_tasks = tasks
    return tasks


async def stop_omni_agents_lifespan(app: FastAPI) -> None:
    """Cancel and await all Omni Agents background tasks started in lifespan."""
    tasks: list[asyncio.Task[Any]] = list(getattr(app.state, "omni_agents_lifespan_tasks", ()))
    reconciler_task = getattr(app.state, "omni_reconciler_task", None)
    if isinstance(reconciler_task, asyncio.Task) and reconciler_task not in tasks:
        tasks.append(reconciler_task)
    for task in tasks:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
