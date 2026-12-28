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
from typing import TYPE_CHECKING

from omnigent.errors import ErrorCode, OmnigentError
from omnigent.factory.project_settings import factory_enabled, factory_settings
from omnigent.factory.role_agents import mint_lead_agent
from omnigent.omni_agents import agent_block

if TYPE_CHECKING:
    from omnigent.entities import Project
    from omnigent.factory.runtime import FactoryRuntime

_logger = logging.getLogger(__name__)

_ENABLE_ATTEMPTS = 3


def _agent_project(factory: FactoryRuntime, project_id: str, owner_user_id: str | None) -> Project:
    project = factory.project(project_id, refresh_gate=False)
    if project is None or agent_block(project.config) is None or project.user_id != owner_user_id:
        raise OmnigentError("Agent not found", code=ErrorCode.NOT_FOUND)
    return project


def ensure_agent_active(
    factory: FactoryRuntime, agent_project_id: str, owner_user_id: str | None
) -> Project:
    """Turn Factory on for the agent's project as its owner, and return the project.

    Seeds the mandate from the agent's ``instructions`` while the mandate is empty.
    Blocking; call it from a worker thread.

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
        if not had_lead:
            mint_lead_agent(factory, project, owner_user_id)
        _logger.info("Turned Factory on for Omni Agent project %s", project.id)
        break
    mandate = factory_settings(project.config).get("mandate")
    instructions = (agent_block(project.config) or {}).get("instructions")
    if (
        not (isinstance(mandate, str) and mandate.strip())
        and isinstance(instructions, str)
        and instructions.strip()
    ):
        seeded = factory.settings.update(
            project.id, actor_user_id=owner_user_id, changes={"mandate": instructions.strip()}
        )
        if seeded is not None:
            project = seeded
    factory.refresh_project_gate(project.id, project)
    return project
