"""Turning Factory on for an Omni Agent's project, so its sessions get the board.

An agent's project starts as an ordinary hidden project. Its sessions get Omni's
guidance, the agent's mandate and the Factory board tools only once Factory is on
for it, which also creates its Lead. :func:`ensure_agent_active` does that, the first
time, as the agent's owner, and seeds the mandate from the agent's instructions while
the project has none. It's idempotent and needs no request, so a route, the
scheduler or the first visit can all call it before they file a session.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from omnigent.errors import ErrorCode, OmnigentError
from omnigent.factory.role_agents import mint_lead_agent
from omnigent.omni_agents import agent_block
from omnigent.omni_agents.auditor import ensure_auditor
from omnigent.omni_agents.back_office import ensure_back_office
from omnigent.planes.project_records import factory_enabled, factory_settings

if TYPE_CHECKING:
    from omnigent.entities import Project
    from omnigent.factory.runtime import FactoryRuntime

_logger = logging.getLogger(__name__)

_ENABLE_ATTEMPTS = 3


def _agent_project(factory: FactoryRuntime, project_id: str, owner_user_id: str | None) -> Project:
    project = factory.project(project_id, refresh_gate=False)
    block = agent_block(project.config) if project is not None else None
    # A deleted agent stays dark until restore clears its record.
    if (
        project is None
        or block is None
        or isinstance(block.get("deleted"), dict)
        or project.user_id != owner_user_id
    ):
        raise OmnigentError("Agent not found", code=ErrorCode.NOT_FOUND)
    return project


def _check_host_target(project: Project, owner_user_id: str | None, host_store: Any) -> None:
    """Refuse a named host the owner doesn't own, as Factory's own opt-in does.

    An agent with no host yet still activates: picking one comes after, and a session
    can't launch without it anyway.
    """
    from omnigent.server.routes._session_create_validation import (
        _project_uses_managed_runtime,
        _require_absolute_host_workspace,
    )

    config = project.config or {}
    host_id = config.get("host_id")
    if _project_uses_managed_runtime(config) or not (isinstance(host_id, str) and host_id.strip()):
        return
    workspace = config.get("workspace")
    if not isinstance(workspace, str) or not workspace.strip():
        raise OmnigentError(
            "Choose a working directory on the selected host", code=ErrorCode.INVALID_INPUT
        )
    _require_absolute_host_workspace(workspace)
    if host_store is not None:
        from omnigent.server.routes._host_launch import resolve_host_owner

        resolve_host_owner(user_id=owner_user_id, host_id=host_id, host_store=host_store)


def ensure_agent_active(
    factory: FactoryRuntime,
    agent_project_id: str,
    owner_user_id: str | None,
    *,
    host_store: Any = None,
) -> Project:
    """Turn Factory on for the agent's project as its owner, and return the project.

    The activation that turns Factory on also seeds the mandate from the agent's
    ``instructions`` if it has none, so a mandate the owner later clears stays clear.
    Blocking; call it from a worker thread. Pass the server's ``host_store`` so a
    named host is checked against the owner.

    :raises OmnigentError: ``NOT_FOUND`` unless *agent_project_id* is an agent's
        project owned by *owner_user_id*; ``FORBIDDEN`` when Factory is off for the owner.
    """
    if not factory.enabled_for(owner_user_id):
        raise OmnigentError(
            "Omni Agents need Factory, which is off for this account", code=ErrorCode.FORBIDDEN
        )
    project = _agent_project(factory, agent_project_id, owner_user_id)
    for attempt in range(_ENABLE_ATTEMPTS):
        if factory_enabled(project.config) and factory.settings.lead_exists(project.id):
            break
        had_lead = factory.settings.lead_exists(project.id)
        _check_host_target(project, owner_user_id, host_store)
        try:
            updated = factory.settings.update(
                project.id,
                actor_user_id=owner_user_id,
                changes={"enabled": True},
                expected_config=project.config,
            )
        except OmnigentError as exc:
            # Another first visit changed the config under us; read it again.
            if exc.code != ErrorCode.CONFLICT or attempt == _ENABLE_ATTEMPTS - 1:
                raise
            project = _agent_project(factory, agent_project_id, owner_user_id)
            continue
        if updated is None:
            raise OmnigentError("Agent not found", code=ErrorCode.NOT_FOUND)
        project = updated
        factory.ticket_activity_hinted(project.id)
        if not had_lead:
            mint_lead_agent(factory, project, owner_user_id)
            project = _seed_mandate(factory, project, owner_user_id)
        _logger.info("Turned Factory on for Omni Agent project %s", project.id)
        break
    # Also on every later visit, so an agent made before the back office gets one.
    ensure_back_office(factory, project)
    ensure_auditor(factory, project)
    factory.refresh_project_gate(project.id, project)
    return project


def _seed_mandate(factory: FactoryRuntime, project: Project, owner_user_id: str | None) -> Project:
    """Copy the agent's instructions into an empty mandate; a concurrent edit wins."""
    mandate = factory_settings(project.config).get("mandate")
    instructions = (agent_block(project.config) or {}).get("instructions")
    if (isinstance(mandate, str) and mandate.strip()) or not (
        isinstance(instructions, str) and instructions.strip()
    ):
        return project
    try:
        seeded = factory.settings.update(
            project.id,
            actor_user_id=owner_user_id,
            changes={"mandate": instructions.strip()},
            expected_config=project.config,
        )
    except OmnigentError as exc:
        if exc.code != ErrorCode.CONFLICT:
            raise
        _logger.info("Kept the mandate edited during activation of %s", project.id)
        return factory.project(project.id, refresh_gate=False) or project
    return seeded or project
