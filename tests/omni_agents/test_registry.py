"""Unit tests for ``omnigent.omni_agents.registry``."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from fastapi import FastAPI

from omnigent.omni_agents.registry import (
    OmniAgentsServerContext,
    list_plugins,
    mount_omni_agents,
    register_plugin,
    start_omni_agents_lifespan,
    stop_omni_agents_lifespan,
    unregister_plugin,
)


def _dummy_context(app: FastAPI) -> OmniAgentsServerContext:
    return OmniAgentsServerContext(
        app=app,
        auth_provider=None,
        project_store=None,
        conversation_store=SimpleNamespace(),  # type: ignore[arg-type]
        permission_store=None,
        agent_store=None,
        scheduled_task_store=None,
        project_access_provider=None,
        factory_enabled_for=None,
        session_owner=None,
    )


def test_builtin_plugins_registered_and_custom_plugin_mounts() -> None:
    names = [p.name for p in list_plugins()]
    assert "goals" in names
    assert "core" in names

    mounted: list[str] = []
    app = FastAPI()

    try:
        register_plugin("test_ext", lambda ctx: mounted.append(ctx.app.title))
        mount_omni_agents(_dummy_context(app))
        assert mounted == [app.title]
    finally:
        unregister_plugin("test_ext")


@pytest.mark.asyncio
async def test_lifespan_starts_and_cancels_plugin_tasks() -> None:
    app = FastAPI()
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def _worker() -> None:
        started.set()
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    try:
        register_plugin(
            "test_bg",
            lambda _ctx: None,
            on_startup=lambda _app: asyncio.create_task(_worker()),
        )
        tasks = start_omni_agents_lifespan(app)
        assert len(tasks) == 1
        await asyncio.wait_for(started.wait(), timeout=2.0)

        await stop_omni_agents_lifespan(app)
        assert cancelled.is_set()
    finally:
        unregister_plugin("test_bg")
