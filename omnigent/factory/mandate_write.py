"""A person's edit of a project's mandate, by any route that offers one.

Every such edit is checked against the editor's level on the locked row, kept in the
mandate's history and carried into the project's live sessions, so the board's
settings and an Omni Agent's instructions write the same text the same way.
"""

from __future__ import annotations

import asyncio
from typing import Any

from omnigent.entities import Project
from omnigent.factory.runtime import FactoryRuntime
from omnigent.server.project_text_refresh import refresh_after_project_text_edit


async def record_mandate_edit(
    app: Any, factory: FactoryRuntime, project: Project, before: str, *, user_id: str | None
) -> None:
    """Record a saved mandate edit from *before* and refresh the project's sessions."""
    # Imported here so loading the server app doesn't load the beta package.
    from omnigent.factory.beta.text_history import mandate_of, record_change

    await asyncio.to_thread(
        record_change, factory, project, before, mandate_of(project), via="person", user_id=user_id
    )
    refresh_after_project_text_edit(app, project)


async def replace_mandate(
    app: Any,
    factory: FactoryRuntime,
    project_id: str,
    *,
    user_id: str | None,
    level: int | None,
    mandate: str,
) -> Project | None:
    """Replace the project's mandate as *user_id*, at *level*; empty text removes it.

    :returns: The updated project, or ``None`` when it doesn't exist.
    :raises OmnigentError: ``FORBIDDEN`` below the mandate's level, ``INVALID_INPUT``
        for text the mandate can't hold.
    """
    from omnigent.factory.beta.text_history import capture_replaced

    authorize, replaced = capture_replaced()
    project = await asyncio.to_thread(
        factory.settings.update,
        project_id,
        actor_user_id=user_id,
        actor_level=level,
        changes={"mandate": mandate.strip() or None},
        authorize=authorize,
    )
    if project is not None:
        await record_mandate_edit(app, factory, project, replaced[-1], user_id=user_id)
    return project
