"""How Claude Code's permission prompts are answered in a person's chat with an Omni Agent.

A front lead never blocks: work that needs someone's approval is handed off, so only
that task waits. The calls its guidance has it make in the chat (recording a hand-off,
its own board and memory, its agents and automations, reading the owner's work sources)
get Claude Code's default permission prompt answered by the server. Any other call that
would prompt is refused at once with a line telling it to hand the work off. Read-only
Factory lookups run unprompted in every session. Role sessions and their helpers keep
their prompts, and Omnigent's policies still run on the call itself.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Literal

from omnigent.mcp_selection import FACTORY_MCP_SERVICE
from omnigent.omni_agents.guidance import (
    AGENT_CREATE_TOOL_NAME,
    AGENT_LIST_TOOL_NAME,
    BUDGET_TOOL_NAME,
    DESCRIBE_TOOL_NAME,
    HAND_OFF_LINK_TOOL_NAME,
    INTRODUCE_TOOL_NAME,
    MANDATE_TOOL_NAME,
    SCALE_UP_TOOL_NAME,
    SESSION_MESSAGE_TOOL_NAME,
    SOURCES_TOOL_NAME,
    TASK_TOOL_NAME,
)
from omnigent.omni_agents.preferences import SHARE_REVIEW_TOOL_NAME
from omnigent.omni_agents.project_leads import LEAD_MESSAGE_TOOL_NAME
from omnigent.omni_agents.scope import agent_project_id, is_team_session
from omnigent.omni_agents.skill_tools import DELETE_TOOL, LIST_TOOL, READ_TOOL, WRITE_TOOL

if TYPE_CHECKING:
    from omnigent.entities import Conversation
    from omnigent.factory.runtime import FactoryRuntime

_logger = logging.getLogger(__name__)

#: The Factory-served calls the front lead's guidance has it make in the chat: its own Omni
#: tools, and lookups and edits on its own board and memory. The Factory checks each
#: caller's access itself, so answering the prompt grants nothing the agent lacks.
FRONT_LEAD_FACTORY_TOOLS = frozenset(
    {
        TASK_TOOL_NAME,
        AGENT_CREATE_TOOL_NAME,
        AGENT_LIST_TOOL_NAME,
        MANDATE_TOOL_NAME,
        BUDGET_TOOL_NAME,
        SHARE_REVIEW_TOOL_NAME,
        SCALE_UP_TOOL_NAME,
        SOURCES_TOOL_NAME,
        INTRODUCE_TOOL_NAME,
        DESCRIBE_TOOL_NAME,
        HAND_OFF_LINK_TOOL_NAME,
        LEAD_MESSAGE_TOOL_NAME,
        LIST_TOOL,
        READ_TOOL,
        WRITE_TOOL,
        DELETE_TOOL,
        "ticket_create",
        "ticket_update",
        "ticket_comment",
        "project_ticket_file",
        "ticket_link_session",
        "ticket_unlink_session",
        "ticket_child_place",
        "ticket_child_remove",
        "identity_create",
        "identity_list",
        "identity_update",
        "link_save",
        "link_update",
        "memory_read",
        "memory_list",
        "memory_search",
        "memory_write",
        "memory_delete",
        "file_view",
        "file_comments",
        "artifact_list",
    }
)

#: Claude Code's names for them: the Omnigent relay serves Factory tools under its service.
#: The chat also replies to an agent session that handed it work.
FRONT_LEAD_UNPROMPTED_CLAUDE_TOOLS = frozenset(
    {f"mcp__omnigent__{FACTORY_MCP_SERVICE}__{name}" for name in FRONT_LEAD_FACTORY_TOOLS}
    | {f"mcp__omnigent__{SESSION_MESSAGE_TOOL_NAME}"}
)

#: Prompts a front lead keeps, because they are the person's own call in the chat: plan mode,
#: and a question the agent asks them, which parks as a card the person answers.
FRONT_LEAD_PROMPTED_CLAUDE_TOOLS = frozenset({"ExitPlanMode", "EnterPlanMode", "AskUserQuestion"})

#: Why any other call that would prompt was refused, as the agent reads it.
FRONT_LEAD_HAND_OFF_MESSAGE = (
    "Not run: this chat never waits on an approval prompt. Hand this work off as a task "
    f"with {TASK_TOOL_NAME}, where it can wait for approval, or ask the person in plain text "
    "and end your turn."
)


#: Factory lookups that only read what the caller may already see. They never prompt in any
#: session or mode: a read can't change anything, and a prompt on one stalls the whole turn.
READ_ONLY_FACTORY_TOOLS = frozenset(
    {
        AGENT_LIST_TOOL_NAME,
        "identity_list",
        "project_board_read",
        "project_get",
        "ticket_children",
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


def front_lead_prompt_answer(
    factory: FactoryRuntime, conversation: Conversation, tool_name: str
) -> Literal["allow", "deny"] | None:
    """The server's answer to Claude Code's prompt for *tool_name* in *conversation*.

    ``"allow"`` for a call a person's chat with an agent (or a helper it started) makes
    unprompted, ``"deny"`` for any other call there, and ``None`` outside such a chat,
    so the prompt shows. Fails closed: when the session can't be read, the prompt shows."""
    if tool_name in FRONT_LEAD_PROMPTED_CLAUDE_TOOLS:
        return None
    try:
        if agent_project_id(factory, conversation) is None:
            return None
        root_id = conversation.root_conversation_id or conversation.id
        # A helper whose root can't be read might be a worker's, so it keeps the prompt.
        if root_id != conversation.id and factory.session_conversation(root_id) is None:
            return None
        if is_team_session(factory, conversation):
            return None
    except Exception:
        # Any failure to read the session or project leaves Claude Code's prompt in place.
        _logger.warning("Couldn't tell whether %s is a front lead", conversation.id, exc_info=True)
        return None
    return "allow" if tool_name in FRONT_LEAD_UNPROMPTED_CLAUDE_TOOLS else "deny"
