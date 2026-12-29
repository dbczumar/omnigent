"""``omni_task_record``: an Omni Agent records a task on its board in one call.

:class:`OmniTaskTools` is a Factory tool provider, so the tool is served next to the
board tools on the same ``omnigent_factory`` MCP service and reaches native harnesses
over the same bridge. A task is an ordinary ticket on the agent's own board, labeled
``omni-task``, filed through Factory's ``ticket_create`` tool: the same authority,
audit and requester rules apply. The tool refuses outside an agent's project.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from omnigent.factory.tools import FactoryTools
from omnigent.inner._subprocess_lifecycle import to_thread_joined
from omnigent.omni_agents import agent_block
from omnigent.omni_agents.guidance import TASK_TOOL_NAME
from omnigent.omni_agents.notice import record_first_task_notice
from omnigent.omni_agents.scope import TASK_LABEL_KEY

if TYPE_CHECKING:
    from fastapi import Request

    from omnigent.entities import Conversation
    from omnigent.factory.runtime import FactoryRuntime

_DESCRIPTION_MAX_CHARS = 2800


class TaskRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(
        min_length=1,
        max_length=160,
        description="The task in the asker's own words, short enough for a title.",
    )
    details: str = Field(
        default="",
        max_length=_DESCRIPTION_MAX_CHARS,
        description="Anything more they said: context, constraints, answers to questions.",
    )


_SCHEMA = {
    "name": TASK_TOOL_NAME,
    "description": (
        "Record a task someone gave this Omni Agent, as one ticket on the agent's board. "
        "Returns the ticket's id, number and title, and `reply`: the one hand-off line to "
        "send back. On the person's first task, `notice` is the privacy note the chat "
        "already shows them. Only works in an Omni Agent's sessions."
    ),
    "inputSchema": TaskRecord.model_json_schema(),
}


def hand_off_line(reference: str, title: str) -> str:
    """The chat's whole reply once a task is recorded: its number, its title, where it goes on."""
    return f"Tracking {reference}: {title.rstrip('.')}. Progress is in the Tasks tab."


def _error(text: str) -> dict[str, Any]:
    return {"result": {"output": text}, "isError": True}


class OmniTaskTools:
    """Serves ``omni_task_record`` to Factory sessions; it works on agents' projects only.

    :param factory: The server's Factory runtime.
    :param board_tools: Factory's board tools, whose ``ticket_create`` files the task.
    """

    def __init__(self, factory: FactoryRuntime, board_tools: FactoryTools | None = None) -> None:
        self._factory = factory
        self._board_tools = board_tools or FactoryTools(factory)

    def tools(self) -> list[dict[str, Any]]:
        return [_SCHEMA]

    async def call(
        self,
        conversation: Conversation,
        name: str,
        arguments: dict[str, Any],
        actor: dict[str, str] | None,
        *,
        request: Request | None = None,
    ) -> dict[str, Any]:
        if name != TASK_TOOL_NAME:
            return _error(f"Unknown Omni tool {name!r}")
        try:
            record = TaskRecord.model_validate(arguments)
        except ValidationError as exc:
            return _error(f"Invalid arguments: {exc.errors(include_url=False)}")
        title = record.title.strip()
        if not title:
            return _error("title must not be blank")
        project_id = conversation.project_id
        project = (
            await to_thread_joined(self._factory.project, project_id, refresh_gate=False)
            if project_id
            else None
        )
        if project is None or agent_block(project.config) is None:
            return _error(f"{TASK_TOOL_NAME} only works in an Omni Agent's sessions")
        created = await self._board_tools.call(
            conversation,
            "ticket_create",
            {
                "title": title,
                "description": record.details.strip(),
                "labels": [{"key": TASK_LABEL_KEY, "value": ""}],
            },
            actor,
            request=request,
        )
        if created.get("isError"):
            return created
        output = created.get("result", {}).get("output")
        try:
            ticket = json.loads(output) if isinstance(output, str) else None
        except ValueError:
            ticket = None
        if not isinstance(ticket, dict) or "number" not in ticket:
            return created
        reference = f"T-{ticket['number']}"
        recorded_title = ticket.get("title", title)
        receipt = {
            "id": ticket.get("id"),
            "number": ticket["number"],
            "title": recorded_title,
            "reference": reference,
            "reply": hand_off_line(reference, recorded_title),
        }
        # The first task a person records tells them the agent's Managers can see it.
        notice = await to_thread_joined(
            record_first_task_notice, self._factory, conversation, receipt["id"]
        )
        if notice is not None:
            receipt["notice"] = notice
        return {"result": {"output": json.dumps(receipt)}, "isError": False}
