"""The Claude Code calls a person's chat with an Omni Agent makes without a prompt.

A front lead never blocks: work that needs someone's approval is handed off, so only
that task waits. Recording the hand-off, and reading the owner's work sources, are the
calls the chat has to make itself, so the server answers Claude Code's default permission
prompt for them. Role sessions and
their helpers keep their prompts for every tool, and Omnigent's policies still run on
the call itself.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from omnigent.mcp_selection import FACTORY_MCP_SERVICE
from omnigent.omni_agents.guidance import SOURCES_TOOL_NAME, TASK_TOOL_NAME
from omnigent.omni_agents.scope import agent_project_id, is_team_session

if TYPE_CHECKING:
    from omnigent.entities import Conversation
    from omnigent.factory.runtime import FactoryRuntime

_logger = logging.getLogger(__name__)

#: Claude Code's names for them: the Omnigent relay serves Factory tools under its service.
#: Checking the owner's sources only reads, so "anything on my plate?" never stops on it.
FRONT_LEAD_UNPROMPTED_CLAUDE_TOOLS = frozenset(
    {
        f"mcp__omnigent__{FACTORY_MCP_SERVICE}__{TASK_TOOL_NAME}",
        f"mcp__omnigent__{FACTORY_MCP_SERVICE}__{SOURCES_TOOL_NAME}",
    }
)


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
