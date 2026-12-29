"""An Omni Agent's own tools: record a task, and make another agent.

:class:`OmniTaskTools` is a Factory tool provider, so its tools are served next to the
board tools on the same ``omnigent_factory`` MCP service and reach native harnesses
over the same bridge. Both refuse outside an agent's project.

- ``omni_task_record``: a task is an ordinary ticket on the agent's own board, labeled
  ``omni-task``, filed through Factory's ``ticket_create`` tool, so the same authority,
  audit and requester rules apply.
- ``omni_agent_create``: a new private agent for a different kind of work. It has the
  creating agent's owner and, copied once at creation, its Managers; it nests under its
  creator, is turned on, and lets its creator's board file work on it.
"""

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from omnigent.errors import ErrorCode, OmnigentError
from omnigent.factory.project_settings import validate_mandate
from omnigent.factory.tools import FactoryTools
from omnigent.inner._subprocess_lifecycle import to_thread_joined
from omnigent.omni_agents import agent_block
from omnigent.omni_agents.guidance import AGENT_CREATE_TOOL_NAME, TASK_TOOL_NAME
from omnigent.omni_agents.notice import record_first_task_notice
from omnigent.omni_agents.scope import TASK_LABEL_KEY
from omnigent.server.auth import LEVEL_MANAGE

if TYPE_CHECKING:
    from fastapi import Request

    from omnigent.entities import Conversation, Project
    from omnigent.factory.runtime import FactoryRuntime
    from omnigent.server.omni_agents import OmniAgentService

_DESCRIPTION_MAX_CHARS = 2800

_logger = logging.getLogger(__name__)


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


class AgentCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(
        min_length=1,
        max_length=120,
        description='A short name for the kind of work, e.g. "Deploys".',
    )
    description: str = Field(
        default="",
        max_length=500,
        description="One line on what it's for.",
    )
    instructions: str = Field(
        default="",
        max_length=16_000,
        description="Its starting mandate: what it does, how, and what it never does.",
    )


_CREATE_SCHEMA = {
    "name": AGENT_CREATE_TOOL_NAME,
    "description": (
        "Make a new Omni Agent for a kind of work that needs its own process, instead of "
        "a second board. It's private: it gets this agent's owner and Managers, and nests "
        "under this agent. It's turned on and this agent's board may file tickets on it "
        "with project_ticket_file. Returns its id, name, managers and `announcement`: the "
        "one line to tell the person. Only works in an Omni Agent's sessions."
    ),
    "inputSchema": AgentCreate.model_json_schema(),
}

#: Pages of the creator's shares read when copying its Managers.
_MANAGER_PAGES = 10
_SHARE_PAGE = 100


def hand_off_line(reference: str, title: str) -> str:
    """The chat's whole reply once a task is recorded: its number, its title, where it goes on."""
    return f"Tracking {reference}: {title.rstrip('.')}. Progress is in the Tasks tab."


def _error(text: str) -> dict[str, Any]:
    return {"result": {"output": text}, "isError": True}


def _managers(factory: FactoryRuntime, project: Project) -> list[str]:
    """Who holds Manager on *project* through its shares; its owner holds none."""
    managers: list[str] = []
    after = None
    for _ in range(_MANAGER_PAGES):
        page = factory.project_grants(project, after=after, limit=_SHARE_PAGE)
        managers.extend(g.user_id for g in page.items if g.level == LEVEL_MANAGE)
        if page.next_cursor is None or page.next_cursor == after:
            return managers
        after = page.next_cursor
    raise OmnigentError("This agent has too many Managers to copy", code=ErrorCode.INVALID_INPUT)


class OmniTaskTools:
    """Serves an Omni Agent's own tools to Factory sessions, on agents' projects only.

    :param factory: The server's Factory runtime.
    :param board_tools: Factory's board tools, whose ``ticket_create`` files the task.
    :param agents: The agent service new agents are made with; the default uses
        *factory*'s project store.
    """

    def __init__(
        self,
        factory: FactoryRuntime,
        board_tools: FactoryTools | None = None,
        agents: OmniAgentService | None = None,
    ) -> None:
        self._factory = factory
        self._board_tools = board_tools or FactoryTools(factory)
        self._agents = agents

    def tools(self) -> list[dict[str, Any]]:
        return [_SCHEMA, _CREATE_SCHEMA]

    def _agent_service(self) -> OmniAgentService:
        if self._agents is None:
            from omnigent.server.omni_agents import OmniAgentService

            store = self._factory.project_store
            if store is None:
                raise OmnigentError(
                    "This server has no projects, so no agents", code=ErrorCode.NOT_FOUND
                )
            self._agents = OmniAgentService(store)
        return self._agents

    async def call(
        self,
        conversation: Conversation,
        name: str,
        arguments: dict[str, Any],
        actor: dict[str, str] | None,
        *,
        request: Request | None = None,
    ) -> dict[str, Any]:
        if name == AGENT_CREATE_TOOL_NAME:
            return await self._create_agent(conversation, arguments, actor, request)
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

    async def _create_agent(
        self,
        conversation: Conversation,
        arguments: dict[str, Any],
        actor: dict[str, str] | None,
        request: Request | None,
    ) -> dict[str, Any]:
        try:
            spec = AgentCreate.model_validate(arguments)
        except ValidationError as exc:
            return _error(f"Invalid arguments: {exc.errors(include_url=False)}")
        owner = getattr(request.state, "factory_credential_owner", None) if request else None
        try:
            caller = await to_thread_joined(self._board_tools._caller, conversation, actor, owner)
        except OmnigentError as exc:
            return _error(exc.message)
        creator = caller.project
        if agent_block(creator.config) is None:
            return _error(f"{AGENT_CREATE_TOOL_NAME} only works in an Omni Agent's sessions")
        # The new agent runs as the owner with a mandate the caller writes, which
        # is Manager-level on any agent; a capped turn's lowered level counts.
        if caller.level < LEVEL_MANAGE:
            return _error("Making an agent needs Manager access to this agent")
        try:
            receipt = await to_thread_joined(self._create_blocking, creator, spec)
        except OmnigentError as exc:
            return _error(exc.message)
        from omnigent.server.routes.sessions import announce_projects_changed

        announce_projects_changed(creator.user_id)
        return {"result": {"output": json.dumps(receipt)}, "isError": False}

    def _create_blocking(self, creator: Project, spec: AgentCreate) -> dict[str, Any]:
        """Make the agent as the creator's owner, copy its Managers and turn it on."""
        from omnigent.omni_agents.activation import ensure_agent_active
        from omnigent.server.omni_agents import creation_announcement

        factory = self._factory
        owner = creator.user_id
        service = self._agent_service()
        creating = service.get(owner, creator.id)
        if creating is None:
            raise OmnigentError("This agent wasn't found", code=ErrorCode.NOT_FOUND)
        managers = _managers(factory, creator)
        if spec.instructions.strip():
            validate_mandate(spec.instructions.strip())
        agent = service.create(
            owner,
            name=spec.name,
            description=spec.description,
            instructions=spec.instructions,
            created_by=creator.id,
        )
        project = agent.project
        try:
            for manager in managers:
                factory.grant_project(project, manager, LEVEL_MANAGE, actor=owner or "")
            active = ensure_agent_active(factory, project.id, owner)
            # Its creator hands it work by filing on its board, which needs this link.
            factory.settings.update(
                active.id,
                actor_user_id=owner,
                changes={"board_readers": [creator.id]},
            )
        except Exception:
            # A half-made agent would be unreachable by its creator, and a retry
            # would make a second one.
            try:
                factory.project_store.delete(project.id, user_id=owner)
            except Exception:
                _logger.exception("Couldn't remove half-made agent %s", project.id)
            raise
        return {
            "id": agent.id,
            "name": project.name,
            "owner": owner,
            "managers": managers,
            "parent_id": agent.parent_id,
            "announcement": creation_announcement(agent, creating),
        }
