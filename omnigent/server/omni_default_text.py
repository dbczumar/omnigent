"""Bring an existing Omni's starting text up to today's default.

An Omni made before the default changed keeps the old opening in its description, its
instructions and its mandate until its owner next opens it. Then only that opening is
replaced; anything the person or Omni added after it, such as jobs, stays.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

from omnigent.errors import ErrorCode, OmnigentError
from omnigent.planes.project_records import (
    PROJECT_MANDATE_MAX_BYTES,
    factory_enabled,
    factory_settings,
)
from omnigent.server.omni_agents import (
    INSTRUCTIONS_MAX_CHARS,
    OMNI_BUILTIN,
    OMNI_DESCRIPTION,
    OMNI_DESCRIPTION_BEFORE,
    OmniAgent,
    OmniAgentService,
    agent_block,
    upgraded_omni_instructions,
)
from omnigent.server.project_text_refresh import refresh_after_project_text_edit

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from omnigent.entities import Project

_logger = logging.getLogger(__name__)


def upgrade_omni_block(
    service: OmniAgentService, user_id: str | None, agent: OmniAgent
) -> OmniAgent:
    """*agent* with its stored description and instructions on today's defaults, when it is
    *user_id*'s own Omni still holding the earlier ones. Blocking.

    Never fails the caller: on an error *agent* comes back unchanged and it is logged.
    """
    if agent.builtin != OMNI_BUILTIN or agent.project.user_id != user_id:
        return agent
    stored = agent_block(agent.project) or {}
    description = (
        OMNI_DESCRIPTION if stored.get("description") == OMNI_DESCRIPTION_BEFORE else None
    )
    kept = stored.get("instructions")
    instructions = upgraded_omni_instructions(kept) if isinstance(kept, str) else None
    if instructions is not None and len(instructions) > INSTRUCTIONS_MAX_CHARS:
        instructions = None  # the longer opening wouldn't fit; keep what the person has
    if description is None and instructions is None:
        return agent
    try:
        updated = service.update(
            user_id, agent.id, description=description, instructions=instructions
        )
    except Exception:  # an old opening must never stop the chat opening
        _logger.exception("Could not update Omni's description in %s", agent.id)
        return agent
    return updated or agent


async def upgrade_omni_mandate(app: Any, user_id: str | None, agent: OmniAgent) -> None:
    """Put *user_id*'s own Omni's mandate on today's default opening, when it still opens
    with the earlier one, and carry it into its live sessions.

    Never fails the caller: an edit racing it wins, and an error is logged.
    """
    factory = getattr(app.state, "factory", None)
    if (
        factory is None
        or agent.builtin != OMNI_BUILTIN
        or agent.project.user_id != user_id
        or not factory_enabled(agent.project.config)
    ):
        return
    planned = upgraded_omni_instructions(agent.instructions or "")
    if planned is None or len(planned.encode()) > PROJECT_MANDATE_MAX_BYTES:
        return

    def guard(project: Project, _session: Session) -> None:
        # Checked under the row lock: an edit saved since the read wins over the upgrade.
        mandate = factory_settings(project.config).get("mandate")
        if not isinstance(mandate, str) or upgraded_omni_instructions(mandate) != planned:
            raise OmnigentError("The mandate changed", code=ErrorCode.CONFLICT)

    def write() -> Project | None:
        try:
            return factory.settings.update(
                agent.id, actor_user_id=user_id, changes={"mandate": planned}, authorize=guard
            )
        except OmnigentError as exc:
            if exc.code != ErrorCode.CONFLICT:
                raise
            return None

    try:
        project = await asyncio.to_thread(write)
    except Exception:  # an old opening must never stop the chat opening
        _logger.exception("Could not update Omni's starting text in %s", agent.id)
        return
    if project is not None:
        _logger.info("Updated Omni's starting text in %s", agent.id)
        refresh_after_project_text_edit(app, project)
