"""An Omni Agent's own tools: record a task, make another agent, edit its mandate and
manage its budget.

:class:`OmniTaskTools` is a Factory tool provider, so its tools are served next to the
board tools on the same ``omnigent_factory`` MCP service and reach native harnesses
over the same bridge. Both refuse outside an agent's project.

- ``omni_task_record``: a task is an ordinary ticket on the agent's own board, labeled
  ``omni-task``, filed through Factory's ``ticket_create`` tool, so the same authority,
  audit and requester rules apply.
- ``omni_agent_create``: a new private agent for a different kind of work. It has the
  creating agent's owner and, copied once at creation, its Managers; it nests under its
  creator, is turned on, and lets its creator's board file work on it.
- ``omni_share_review_done``: records that the owner's chat showed its one-time review
  of a newly shared agent (see :mod:`omnigent.omni_agents.preferences`), so it stops.
- ``omni_mandate_edit``: changes one section or bullet of the agent's mandate (see
  :mod:`omnigent.omni_agents.mandate_edits`) and saves the result through Factory's
  ``mandate_propose`` tool, which on an agent's project writes it at once with the same
  access check, history and Undo as any other change the agent makes to its mandate.
- ``omni_agent_budget``: this month's spend, and setting or removing the monthly limit,
  for the agent's owner and Managers, the same people the Settings page lets do it.
"""

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from omnigent.errors import ErrorCode, OmnigentError
from omnigent.factory.project_settings import factory_settings, validate_mandate
from omnigent.factory.tools import FactoryTools
from omnigent.inner._subprocess_lifecycle import to_thread_joined
from omnigent.omni_agents import OMNI_AGENT_CONFIG_KEY, agent_block
from omnigent.omni_agents import spend as agent_spend
from omnigent.omni_agents.guidance import (
    AGENT_CREATE_TOOL_NAME,
    BUDGET_TOOL_NAME,
    MANDATE_TOOL_NAME,
    TASK_TOOL_NAME,
)
from omnigent.omni_agents.mandate_edits import (
    MANDATE_TARGET_TOKENS,
    MandateEdit,
    apply_mandate_edit,
    mandate_size,
    over_target_note,
)
from omnigent.omni_agents.memory import PREFERENCES_LEAF, SHARE_REVIEWED_FLAG
from omnigent.omni_agents.notice import record_first_task_notice
from omnigent.omni_agents.preferences import SHARE_REVIEW_TOOL_NAME, share_review_pending
from omnigent.omni_agents.scope import TASK_LABEL_KEY, front_lead_scope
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

_MANDATE_SCHEMA = {
    "name": MANDATE_TOOL_NAME,
    "description": (
        "Change one section (by its heading) or one bullet (by its text) of this Omni "
        "Agent's mandate, leaving the rest as it is. The mandate holds standing rules "
        f"only, in about {MANDATE_TARGET_TOKENS:,} tokens. Returns its new size, and a "
        "`note` when it's over that target, and `saved`: false when it was proposed for "
        "a person to accept instead. Managers see each change in the mandate's history "
        "and can undo it. Only works in an Omni Agent's sessions."
    ),
    "inputSchema": MandateEdit.model_json_schema(),
}


_SHARE_REVIEW_SCHEMA = {
    "name": SHARE_REVIEW_TOOL_NAME,
    "description": (
        "Record that you showed the owner the one-time review of this newly shared "
        "agent's mandate and preferences, so it isn't asked again. Only the owner's chat "
        "may call it, and only while that review is in its instructions."
    ),
    "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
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


class BudgetRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["show", "set", "remove"] = Field(
        default="show",
        description="`show` this month's spend, `set` the monthly limit, or `remove` it.",
    )
    limit_usd: float | None = Field(
        default=None,
        gt=0,
        le=1_000_000,
        description="The monthly limit in dollars, for `set`.",
    )


_BUDGET_SCHEMA = {
    "name": BUDGET_TOOL_NAME,
    "description": (
        "Show this Omni Agent's spend this month, or set or remove its monthly spend "
        "limit. Spend is approximate: every session on the agent's board, at known model "
        "prices. Returns `summary`, the one line to tell the person, plus the amounts in "
        "micro-dollars. Needs Manager access; only works in an Omni Agent's sessions."
    ),
    "inputSchema": BudgetRequest.model_json_schema(),
}

#: Pages of the creator's shares read when copying its Managers.
_MANAGER_PAGES = 10
_SHARE_PAGE = 100


def hand_off_line(reference: str, title: str) -> str:
    """The chat's whole reply once a task is recorded: its number, its title, where it goes on."""
    return f"Tracking {reference}: {title.rstrip('.')}. Progress is in the Tasks tab."


_MANDATE_WRITE_ATTEMPTS = 3
_STALE_BASE_MARKER = "changed since it was read"


def _is_stale_base(written: dict[str, Any]) -> bool:
    """Whether the write was refused because the mandate changed after it was read."""
    output = written.get("result", {}).get("output")
    return (
        bool(written.get("isError")) and isinstance(output, str) and _STALE_BASE_MARKER in output
    )


def _mandate_of(project: Any) -> str:
    mandate = factory_settings(project.config).get("mandate")
    return mandate if isinstance(mandate, str) else ""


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


#: Why an Editor's chat can't change the agent's rules, and what the agent does instead.
MANAGERS_ONLY_MANDATE = (
    "Refused: only this agent's Managers can change its rules (its mandate), and the "
    "person in this chat is {role}. Don't change the rule or work around it. Tell them "
    "which rule stands in the way and offer to ask one of the agent's Managers. If it's "
    "how they like things done for them, save it in their preferences instead: "
    f"`memory_write` at path `{PREFERENCES_LEAF}`."
)


def _mandate_refusal(
    factory: FactoryRuntime, conversation: Conversation, project: Project
) -> str | None:
    """Why *conversation* may not edit the agent's rules, or ``None`` when it may."""
    from omnigent.factory.access import LEVEL_NAMES
    from omnigent.omni_agents.automations import agent_level

    scope = front_lead_scope(factory, conversation)
    if scope is None:
        return None
    level = agent_level(factory, project, scope.person) if scope.person else None
    if level is not None and level >= LEVEL_MANAGE:
        return None
    role = {"Editor": "an Editor", "Viewer": "a Viewer"}.get(
        LEVEL_NAMES.get(level, "") if level is not None else "", "not a Manager"
    )
    return MANAGERS_ONLY_MANDATE.format(role=role)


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
        return [_SCHEMA, _CREATE_SCHEMA, _MANDATE_SCHEMA, _BUDGET_SCHEMA, _SHARE_REVIEW_SCHEMA]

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
        if name == MANDATE_TOOL_NAME:
            return await self._edit_mandate(conversation, arguments, actor, request=request)
        if name == BUDGET_TOOL_NAME:
            return await self._budget(conversation, arguments, actor, request)
        if name == SHARE_REVIEW_TOOL_NAME:
            return await to_thread_joined(self._share_reviewed, conversation, arguments)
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

    async def _budget(
        self,
        conversation: Conversation,
        arguments: dict[str, Any],
        actor: dict[str, str] | None,
        request: Request | None,
    ) -> dict[str, Any]:
        try:
            spec = BudgetRequest.model_validate(arguments)
        except ValidationError as exc:
            return _error(f"Invalid arguments: {exc.errors(include_url=False)}")
        if spec.action == "set" and spec.limit_usd is None:
            return _error("limit_usd is required to set the limit")
        owner = getattr(request.state, "factory_credential_owner", None) if request else None
        try:
            caller = await to_thread_joined(self._board_tools._caller, conversation, actor, owner)
        except OmnigentError as exc:
            return _error(exc.message)
        project = caller.project
        if agent_block(project.config) is None:
            return _error(f"{BUDGET_TOOL_NAME} only works in an Omni Agent's sessions")
        # Spend and the limit are for the agent's owner and Managers, as on its Settings page.
        if caller.level < LEVEL_MANAGE:
            return _error("The agent's budget needs Manager access to this agent")
        try:
            receipt = await to_thread_joined(self._budget_blocking, project, spec)
        except OmnigentError as exc:
            return _error(exc.message)
        return {"result": {"output": json.dumps(receipt)}, "isError": False}

    def _budget_blocking(self, project: Project, spec: BudgetRequest) -> dict[str, Any]:
        service = self._agent_service()
        agent = service.get(project.user_id, project.id)
        if agent is None:
            raise OmnigentError("This agent wasn't found", code=ErrorCode.NOT_FOUND)
        if spec.action != "show":
            limit = (
                None if spec.action == "remove" else round((spec.limit_usd or 0) * 100) * 10_000
            )
            updated = service.set_monthly_limit(project.user_id, project.id, limit)
            if updated is None:
                raise OmnigentError("This agent wasn't found", code=ErrorCode.NOT_FOUND)
            agent = updated
        view = agent_spend.agent_spend(self._factory, agent)
        return {
            "summary": agent_spend.spend_summary(view),
            "month": view["month"],
            "spent_micros": view["spent_micros"],
            "limit_micros": view["limit_micros"],
            "remaining_micros": view["remaining_micros"],
            "over_limit": view["over_limit"],
        }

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

    async def _edit_mandate(
        self,
        conversation: Conversation,
        arguments: dict[str, Any],
        actor: dict[str, str] | None,
        *,
        request: Request | None,
    ) -> dict[str, Any]:
        try:
            edit = MandateEdit.model_validate(arguments)
        except ValidationError as exc:
            return _error(f"Invalid arguments: {exc.errors(include_url=False)}")
        project_id = conversation.project_id
        if not project_id:
            return _error(f"{MANDATE_TOOL_NAME} only works in an Omni Agent's sessions")
        project = await to_thread_joined(self._factory.project, project_id, refresh_gate=False)
        if project is None or agent_block(project.config) is None:
            return _error(f"{MANDATE_TOOL_NAME} only works in an Omni Agent's sessions")
        # In a person's chat the agent's rules change only for its Managers. Role
        # sessions keep Factory's path, where a write below Manager is a proposal.
        refusal = await to_thread_joined(_mandate_refusal, self._factory, conversation, project)
        if refusal is not None:
            return _error(refusal)
        for _attempt in range(_MANDATE_WRITE_ATTEMPTS):
            current = _mandate_of(project)
            try:
                updated = apply_mandate_edit(current, edit)
            except OmnigentError as exc:
                return _error(f"Refused: {exc.message}")
            if not updated.strip():
                return _error(
                    "Refused: that edit would leave the mandate empty; a person clears it"
                )
            # Served by Factory's beta tools: the agent's own write, kept in the history.
            # The base text keeps it from reverting a person's edit or Undo since the read.
            written = await self._factory.call_tool(
                conversation,
                "mandate_propose",
                {"text": updated, "expected_mandate": current},
                actor,
                request=request,
            )
            if not _is_stale_base(written):
                break
            project = await to_thread_joined(self._factory.project, project_id, refresh_gate=False)
            if project is None:
                return _error(f"{MANDATE_TOOL_NAME} only works in an Omni Agent's sessions")
        if written.get("isError"):
            return written
        # Below Manager level, or for forwarded input, the write is a proposal a person
        # accepts, so whether it saved is read back rather than assumed.
        after = await to_thread_joined(self._factory.project, project_id, refresh_gate=False)
        size = mandate_size(updated)
        receipt: dict[str, Any] = {
            "result": written.get("result", {}).get("output"),
            "saved": after is not None and _mandate_of(after) == updated,
            "mandate_bytes": size.bytes,
            "estimated_tokens": size.estimated_tokens,
            "target_tokens": MANDATE_TARGET_TOKENS,
            "over_target": size.over_target,
        }
        if note := over_target_note(updated):
            receipt["note"] = note
        return {"result": {"output": json.dumps(receipt)}, "isError": False}

    def _share_reviewed(
        self, conversation: Conversation, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        if arguments:
            return _error(f"{SHARE_REVIEW_TOOL_NAME} takes no arguments")
        project_id = conversation.project_id
        project = self._factory.project(project_id, refresh_gate=False) if project_id else None
        if project is None or agent_block(project.config) is None:
            return _error(f"{SHARE_REVIEW_TOOL_NAME} only works in an Omni Agent's sessions")
        scope = front_lead_scope(self._factory, conversation)
        if scope is None or scope.person is None or scope.person != project.user_id:
            return _error("Refused: only the owner's chat records the share review")
        if not share_review_pending(self._factory, project):
            return _error("Refused: no share review is waiting")
        store = self._factory.project_store
        if store is None:
            return _error("This server has no projects, so no agents")
        # Reread after the share scan, so a config edit made meanwhile isn't undone.
        current = store.get(project.id, user_id=project.user_id)
        if current is None or agent_block(current.config) is None:
            return _error("Refused: the agent couldn't be updated")
        block = {**(agent_block(current.config) or {}), SHARE_REVIEWED_FLAG: True}
        updated = store.update(
            project.id,
            user_id=project.user_id,
            config={**current.config, OMNI_AGENT_CONFIG_KEY: block},
        )
        if updated is None:
            return _error("Refused: the agent couldn't be updated")
        return {
            "result": {"output": "Recorded. The share review won't be asked again."},
            "isError": False,
        }
