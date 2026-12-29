"""The harness an Omni Agent's workers start on.

An agent is a project whose ``config`` carries an ``omni_agent`` block. Its
``worker_harness`` names the native harness new role sessions on the agent's board
launch with when the role names no agent of its own. Changing it never touches a
running session: the agent a session runs is fixed when it's created, so only
workers started afterwards pick the new harness up.

Only Managers (which includes the owner) change it, and only to a registered native
harness whose agent keeps approval on.
"""

import asyncio
from collections.abc import Mapping
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from omnigent.entities import Project
from omnigent.errors import ErrorCode, OmnigentError
from omnigent.factory.access import FactoryAccess, FactoryCaller, factory_for
from omnigent.factory.agent_rules import require_agent_keeps_approval
from omnigent.factory.runtime import FactoryRuntime
from omnigent.harness_aliases import canonicalize_harness
from omnigent.harness_availability import harness_launch_availability
from omnigent.harness_plugins import NativeCodingAgent
from omnigent.native.native_coding_agents import (
    CLAUDE_NATIVE_CODING_AGENT,
    NATIVE_CODING_AGENTS,
    native_coding_agent_for_harness,
)
from omnigent.server.auth import LEVEL_MANAGE
from omnigent.stores.project_store import ProjectStore

# The agent block's key, as the Omni Agents service writes it.
OMNI_AGENT_CONFIG_KEY = "omni_agent"
WORKER_HARNESS_KEY = "worker_harness"
DEFAULT_WORKER_HARNESS = CLAUDE_NATIVE_CODING_AGENT.harness


def _agent_block(config: Mapping[str, Any]) -> dict[str, Any] | None:
    block = config.get(OMNI_AGENT_CONFIG_KEY)
    return block if isinstance(block, dict) else None


def saved_worker_harness(config: Mapping[str, Any]) -> str | None:
    """The agent's chosen native worker harness, or ``None`` when unset or not an agent."""
    block = _agent_block(config)
    value = block.get(WORKER_HARNESS_KEY) if block else None
    if not isinstance(value, str):
        return None
    native = native_coding_agent_for_harness(canonicalize_harness(value))
    return native.harness if native is not None else None


def worker_default_agent_name(project: Project) -> str | None:
    """The native agent new workers on *project*'s board default to, if it's an agent
    with a worker harness set."""
    harness = saved_worker_harness(project.config)
    native = native_coding_agent_for_harness(harness) if harness else None
    return native.agent_name if native is not None else None


def _native_for(value: str) -> NativeCodingAgent | None:
    """The native harness *value* names, by harness id (``codex-native``) or key (``codex``)."""
    text = value.strip()
    native = native_coding_agent_for_harness(canonicalize_harness(text))
    if native is not None:
        return native
    return next((agent for agent in NATIVE_CODING_AGENTS if agent.key == text.lower()), None)


def _invalid(message: str) -> OmnigentError:
    return OmnigentError(message, code=ErrorCode.INVALID_INPUT)


def _host_harnesses(request: Request, project: Project) -> Any:
    """The configured harnesses of the project's saved host, or ``None`` if unknown."""
    host_id = project.config.get("host_id")
    hosts = getattr(request.app.state, "host_store", None)
    if not isinstance(host_id, str) or not host_id or hosts is None:
        return None
    host = hosts.get_host(host_id)
    return host.configured_harnesses if host is not None else None


def _view(request: Request, project: Project, *, show_host: bool) -> dict[str, Any]:
    saved = saved_worker_harness(project.config)
    # The host is the owner's; only those who may change the setting see its readiness.
    configured = _host_harnesses(request, project) if show_host else None
    options = []
    for native in NATIVE_CODING_AGENTS:
        ready = harness_launch_availability(native.harness, configured)[0] if configured else None
        options.append({"harness": native.harness, "name": native.display_name, "ready": ready})
    return {
        "object": "omni_agent.worker_harness",
        "agent_id": project.id,
        "worker_harness": saved or DEFAULT_WORKER_HARNESS,
        "is_default": saved is None,
        "options": options,
    }


def _require_agent(project: Project) -> dict[str, Any]:
    block = _agent_block(project.config)
    if block is None:
        raise OmnigentError("Agent not found", code=ErrorCode.NOT_FOUND)
    return block


def set_worker_harness(
    factory: FactoryRuntime,
    request: Request,
    caller: FactoryCaller,
    harness: str,
    project_store: ProjectStore,
) -> dict[str, Any]:
    """Save *harness* as the agent's worker harness after the launch rules pass.

    :raises OmnigentError: ``INVALID_INPUT`` for an unknown or non-native harness, one
        the agent's host doesn't have, or one whose agent skips approval.
    """
    _require_agent(caller.project)
    native = _native_for(harness)
    if native is None:
        raise _invalid(f"{harness!r} isn't a native harness workers can start on")
    configured = _host_harnesses(request, caller.project)
    # Needs-auth and similar advisory reports read as None and can still launch.
    if configured and harness_launch_availability(native.harness, configured)[0] is False:
        raise _invalid(f"{native.display_name} isn't set up on this agent's host")
    agent = factory.agent_store.get_by_name(native.agent_name) if factory.agent_store else None
    if agent is None or not agent.operator_authored:
        raise _invalid(f"{native.display_name} isn't registered on this server")
    # The same rule role launches enforce: no worker runs with approval skipped.
    require_agent_keeps_approval(factory, agent, "this agent's workers")
    # Reread just before writing, so a config saved since the gate's read isn't reverted.
    project = project_store.get(caller.project.id, user_id=caller.project.user_id)
    if project is None:
        raise OmnigentError("Agent not found", code=ErrorCode.NOT_FOUND)
    block = _require_agent(project)
    config = {
        **project.config,
        OMNI_AGENT_CONFIG_KEY: {**block, WORKER_HARNESS_KEY: native.harness},
    }
    updated = project_store.update(project.id, user_id=project.user_id, config=config)
    if updated is None:
        raise OmnigentError("Agent not found", code=ErrorCode.NOT_FOUND)
    return _view(request, updated, show_host=True)


class WorkerHarnessRequest(BaseModel):
    harness: str = Field(min_length=1, max_length=64)


def create_worker_harness_router(access: FactoryAccess, project_store: ProjectStore) -> APIRouter:
    """``/projects/{project_id}/worker-harness``: read for members, set by Managers."""
    from omnigent.factory.module import gate

    router = APIRouter(include_in_schema=False)
    reader = Annotated[FactoryCaller, Depends(gate(access, active=False))]
    manager = Annotated[
        FactoryCaller,
        Depends(gate(access, min_level=LEVEL_MANAGE, human_only=True, active=False)),
    ]
    path = "/projects/{project_id}/worker-harness"

    @router.get(path)
    async def get_worker_harness(request: Request, caller: reader) -> dict[str, Any]:
        _require_agent(caller.project)
        return await asyncio.to_thread(
            lambda: _view(request, caller.project, show_host=caller.level >= LEVEL_MANAGE)
        )

    @router.put(path)
    async def put_worker_harness(
        request: Request, caller: manager, body: WorkerHarnessRequest
    ) -> dict[str, Any]:
        factory = factory_for(request, caller.project.user_id)
        result = await asyncio.to_thread(
            set_worker_harness, factory, request, caller, body.harness, project_store
        )
        if access.announce_projects_changed is not None:
            access.announce_projects_changed(caller.project.user_id)
        return result

    return router
