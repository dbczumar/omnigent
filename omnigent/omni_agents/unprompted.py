"""How Claude Code's permission prompts are answered in a person's chat with an Omni Agent.

The calls its guidance has it make in the chat (recording a hand-off, its own board and
memory, its agents and automations, reading the owner's work sources) get Claude Code's
default permission prompt answered by the server. Every other call that would prompt
keeps the prompt, which shows in the chat as an approval card the person answers in place,
so an approved write runs. Read-only Factory lookups run unprompted in every session. Role
sessions and their helpers keep their prompts, and Omnigent's policies still run on the
call itself.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Literal

from omnigent.mcp_selection import FACTORY_MCP_SERVICE
from omnigent.omni_agents.guidance import (
    AGENT_CREATE_TOOL_NAME,
    AGENT_LIST_TOOL_NAME,
    AGENT_USE_TOOL_NAME,
    BUDGET_TOOL_NAME,
    DESCRIBE_TOOL_NAME,
    HAND_OFF_LINK_TOOL_NAME,
    INTRODUCE_TOOL_NAME,
    MANDATE_TOOL_NAME,
    PROGRESS_TOOL_NAME,
    SCALE_UP_TOOL_NAME,
    SESSION_MESSAGE_TOOL_NAME,
    SOURCES_TOOL_NAME,
    TASK_TOOL_NAME,
)
from omnigent.omni_agents.preferences import SHARE_REVIEW_TOOL_NAME
from omnigent.omni_agents.project_leads import LEAD_MESSAGE_TOOL_NAME
from omnigent.omni_agents.scope import agent_project_id, is_team_session
from omnigent.omni_agents.skill_tools import DELETE_TOOL, LIST_TOOL, READ_TOOL, WRITE_TOOL
from omnigent.stores.conversation_store import SCHEDULED_TASK_RUN_LABEL_KEY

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
        AGENT_USE_TOOL_NAME,
        MANDATE_TOOL_NAME,
        BUDGET_TOOL_NAME,
        SHARE_REVIEW_TOOL_NAME,
        SCALE_UP_TOOL_NAME,
        SOURCES_TOOL_NAME,
        INTRODUCE_TOOL_NAME,
        DESCRIBE_TOOL_NAME,
        HAND_OFF_LINK_TOOL_NAME,
        PROGRESS_TOOL_NAME,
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

#: Why a scheduled run's prompt is refused: nobody is there to answer a card, so the work
#: is handed off, where its approval waits under Waiting on you.
UNATTENDED_RUN_REFUSAL = (
    "Not run: this scheduled run has no one to answer an approval. Hand this work off as a "
    f"task with {TASK_TOOL_NAME}, where its approval waits under Waiting on you."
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

#: Factory lookups that only read what the caller may already see. They never prompt in any
#: session or mode: a read can't change anything, and a prompt on one stalls the whole turn.
READ_ONLY_FACTORY_TOOLS = frozenset(
    {
        AGENT_LIST_TOOL_NAME,
        "identity_list",
        "project_board_read",
        "project_get",
        "team_list",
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
    unprompted. A scheduled run of such a chat has nobody to answer a card, so any call it
    would prompt for is ``"deny"``. ``None`` leaves the prompt to show: every other call in
    a person's chat, and any session outside one. Fails closed, so the prompt shows."""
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
    if tool_name in FRONT_LEAD_UNPROMPTED_CLAUDE_TOOLS:
        return "allow"
    return "deny" if SCHEDULED_TASK_RUN_LABEL_KEY in conversation.labels else None
