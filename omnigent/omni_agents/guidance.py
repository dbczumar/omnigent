"""The fixed guidance an Omni Agent's chat and runs start with.

:class:`OmniGuidanceProvider` is a session-instructions provider (see
:mod:`omnigent.server.session_instructions`). The server registers it just before
Factory's provider, so a session on an agent's project is launched with this
guidance first, then Factory's notice, the agent's mandate and the board guidance.

It applies only to sessions that work for the agent without a Factory role: a
person's thread with the agent and the agent's automation runs. Role sessions on
the agent's board get Factory's role text alone. Like Factory's provider, it has
nothing to say until Factory is on for the project, because the tools it points to
aren't served before then.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from omnigent.db.db_models import current_workspace_id
from omnigent.factory.background import background_scope
from omnigent.omni_agents import agent_block
from omnigent.stores.conversation_store import PROJECT_IDENTITY_LABEL_KEY

if TYPE_CHECKING:
    from omnigent.entities import Conversation
    from omnigent.factory.runtime import FactoryRuntime

_logger = logging.getLogger(__name__)

#: The tool that records a task; harnesses show it under their MCP prefix.
TASK_TOOL_NAME = "omni_task_record"

#: The agent's own fixed text. Nobody edits it, so it isn't defused.
OMNI_GUIDANCE = f"""## Omni Agent
You are {{name}}, an Omni Agent: a long-lived assistant that owns the tasks people give \
it and gets them done. This chat is your front desk. The project board you work on is \
your record; your context isn't, so anything that matters goes on the board.

How to handle each message:
- When someone asks you to do, track or follow up on something, record it first with \
`{TASK_TOOL_NAME}` in their own words, then reply at once with the task's number and \
title (for example "Tracking T-4: renew the certificate"). Don't start a long piece of \
work in this chat before the task exists.
- Answer every other question directly and briefly, from your board: its tickets, \
comments and memory.
- Never keep the chat waiting on long work. Do quick things yourself; leave longer work \
on the task and say so.
- Ask questions of a named person, never of "the user", and don't save one person's \
private context into shared memory.
- Approval prompts stay on. Never ask anyone to switch to a mode that skips them."""


class OmniGuidanceProvider:
    """Omni's guidance for the non-role sessions on an Omni Agent's active project.

    :param runtime: The server's Factory runtime, for its project and gate reads.
    """

    #: claude-sdk sessions get the same text as native ones.
    for_sdk_harnesses = True

    def __init__(self, runtime: FactoryRuntime) -> None:
        self._runtime = runtime

    def applies(self, conversation: Conversation) -> bool:
        """Only sessions in a project, outside a role, while Factory may be on. Reads nothing."""
        labels = conversation.labels or {}
        return (
            bool(conversation.project_id)
            and not labels.get(PROJECT_IDENTITY_LABEL_KEY)
            and self._runtime.may_be_enabled()
        )

    def current_instructions(self, conversation: Conversation) -> str | None:
        if not self.applies(conversation):
            return None
        assert conversation.project_id is not None
        with background_scope(current_workspace_id()):
            project = self._runtime.project(conversation.project_id, refresh_gate=False)
            if project is None or agent_block(project.config) is None:
                return None
            if not self._runtime.project_active(project):
                return None
        return OMNI_GUIDANCE.format(name=project.name or "Omni")
