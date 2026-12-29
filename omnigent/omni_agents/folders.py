"""Each created agent's own working folder, so one agent's files never reach another.

Claude Code and the other harnesses read rules and skills from the folder a chat runs
in (``CLAUDE.md``, ``.claude/skills``), so agents that shared the person's last folder
shared whatever any of them wrote there. A created agent's project config names a
folder of its own instead, kept home-relative (``~/omni-agents/<name>-<id>``) because
the agent can run on any of the person's hosts. A launch creates it on the chosen host
and stores the host's absolute path on the session.
"""

from __future__ import annotations

import re
from typing import Any

#: Where agents' folders live on a host, relative to its home.
AGENT_FOLDER_ROOT = "~/omni-agents"
_SLUG_MAX_CHARS = 40
_AGENT_FOLDER = re.compile(r"^~/omni-agents/[a-z0-9][a-z0-9-]{0,63}$")
_ALREADY_EXISTS = "directory already exists"


def agent_folder(name: str, agent_id: str) -> str:
    """The folder for the agent *name* with id *agent_id*, e.g. ``~/omni-agents/triage-1a2b3c4d``.

    The id keeps two agents with one name apart; the name keeps it readable.
    """
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:_SLUG_MAX_CHARS].strip("-")
    suffix = re.sub(r"[^a-z0-9]", "", agent_id.lower())[:8] or "agent"
    return f"{AGENT_FOLDER_ROOT}/{slug}-{suffix}" if slug else f"{AGENT_FOLDER_ROOT}/{suffix}"


def is_agent_folder(workspace: object) -> bool:
    """Whether *workspace* is an agent's home-relative folder, still to be made on a host."""
    return isinstance(workspace, str) and _AGENT_FOLDER.match(workspace) is not None


async def materialize_agent_folder(*, host_registry: Any, host_conn: Any, folder: str) -> str:
    """Create *folder* on the host if it's missing, and return its absolute path there.

    :raises ValueError: When the host can't make it or it isn't a directory, with the
        host's reason.
    """
    from fastapi import HTTPException

    from omnigent.server.routes._workspace_validation import (
        WorkspaceValidationError,
        _ask_host_stat,
    )
    from omnigent.server.routes.hosts import _proxy_create_dir

    try:
        created = await _proxy_create_dir(
            host_registry=host_registry, host_conn=host_conn, path=folder
        )
    except HTTPException as exc:
        raise ValueError(f"couldn't create the agent's folder {folder}: {exc.detail}") from exc
    error = created.get("error")
    if created.get("status") == "failed" or (error and error != _ALREADY_EXISTS):
        raise ValueError(
            f"couldn't create the agent's folder {folder}: {error or 'unknown error'}"
        )
    try:
        stat = await _ask_host_stat(host_registry=host_registry, host_conn=host_conn, path=folder)
    except WorkspaceValidationError as exc:
        raise ValueError(f"couldn't check the agent's folder {folder}: {exc}") from exc
    canonical = stat.get("canonical_path")
    if not stat.get("exists") or stat.get("type") != "directory" or not isinstance(canonical, str):
        raise ValueError(f"the agent's folder {folder} isn't a directory on the host")
    return canonical


def chat_folder(project: Any) -> str | None:
    """The home-relative folder an agent's chats run in, or ``None`` for other projects.

    A created agent's saved folder when it has one; otherwise, as for Omni or an agent
    made before agents had folders, the one :func:`agent_folder` names for it.
    """
    from omnigent.server.omni_agents import OMNI_AGENT_CONFIG_KEY

    config = getattr(project, "config", None) or {}
    if not isinstance(config.get(OMNI_AGENT_CONFIG_KEY), dict):
        return None
    saved = config.get("workspace")
    if is_agent_folder(saved):
        return saved
    return agent_folder(project.name or "agent", project.id)


async def away_from_host_home(
    *, host_registry: Any, host_id: str, workspace: str, folder: str
) -> str:
    """*workspace*, or the agent's *folder* on the host when *workspace* is the host's home.

    Harnesses load the instruction and memory files of the folder a chat runs in, and a
    host's home is where every chat that didn't pick a folder lands. An agent's chat
    there would read whatever any other agent's chat left in it.

    :param workspace: The canonical folder the chat would run in.
    :raises ValueError: When the host can't make *folder*.
    """
    from omnigent.server.routes._workspace_validation import (
        WorkspaceValidationError,
        _ask_host_stat,
    )

    host_conn = host_registry.get(host_id)
    if host_conn is None:
        return workspace
    try:
        home = await _ask_host_stat(host_registry=host_registry, host_conn=host_conn, path="~")
    except WorkspaceValidationError:
        return workspace
    if home.get("canonical_path") != workspace:
        return workspace
    return await materialize_agent_folder(
        host_registry=host_registry, host_conn=host_conn, folder=folder
    )
