"""The Claude Code calls a person's chat with an Omni Agent makes without a prompt.

A front lead never blocks: work that needs someone's approval is handed off, so only
that task waits. Recording the hand-off, and reading the owner's work sources, are the
calls the chat has to make itself, so the server answers Claude Code's default permission
prompt for them. Read-only Factory lookups run unprompted in every session. Role sessions
and their helpers keep their prompts for every other tool, and Omnigent's policies still
run on the call itself.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from omnigent.mcp_selection import FACTORY_MCP_SERVICE
from omnigent.omni_agents.guidance import (
    AGENT_LIST_TOOL_NAME,
    DESCRIBE_TOOL_NAME,
    INTRODUCE_TOOL_NAME,
    SOURCES_TOOL_NAME,
    TASK_TOOL_NAME,
)
from omnigent.omni_agents.scope import agent_project_id, is_team_session

if TYPE_CHECKING:
    from omnigent.entities import Conversation
    from omnigent.factory.runtime import FactoryRuntime

_logger = logging.getLogger(__name__)

#: Claude Code's names for them: the Omnigent relay serves Factory tools under its service.
#: Checking the owner's sources only reads, so "anything on my plate?" never stops on it. A
#: new agent names itself before its first reply, and the tools rename or re-describe only
#: this agent, so a standing job's description never stops on a prompt either.
FRONT_LEAD_UNPROMPTED_CLAUDE_TOOLS = frozenset(
    {
        f"mcp__omnigent__{FACTORY_MCP_SERVICE}__{TASK_TOOL_NAME}",
        f"mcp__omnigent__{FACTORY_MCP_SERVICE}__{SOURCES_TOOL_NAME}",
        f"mcp__omnigent__{FACTORY_MCP_SERVICE}__{INTRODUCE_TOOL_NAME}",
        f"mcp__omnigent__{FACTORY_MCP_SERVICE}__{DESCRIBE_TOOL_NAME}",
    }
)


#: Factory lookups that only read what the caller may already see. They never prompt in any
#: session or mode: a read can't change anything, and a prompt on one stalls the whole turn.
READ_ONLY_FACTORY_TOOLS = frozenset(
    {
        AGENT_LIST_TOOL_NAME,
        "project_board_read",
        "project_get",
        "ticket_events",
        "ticket_get",
        "ticket_list",
        "ticket_related",
        "ticket_search",
        "ticket_sessions",
        "ticket_summary",
    }
)
READ_ONLY_FACTORY_CLAUDE_TOOLS = frozenset(
    f"mcp__omnigent__{FACTORY_MCP_SERVICE}__{name}" for name in READ_ONLY_FACTORY_TOOLS
)


def is_read_only_factory_lookup(tool_name: str) -> bool:
    """Whether *tool_name* is Claude Code's name for a read-only Factory lookup."""
    return tool_name in READ_ONLY_FACTORY_CLAUDE_TOOLS


def front_lead_runs_unprompted(
    factory: FactoryRuntime, conversation: Conversation, tool_name: str
) -> bool:
    """Whether *conversation* is a person's chat with an agent (or a helper it started)
    and *tool_name* is one it calls without a prompt. Fails closed, so the prompt shows."""
    if tool_name not in FRONT_LEAD_UNPROMPTED_CLAUDE_TOOLS:
        return False
    try:
        if agent_project_id(factory, conversation) is None:
            return False
        root_id = conversation.root_conversation_id or conversation.id
        # A helper whose root can't be read might be a worker's, so it keeps the prompt.
        if root_id != conversation.id and factory.session_conversation(root_id) is None:
            return False
        return not is_team_session(factory, conversation)
    except Exception:
        # Any failure to read the session or project leaves Claude Code's prompt in place.
        _logger.warning("Couldn't tell whether %s is a front lead", conversation.id, exc_info=True)
        return False
