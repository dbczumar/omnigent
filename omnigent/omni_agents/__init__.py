"""What makes a session an Omni Agent's: its guidance, its board and its task tool.

An Omni Agent is backed by a hidden Factory project whose ``config`` carries an
``omni_agent`` block. A session filed into that project is one of the agent's
sessions: it runs whatever native harness the project launches (Claude Code by
default), and the agent shows up only in what the session is launched with:

- :mod:`.guidance` adds the agent's fixed front-desk guidance ahead of Factory's
  notice and mandate, for sessions that aren't a Factory role;
- :mod:`.tools` adds ``omni_task_record``, which records a task on the agent's
  board in one call, next to Factory's own board tools;
- :mod:`.activation` turns Factory on for the agent's project, so the two above,
  the mandate and the board tools reach its sessions.
"""

from __future__ import annotations

from typing import Any

#: The project ``config`` key that marks a project as an Omni Agent's.
OMNI_AGENT_CONFIG_KEY = "omni_agent"


def agent_block(config: Any) -> dict[str, Any] | None:
    """The project config's ``omni_agent`` block, or ``None`` for an ordinary project."""
    if not isinstance(config, dict):
        return None
    block = config.get(OMNI_AGENT_CONFIG_KEY)
    return block if isinstance(block, dict) else None


def awaiting_introduction(block: dict[str, Any]) -> bool:
    """Whether a new agent's own first turn hasn't introduced it yet, named at send or not."""
    return block.get("unnamed") is True or block.get("named_at_send") is True


#: Factory tools an agent's own board doesn't offer, or refuse when called over MCP. Its
#: mandate changes only through ``omni_mandate_edit``, which keeps the same history; a
#: proposal over MCP would be a second path. ``omni_mandate_edit`` calls the tool in-process.
UNOFFERED_ON_AGENT_BOARD = frozenset({"mandate_propose"})

#: Project-lead tools, each usable by one kind of caller only (see ``project_leads``).
#: Named here, not imported from there, because ``project_leads`` imports this module.
AGENT_LIST_FOR_LEAD_TOOL_NAME = "project_agent_list"
LEAD_REPORT_TOOL_NAME = "project_lead_report"
LEAD_MESSAGE_TOOL_NAME = "project_lead_message"


def _unoffered_tools(block: dict[str, Any] | None) -> frozenset[str]:
    """The Factory tools a board with this ``omni_agent`` block is not offered.

    A tool a session can never get past its call-time check is hidden, so the model
    doesn't call it and get refused. The call-time checks still decide each call.
    """
    if block is None:
        return frozenset({LEAD_REPORT_TOOL_NAME, LEAD_MESSAGE_TOOL_NAME})
    unoffered = UNOFFERED_ON_AGENT_BOARD | {AGENT_LIST_FOR_LEAD_TOOL_NAME}
    if block.get("builtin") != "omni":
        unoffered |= {LEAD_MESSAGE_TOOL_NAME}
    return unoffered


def offered_factory_tools(tools: list[dict[str, Any]], config: Any) -> list[dict[str, Any]]:
    """The Factory tools a session on a project with this ``config`` is offered."""
    unoffered = _unoffered_tools(agent_block(config))
    return [tool for tool in tools if tool.get("name") not in unoffered]


def unoffered_tool_error(name: str, config: Any) -> str | None:
    """Why a call to *name* is refused on a project with this ``config``, else ``None``.

    Hiding a tool from the list isn't enough: a session that remembers its name could still
    call it, and an agent's mandate would get a second, unreviewed path.
    """
    if agent_block(config) is None or name not in UNOFFERED_ON_AGENT_BOARD:
        return None
    return (
        f"`{name}` isn't available on an agent's own board. Change the agent's mandate "
        "with `omni_mandate_edit` instead."
    )


def agent_name(name: str, config: Any) -> str:
    """An agent's name. Deleting one renames its project to free the name and keeps the
    name in the delete record, so read it from there while the agent is deleted."""
    deleted = (agent_block(config) or {}).get("deleted")
    kept = deleted.get("name") if isinstance(deleted, dict) else None
    return kept if isinstance(kept, str) and kept else name


#: Shown when someone is made a Manager of an agent that runs as its owner in person.
MANAGER_ACTS_AS_OWNER_WARNING = "They'll be able to act as you."


def is_agent_config(config: Any) -> bool:
    """Whether a project's ``config`` marks it as an Omni Agent's."""
    return agent_block(config) is not None


def runs_as_owner(config: Any, owner: str | None) -> bool:
    """Whether the agent's identity is its owner's own, so its Managers can act as them.

    The identity defaults to the owner; a team's service principal is the other kind.
    """
    block = agent_block(config)
    if block is None:
        return False
    identity = block.get("identity")
    return not isinstance(identity, str) or not identity or identity == owner


#: The ``omni_agent`` block key listing who the agent ran as before, and until when.
EARLIER_IDENTITIES_KEY = "earlier_identities"


def started_as_earlier_identity(config: Any, session_owner: str | None, created_at: Any) -> bool:
    """Whether a session is one the agent's earlier identity started before it changed.

    When an agent's ownership moves, tickets already running finish under the old
    identity, so its sessions from before the change still work for the project.
    """
    block = agent_block(config)
    if block is None or session_owner is None or not isinstance(created_at, int):
        return False
    entries = block.get(EARLIER_IDENTITIES_KEY)
    return isinstance(entries, list) and any(
        isinstance(entry, dict)
        and entry.get("identity") == session_owner
        and isinstance(until := entry.get("until"), int)
        and created_at <= until
        for entry in entries
    )
