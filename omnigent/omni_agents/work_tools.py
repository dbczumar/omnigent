"""MCP tool provider exposing ``sys_goal_*`` and ``sys_task_*`` to Omni Agent sessions.

Adapts :class:`~omnigent.omni_agents.goal_tools.GoalToolSet` and the Omni Agents
orchestration store/state machine to :class:`~omnigent.factory.runtime.FactoryToolProvider`
so live Omni Agent chats can create, list, and update Goals and Tasks directly —
automatically recording the originating chat session and source route on every task.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import uuid
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any, Protocol

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from omnigent.db.db_models import current_workspace_id
from omnigent.entities import Conversation
from omnigent.errors import OmnigentError
from omnigent.factory.notifications import tool_turn
from omnigent.omni_agents.delete_confirmations import (
    DeleteTarget,
    confirmation_card,
    pending_result,
    request_delete_confirmation,
)
from omnigent.omni_agents.goal_tools import (
    GoalNotFoundError,
    GoalPermissionError,
    GoalStoreProtocol,
    GoalToolSet,
)
from omnigent.omni_agents.models import (
    ExecutionMode,
    TaskFormFactor,
    TaskLifecycle,
    TaskLifecycleState,
    TaskPriority,
    TaskSourceKind,
)
from omnigent.omni_agents.state_machine import TaskStateMachine
from omnigent.omni_agents.store import SqlAlchemyOmniOrchestrationStore
from omnigent.planes.api import TurnDeliveryRequest
from omnigent.server.auth import LEVEL_EDIT, LEVEL_MANAGE, LEVEL_OWNER, RESERVED_USER_LOCAL
from omnigent.stores.conversation_store import PROJECT_IDENTITY_LABEL_KEY
from omnigent.util.uuid import parse_uuid

if TYPE_CHECKING:
    from omnigent.omni_agents.goal_routes import GoalAccessResolver

__all__ = [
    "GOAL_TOOL_NAMES",
    "PROJECT_TOOL_NAMES",
    "SPECIALIST_TOOL_NAMES",
    "TASK_TOOL_NAMES",
    "OmniWorkTools",
]

GOAL_TOOL_NAMES: frozenset[str] = frozenset(
    {"sys_goal_list", "sys_goal_create", "sys_goal_update", "sys_goal_delete"}
)
GOAL_WRITE_TOOL_NAMES: frozenset[str] = frozenset(
    {"sys_goal_create", "sys_goal_update", "sys_goal_delete"}
)
TASK_TOOL_NAMES: frozenset[str] = frozenset(
    {"sys_task_list", "sys_task_create", "sys_task_update"}
)
TASK_WRITE_TOOL_NAMES: frozenset[str] = frozenset({"sys_task_create", "sys_task_update"})
SPECIALIST_TOOL_NAMES: frozenset[str] = frozenset(
    {"sys_specialist_list", "sys_specialist_create", "sys_specialist_delegate"}
)
PROJECT_TOOL_NAMES: frozenset[str] = frozenset({"sys_project_create"})

_NO_AGENT = "This session does not belong to an Omni Agent."


class WorkSessionContexts(Protocol):
    """Minimal session-context interface shared with :class:`_FactoryAgentSessions`."""

    def agent(self, conversation: Conversation) -> tuple[str, bool, str | None] | None: ...

    def level(self, agent_id: str, person: str | None) -> int | None: ...


class OmniTaskListInput(BaseModel):
    """Input schema for ``sys_task_list``."""

    model_config = ConfigDict(extra="forbid")

    goal_id: str | None = Field(default=None, max_length=64)
    state: TaskLifecycleState | None = None
    query: str | None = Field(default=None, max_length=200)
    limit: int = Field(default=20, ge=1, le=50)


class OmniTaskCreateInput(BaseModel):
    """Input schema for ``sys_task_create``."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(..., min_length=1, max_length=200)
    goal_id: str | None = Field(
        default=None,
        max_length=64,
        description=(
            "Goal id this task advances. Pass for all ongoing, recurring, or multi-step work "
            "(check sys_goal_list or create a goal with sys_goal_create first); omit only for "
            "isolated one-off asks."
        ),
    )
    change_summary: str = Field(
        default="",
        max_length=500,
        description="Concise initial status or investigation summary.",
    )
    priority: TaskPriority = TaskPriority.NORMAL
    form_factor: TaskFormFactor = TaskFormFactor.TASK
    source_kind: TaskSourceKind = TaskSourceKind.USER
    source_url: str | None = Field(
        default=None,
        max_length=500,
        description="Optional source URL; defaults to the originating chat exchange.",
    )


class OmniTaskUpdateInput(BaseModel):
    """Input schema for ``sys_task_update``."""

    model_config = ConfigDict(extra="forbid")

    task_id: str = Field(..., min_length=1, max_length=64)
    state: TaskLifecycleState | None = None
    change_summary: str | None = Field(default=None, min_length=1, max_length=500)
    result_summary: str | None = Field(default=None, max_length=2000)
    goal_id: str | None = Field(
        default=None,
        max_length=64,
        description="Link this task to a Goal id.",
    )


class OmniSpecialistListInput(BaseModel):
    """Input schema for ``sys_specialist_list``."""

    model_config = ConfigDict(extra="forbid")


class OmniSpecialistCreateInput(BaseModel):
    """Input schema for ``sys_specialist_create``."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(
        ...,
        min_length=1,
        max_length=120,
        description="Clear user-facing sidebar name for the specialist Omni Agent.",
    )
    domain: str = Field(
        ...,
        min_length=1,
        max_length=200,
        description="Distinct recurring domain this specialist owns.",
    )
    description: str = Field(
        default="",
        max_length=500,
        description="Short summary of the specialist's recurring responsibilities.",
    )
    instructions: str = Field(
        default="",
        max_length=2000,
        description="Optional standing instructions for the specialist Omni Agent.",
    )
    initial_goal_title: str | None = Field(
        default=None,
        max_length=200,
        description="Optional initial outcome Goal title to create on the new specialist.",
    )
    initial_goal_success_criteria: str | None = Field(
        default=None,
        max_length=500,
        description="Optional success criteria for initial_goal_title.",
    )


class OmniSpecialistDelegateInput(BaseModel):
    """Input schema for ``sys_specialist_delegate``."""

    model_config = ConfigDict(extra="forbid")

    specialist_id: str = Field(
        ...,
        min_length=32,
        max_length=64,
        description=(
            "Target specialist Omni Agent id (from sys_specialist_list or sys_specialist_create)."
        ),
    )
    request: str = Field(
        ...,
        min_length=1,
        max_length=4000,
        description=(
            "Self-contained instructions and context for the specialist Omni Agent to execute "
            "immediately."
        ),
    )
    title: str | None = Field(
        default=None,
        max_length=200,
        description=(
            "Optional concise task title to track on the specialist's Goals & Tasks panel."
        ),
    )
    goal_id: str | None = Field(
        default=None,
        max_length=64,
        description="Optional Goal id belonging to the target specialist to link the task to.",
    )
    priority: TaskPriority = Field(
        default=TaskPriority.NORMAL,
        description="Urgency for the delegated work (normal, high, urgent).",
    )


class OmniProjectCreateInput(BaseModel):
    """Input schema for ``sys_project_create``."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(
        ...,
        min_length=1,
        max_length=120,
        description="Clear user-facing Project name shown under Projects in the sidebar.",
    )
    description: str = Field(
        default="",
        max_length=500,
        description="Concise summary of the multi-workstream feature or initiative.",
    )
    goal_id: str | None = Field(
        default=None,
        max_length=64,
        description="Optional existing Goal id this Project serves.",
    )
    goal_title: str | None = Field(
        default=None,
        max_length=200,
        description="Optional outcome Goal title to create if goal_id is not supplied.",
    )
    initial_tasks: list[str] = Field(
        ...,
        min_length=1,
        max_length=10,
        description=(
            "Concrete planned workstream tasks (at least 1; never create an empty Project)."
        ),
    )


_PROJECT_TOOL_SPECS: tuple[tuple[str, str, type[BaseModel]], ...] = (
    (
        "sys_project_create",
        "Create a separate first-class Project (visible under Projects in the sidebar) for "
        "large multi-workstream feature work or longer-horizon initiatives, seeded with "
        "planned workstream tasks and an outcome Goal.",
        OmniProjectCreateInput,
    ),
)


_SPECIALIST_TOOL_SPECS: tuple[tuple[str, str, type[BaseModel]], ...] = (
    (
        "sys_specialist_list",
        "List existing user-facing Omni Agents in the Agents sidebar so you can check for "
        "duplicates before creating a new specialist.",
        OmniSpecialistListInput,
    ),
    (
        "sys_specialist_create",
        "Create a persistent, user-facing specialist Omni Agent in the Agents sidebar to own "
        "a distinct recurring domain (2-primitive specialization; never create hidden internal "
        "roles). Optionally seeds its initial outcome Goal.",
        OmniSpecialistCreateInput,
    ),
)


_SPECIALIST_DELEGATE_SPEC: tuple[str, str, type[BaseModel]] = (
    "sys_specialist_delegate",
    "Delegate work directly to an existing specialist Omni Agent and immediately wake/start "
    "its live thread on an online host so it begins executing without asking the user to open "
    "the specialist's chat.",
    OmniSpecialistDelegateInput,
)


_TASK_TOOL_SPECS: tuple[tuple[str, str, type[BaseModel]], ...] = (
    (
        "sys_task_list",
        "List tasks in this Omni Agent's Goals & Tasks panel, optionally filtered by goal_id "
        "or state.",
        OmniTaskListInput,
    ),
    (
        "sys_task_create",
        "Create an actionable Task in this Omni Agent's Goals & Tasks panel. Always pass "
        "goal_id for ongoing, recurring, or multi-step work (check sys_goal_list first and "
        "create an outcome goal with sys_goal_create if none covers it); omit goal_id only for "
        "true one-off asks.",
        OmniTaskCreateInput,
    ),
    (
        "sys_task_update",
        "Update the lifecycle state, progress summary, or goal_id link of a Task owned by this "
        "Omni Agent.",
        OmniTaskUpdateInput,
    ),
)


def _ok(payload: dict[str, Any]) -> dict[str, Any]:
    return {"result": {"output": json.dumps(payload, default=str)}, "isError": False}


def _err(message: str) -> dict[str, Any]:
    return {"result": {"output": message}, "isError": True}


def _serialize_task(task: TaskLifecycle) -> dict[str, Any]:
    data = dataclasses.asdict(task)
    data["lifecycle_state"] = task.state.value
    data["chat_url"] = f"/c/{task.requester_session_id}" if task.requester_session_id else None
    return data


def _chat_source_url(conversation: Conversation) -> str | None:
    if not conversation.id:
        return None
    return f"/c/{conversation.id}"


class OmniWorkTools:
    """FactoryToolProvider serving ``sys_goal_*`` and ``sys_task_*`` to Omni Agent sessions."""

    def __init__(
        self,
        *,
        goal_store: GoalStoreProtocol | None = None,
        goal_access_resolver: GoalAccessResolver | None = None,
        orchestration_store: SqlAlchemyOmniOrchestrationStore | None = None,
        state_machine: TaskStateMachine | None = None,
        agent_service: Any | None = None,
        agent_threads: Any | None = None,
        conversation_store: Any | None = None,
        permission_store: Any | None = None,
        host_registry: Any | None = None,
        host_store: Any | None = None,
        turn_delivery: Any | None = None,
        project_store: Any | None = None,
        announce_projects_changed: Callable[[str | None], None] | None = None,
        session_owner: Callable[[Conversation], str | None] | None = None,
        sessions: WorkSessionContexts | None = None,
    ) -> None:
        self._goal_store = goal_store
        self._goal_tools = (
            GoalToolSet(goal_store, access_resolver=goal_access_resolver)
            if goal_store is not None
            else None
        )
        self._store = orchestration_store
        self._state_machine = state_machine
        self._agent_service = agent_service
        self._agent_threads = agent_threads
        self._conversation_store = conversation_store
        self._permission_store = permission_store
        self._host_registry = host_registry
        self._host_store = host_store
        self._turn_delivery = turn_delivery
        self._project_store = project_store
        self._announce_projects_changed = announce_projects_changed
        self._session_owner = session_owner
        self._sessions = sessions
        self._schemas = self._build_schemas()
        self._names = frozenset(tool["name"] for tool in self._schemas)

    def _build_schemas(self) -> list[dict[str, Any]]:
        schemas: list[dict[str, Any]] = []
        if self._goal_tools is not None:
            for spec in self._goal_tools.tool_definitions():
                schemas.append(
                    {
                        "name": spec["name"],
                        "description": spec["description"],
                        "inputSchema": spec["input_schema"],
                    }
                )
        if self._store is not None and self._state_machine is not None:
            for name, description, model in _TASK_TOOL_SPECS:
                schemas.append(
                    {
                        "name": name,
                        "description": description,
                        "inputSchema": model.model_json_schema(),
                    }
                )
        if self._agent_service is not None:
            for name, description, model in _SPECIALIST_TOOL_SPECS:
                schemas.append(
                    {
                        "name": name,
                        "description": description,
                        "inputSchema": model.model_json_schema(),
                    }
                )
            if (
                self._agent_threads is not None
                and self._conversation_store is not None
                and self._turn_delivery is not None
            ):
                d_name, d_desc, d_model = _SPECIALIST_DELEGATE_SPEC
                schemas.append(
                    {
                        "name": d_name,
                        "description": d_desc,
                        "inputSchema": d_model.model_json_schema(),
                    }
                )
        if (
            self._project_store is not None
            and self._store is not None
            and self._state_machine is not None
        ):
            for name, description, model in _PROJECT_TOOL_SPECS:
                schemas.append(
                    {
                        "name": name,
                        "description": description,
                        "inputSchema": model.model_json_schema(),
                    }
                )
        return schemas

    def applies(self, conversation: Conversation) -> bool:
        """Advertise work tools only in sessions that belong to an active Omni Agent."""
        if not self._schemas:
            return False
        if self._sessions is not None:
            return self._sessions.agent(conversation) is not None
        return bool(conversation.project_id)

    def tools(self) -> list[dict[str, Any]]:
        """Return MCP ``tools/list`` schemas for the registered goal and task tools."""
        return list(self._schemas)

    async def call(
        self,
        conversation: Conversation,
        name: str,
        arguments: dict[str, Any],
        actor: dict[str, str] | None = None,
        *,
        request: Any = None,
    ) -> dict[str, Any]:
        """Dispatch an ``sys_goal_*`` or ``sys_task_*`` call for *conversation*."""
        del request
        if name not in self._names:
            return _err(f"Unknown Omni work tool {name!r}")
        if not conversation.project_id:
            return _err(_NO_AGENT)
        try:
            if name == "sys_specialist_delegate":
                return await self._call_specialist_delegate(conversation, arguments or {}, actor)
            return await asyncio.to_thread(
                self._dispatch_sync,
                conversation,
                name,
                arguments or {},
                actor,
            )
        except (GoalPermissionError, GoalNotFoundError, ValidationError, ValueError) as exc:
            return _err(str(exc))
        except KeyError as exc:
            return _err(f"Task not found: {exc.args[0] if exc.args else ''}")
        except OmnigentError as exc:
            return _err(exc.message)

    def _dispatch_sync(
        self,
        conversation: Conversation,
        name: str,
        arguments: Mapping[str, Any],
        actor: dict[str, str] | None,
    ) -> dict[str, Any]:
        if self._sessions is not None:
            placed = self._sessions.agent(conversation)
            if placed is None:
                return _err(_NO_AGENT)
            agent_id, _is_role, _person = placed
        else:
            agent_id = conversation.project_id
            if agent_id is None:
                return _err(_NO_AGENT)

        turn = tool_turn((actor or {}).get("run_as") or None, actor)
        conv_owner = self._session_owner(conversation) if self._session_owner is not None else None
        caller_user_id = turn.user_id or conv_owner or getattr(conversation, "user_id", None)
        is_role_side_chat = bool(
            conversation.parent_conversation_id
            and (conversation.labels or {}).get(PROJECT_IDENTITY_LABEL_KEY)
        )

        if name in GOAL_TOOL_NAMES:
            if self._goal_tools is None:
                return _err("Goal tools are not enabled on this server.")
            if name in GOAL_WRITE_TOOL_NAMES:
                if is_role_side_chat:
                    raise GoalPermissionError("A role's side chat cannot modify Goals.")
                if turn.level_cap is not None and turn.level_cap < LEVEL_MANAGE:
                    raise GoalPermissionError(
                        "This session's authority cap does not allow modifying Goals."
                    )
            can_manage = not is_role_side_chat and (
                turn.level_cap is None or turn.level_cap >= LEVEL_MANAGE
            )
            if name == "sys_goal_delete":
                return _ok(
                    self._ask_goal_delete(
                        conversation,
                        arguments,
                        agent_id=agent_id,
                        caller_user_id=caller_user_id,
                        can_manage=can_manage,
                    )
                )
            result = self._goal_tools.call(
                name,
                arguments,
                caller_user_id=caller_user_id,
                current_agent_id=agent_id,
                can_manage_agent=can_manage,
            )
            return _ok(result)

        if name in SPECIALIST_TOOL_NAMES:
            if self._agent_service is None:
                return _err("Specialist tools are not enabled on this server.")
            if name == "sys_specialist_list":
                OmniSpecialistListInput.model_validate(arguments)
                records = self._agent_service.list_agents(caller_user_id)
                specialists = []
                for r in records:
                    d = r.to_dict()
                    specialists.append(
                        {
                            "id": d["id"],
                            "name": d["name"],
                            "description": d.get("description", ""),
                            "parent_id": d.get("parent_id"),
                            "created_by": d.get("created_by"),
                        }
                    )
                return _ok({"specialists": specialists})
            if name == "sys_specialist_create":
                if is_role_side_chat:
                    raise ValueError("A role's side chat cannot create specialist Omni Agents.")
                if turn.level_cap is not None and turn.level_cap < LEVEL_MANAGE:
                    raise ValueError(
                        "This session's authority cap does not allow creating specialist agents."
                    )
                inp = OmniSpecialistCreateInput.model_validate(arguments)
                spec_name = inp.name.strip()
                spec_domain = inp.domain.strip()
                if not spec_name or not spec_domain:
                    raise ValueError("name and domain must be non-empty.")
                spec_desc = inp.description.strip() or spec_domain
                created = self._agent_service.create_agent(
                    caller_user_id,
                    name=spec_name,
                    description=spec_desc,
                    instructions=inp.instructions.strip() or None,
                    created_by=agent_id,
                )
                created_dict = created.to_dict()
                payload: dict[str, Any] = {
                    "specialist": {
                        "id": created_dict["id"],
                        "name": created_dict["name"],
                        "domain": spec_domain,
                        "description": spec_desc,
                        "parent_id": agent_id,
                        "sidebar_visible": True,
                    }
                }
                if inp.initial_goal_title and inp.initial_goal_title.strip() and self._goal_store:
                    goal = self._goal_store.create_goal(
                        title=inp.initial_goal_title.strip(),
                        description=(inp.initial_goal_success_criteria or "").strip() or None,
                        agent_id=created_dict["id"],
                        owner_user_id=caller_user_id,
                        created_by="agent",
                    )
                    payload["initial_goal"] = {"id": goal.id, "title": goal.title}
                return _ok(payload)

        if name in PROJECT_TOOL_NAMES:
            if self._project_store is None or self._store is None or self._state_machine is None:
                return _err("Project creation tools are not enabled on this server.")
            if is_role_side_chat:
                raise ValueError("A role's side chat cannot create Projects.")
            if turn.level_cap is not None and turn.level_cap < LEVEL_MANAGE:
                raise ValueError("This session's authority cap does not allow creating Projects.")
            inp = OmniProjectCreateInput.model_validate(arguments)
            proj_name = inp.name.strip()
            cleaned_tasks = [t.strip() for t in inp.initial_tasks if t.strip()]
            if not proj_name:
                raise ValueError("Project name must be non-empty.")
            if not cleaned_tasks:
                raise ValueError("Provide at least one concrete task in initial_tasks.")
            resolved_goal_id = self._parse_optional_id(inp.goal_id, "goal_id")
            created_goal: dict[str, str] | None = None
            if resolved_goal_id is not None:
                assert inp.goal_id is not None
                self._validate_goal_link(inp.goal_id, resolved_goal_id, agent_id, caller_user_id)
            elif inp.goal_title and inp.goal_title.strip() and self._goal_store is not None:
                goal = self._goal_store.create_goal(
                    title=inp.goal_title.strip(),
                    description=inp.description.strip() or None,
                    agent_id=agent_id,
                    owner_user_id=caller_user_id,
                    created_by="agent",
                )
                resolved_goal_id = goal.id
                created_goal = {"id": goal.id, "title": goal.title}
            proj_id = uuid.uuid4().hex
            proj_config: dict[str, Any] = {
                "created_by_agent_id": agent_id,
            }
            if inp.description.strip():
                proj_config["description"] = inp.description.strip()
            created_proj = self._project_store.create(
                proj_id,
                proj_name,
                user_id=caller_user_id,
                config=proj_config,
            )
            if self._announce_projects_changed is not None:
                self._announce_projects_changed(caller_user_id)
            owner = caller_user_id or "local"
            requester_session = (
                conversation.id
                if (conv_owner is None or caller_user_id is None or conv_owner == caller_user_id)
                else None
            )
            source_url = _chat_source_url(conversation) if requester_session else None
            created_tasks = []
            for task_title in cleaned_tasks:
                task = self._state_machine.create_task(
                    owner_user_id=owner,
                    agent_id=agent_id,
                    project_id=created_proj.id,
                    title=task_title,
                    goal_id=resolved_goal_id,
                    change_summary=f"Planned workstream for project {proj_name}",
                    form_factor=TaskFormFactor.PROJECT,
                    source_kind=TaskSourceKind.USER,
                    source_url=source_url,
                    requester_session_id=requester_session,
                )
                created_tasks.append(_serialize_task(task))
            payload = {
                "project": {
                    "id": created_proj.id,
                    "name": created_proj.name,
                    "description": inp.description.strip(),
                    "sidebar_visible": True,
                },
                "tasks": created_tasks,
            }
            if created_goal is not None:
                payload["goal"] = created_goal
            return _ok(payload)

        if name in TASK_WRITE_TOOL_NAMES:
            if is_role_side_chat:
                raise ValueError("A role's side chat cannot create or modify Tasks.")
            if turn.level_cap is not None and turn.level_cap < LEVEL_EDIT:
                raise ValueError(
                    "This session's authority cap does not allow creating or modifying Tasks."
                )

        return self._dispatch_task_tool(
            conversation,
            name,
            arguments,
            caller_user_id=caller_user_id,
            session_owner_id=conv_owner,
            agent_id=agent_id,
        )

    def _ask_goal_delete(
        self,
        conversation: Conversation,
        arguments: Mapping[str, Any],
        *,
        agent_id: str,
        caller_user_id: str | None,
        can_manage: bool,
    ) -> dict[str, Any]:
        """Record the person's confirmation for a goal deletion and return at once."""
        assert self._goal_tools is not None
        goal_id, goal = self._goal_tools.authorize_delete(
            arguments,
            caller_user_id=caller_user_id,
            current_agent_id=agent_id,
            can_manage_agent=can_manage,
        )
        if self._store is None:
            raise ValueError(
                "Nothing was deleted: deleting a Goal needs the person's confirmation, which "
                "this server can't record."
            )
        title = str(getattr(goal, "title", None) or goal_id)
        confirmation = request_delete_confirmation(
            self._store,
            owner=caller_user_id or RESERVED_USER_LOCAL,
            target=DeleteTarget.GOAL,
            target_id=goal_id,
            name=title,
            agent_id=agent_id,
            session_id=conversation.id,
        )
        return pending_result(
            confirmation_id=confirmation.id,
            target=DeleteTarget.GOAL,
            target_id=goal_id,
            name=title,
            card=confirmation_card(confirmation),
            reply=f"I've asked you to confirm deleting the goal “{title}”; it stays until you do.",
        )

    def _dispatch_task_tool(
        self,
        conversation: Conversation,
        name: str,
        arguments: Mapping[str, Any],
        *,
        caller_user_id: str | None,
        session_owner_id: str | None,
        agent_id: str,
    ) -> dict[str, Any]:
        if self._store is None or self._state_machine is None:
            return _err("Task tools are not enabled on this server.")
        owner = caller_user_id or "local"

        if name == "sys_task_list":
            inp = OmniTaskListInput.model_validate(arguments)
            goal_id = self._parse_optional_id(inp.goal_id, "goal_id")
            page = self._store.list_tasks(
                owner_user_id=owner,
                agent_id=agent_id,
                goal_id=goal_id,
                states=[inp.state] if inp.state is not None else None,
                query=inp.query,
                limit=inp.limit,
            )
            return _ok({"tasks": [_serialize_task(t) for t in page.tasks]})

        if name == "sys_task_create":
            inp = OmniTaskCreateInput.model_validate(arguments)
            goal_id = self._parse_optional_id(inp.goal_id, "goal_id")
            if goal_id is not None:
                self._validate_goal_link(inp.goal_id or goal_id, goal_id, agent_id, caller_user_id)

            # Only bind the conversation as requester_session_id / chat source when the
            # task owner actually owns this session; never attach another user's session.
            owns_session = session_owner_id is None or session_owner_id == owner
            requester_session_id = (
                parse_uuid(conversation.id) if (owns_session and conversation.id) else None
            )
            default_source_url = _chat_source_url(conversation) if owns_session else None
            source_url = (inp.source_url or "").strip() or default_source_url
            task = self._state_machine.create_task(
                owner_user_id=owner,
                agent_id=agent_id,
                project_id=agent_id,
                title=inp.title.strip(),
                change_summary=inp.change_summary.strip() or "Started in chat",
                goal_id=goal_id,
                priority=inp.priority,
                form_factor=inp.form_factor,
                execution_mode=ExecutionMode.DIRECT_WORKER,
                source_kind=inp.source_kind,
                source_url=source_url,
                requester_session_id=requester_session_id,
            )
            payload: dict[str, Any] = {"task": _serialize_task(task)}
            if goal_id is None:
                payload.update(self._unmapped_goal_hint(agent_id))
            return _ok(payload)

        if name == "sys_task_update":
            inp = OmniTaskUpdateInput.model_validate(arguments)
            task_id = self._parse_optional_id(inp.task_id, "task_id")
            assert task_id is not None
            if inp.state is None and inp.goal_id is None:
                raise ValueError("Provide at least one of state or goal_id.")
            if inp.state is not None and not (inp.change_summary or "").strip():
                raise ValueError("change_summary is required when updating state.")
            existing = self._store.get_task(task_id)
            if (
                existing is None
                or existing.owner_user_id != owner
                or existing.agent_id != agent_id
            ):
                raise ValueError(f"Task not found: {inp.task_id}")
            updated_task = existing
            if inp.goal_id is not None:
                goal_id = self._parse_optional_id(inp.goal_id, "goal_id")
                assert goal_id is not None
                self._validate_goal_link(inp.goal_id, goal_id, agent_id, caller_user_id)
                updated_task = self._state_machine.set_task_goal(task_id, goal_id)
            if inp.state is not None:
                assert inp.change_summary is not None
                updated_task, _card = self._state_machine.transition_task(
                    task_id,
                    inp.state,
                    change_summary=inp.change_summary.strip(),
                    result_summary=inp.result_summary,
                )
            return _ok({"task": _serialize_task(updated_task)})

        return _err(f"Unknown Omni work tool {name!r}")

    def _validate_goal_link(
        self, raw_goal_id: str, goal_id: str, agent_id: str, caller_user_id: str | None
    ) -> None:
        if self._goal_store is None:
            return
        goal = self._goal_store.get_goal(goal_id)
        if goal is None:
            raise ValueError(f"Goal not found: {raw_goal_id}")
        goal_agent = getattr(goal, "agent_id", None)
        goal_owner = getattr(goal, "owner_user_id", None)
        if goal_agent is not None and goal_agent != agent_id:
            raise ValueError("Task cannot link to a Goal belonging to another agent.")
        if goal_agent is None and caller_user_id is not None and goal_owner != caller_user_id:
            raise ValueError("Task cannot link to another user's personal Goal.")

    def _unmapped_goal_hint(self, agent_id: str) -> dict[str, Any]:
        if self._goal_store is None:
            return {}
        list_page = getattr(self._goal_store, "list_agent_goals_page", None)
        active: list[dict[str, str]] = []
        if callable(list_page):
            page = list_page(agent_id, status="active", limit=5)
            active = [
                {"id": g.id, "title": g.title}
                for g in getattr(page, "goals", ())
                if getattr(g, "id", None) and getattr(g, "title", None)
            ]
        if active:
            return {
                "active_goals": active,
                "goal_hint": (
                    "Task has no goal_id. If this advances an active goal above, link it with "
                    "sys_task_update(task_id=..., goal_id=...); otherwise create a goal with "
                    "sys_goal_create for ongoing/recurring work."
                ),
            }
        return {
            "goal_hint": (
                "Task has no goal_id and this agent has no active goals. For ongoing, "
                "recurring, or multi-step work, create an outcome goal with sys_goal_create "
                "and link tasks with sys_task_update(task_id=..., goal_id=...)."
            ),
        }

    @staticmethod
    def _parse_optional_id(raw: str | None, field: str) -> str | None:
        if raw is None:
            return None
        parsed = parse_uuid(raw)
        if parsed is None:
            raise ValueError(f"Invalid {field}: must be a 32-character hex id")
        return parsed

    def _is_host_online(self, host_id: str | None) -> bool:
        if not host_id:
            return False
        if self._host_registry is None and self._host_store is None:
            return True
        if self._host_registry is not None and self._host_registry.get(host_id) is not None:
            return True
        if self._host_store is not None:
            return bool(self._host_store.is_online(host_id))
        return False

    def _pick_online_host(
        self, conversation: Conversation, user_id: str | None
    ) -> tuple[str | None, str | None]:
        """Choose an online ``(host_id, workspace)``, preferring the caller's live host."""
        if conversation.host_id and self._is_host_online(conversation.host_id):
            return conversation.host_id, conversation.workspace
        if self._host_store is not None and user_id:
            hosts = self._host_store.list_hosts(user_id)
            candidate_ids = [
                hid
                for host in hosts
                if isinstance((hid := getattr(host, "id", None)), str) and hid
            ]
            if not candidate_ids:
                return None, None
            online_ids = self._host_store.online_host_ids(candidate_ids)
            for host in hosts:
                hid = getattr(host, "id", None)
                if not isinstance(hid, str) or not hid:
                    continue
                if hid in online_ids or (
                    self._host_registry is not None and self._host_registry.get(hid) is not None
                ):
                    ws = (
                        getattr(host, "default_workspace", None)
                        or getattr(host, "workspace", None)
                        or conversation.workspace
                    )
                    return hid, ws
        return None, None

    def _prepare_specialist_delegation(
        self,
        conversation: Conversation,
        arguments: Mapping[str, Any],
        actor: dict[str, str] | None,
    ) -> tuple[dict[str, Any], str, TurnDeliveryRequest]:
        """Validate auth, ensure an online specialist thread, and build delivery request."""
        if (
            self._agent_service is None
            or self._agent_threads is None
            or self._conversation_store is None
            or self._turn_delivery is None
        ):
            raise ValueError("Specialist delegation is not enabled on this server.")

        if self._sessions is not None:
            placed = self._sessions.agent(conversation)
            if placed is None:
                raise ValueError(_NO_AGENT)
            caller_agent_id, _is_role, _person = placed
        else:
            caller_agent_id = conversation.project_id
            if caller_agent_id is None:
                raise ValueError(_NO_AGENT)

        turn = tool_turn((actor or {}).get("run_as") or None, actor)
        conv_owner = self._session_owner(conversation) if self._session_owner is not None else None
        caller_user_id = turn.user_id or conv_owner or getattr(conversation, "user_id", None)
        is_role_side_chat = bool(
            conversation.parent_conversation_id
            and (conversation.labels or {}).get(PROJECT_IDENTITY_LABEL_KEY)
        )
        if is_role_side_chat:
            raise ValueError("A role's side chat cannot delegate to specialist Omni Agents.")
        if turn.level_cap is not None and turn.level_cap < LEVEL_EDIT:
            raise ValueError(
                "This session's authority cap does not allow delegating to specialist agents."
            )

        inp = OmniSpecialistDelegateInput.model_validate(arguments)
        specialist_id = self._parse_optional_id(inp.specialist_id, "specialist_id")
        assert specialist_id is not None
        if specialist_id == caller_agent_id:
            raise ValueError(
                "Cannot delegate to yourself; handle this directly or choose another specialist."
            )

        specialist = self._agent_service.get_agent(specialist_id, caller_user_id)
        if specialist is None:
            raise ValueError(f"Specialist not found or not accessible: {inp.specialist_id}")
        spec_dict = specialist.to_dict()
        spec_name = str(spec_dict.get("name") or "Specialist")
        owner = caller_user_id or "local"

        # Validate goal link before creating or modifying any specialist thread.
        goal_id = self._parse_optional_id(inp.goal_id, "goal_id")
        if goal_id is not None:
            self._validate_goal_link(
                inp.goal_id or goal_id, goal_id, specialist_id, caller_user_id
            )

        # Reuse an existing live thread whose host is online; otherwise start & claim one.
        thread_created = False
        thread_id = self._agent_threads.get_thread(specialist_id, owner)
        chosen_host_id: str | None = None
        if thread_id is not None:
            existing_conv = self._conversation_store.get_conversation(thread_id)
            if (
                existing_conv is not None
                and not existing_conv.archived
                and existing_conv.host_id
                and self._is_host_online(existing_conv.host_id)
            ):
                chosen_host_id = existing_conv.host_id
            else:
                if existing_conv is not None and not existing_conv.archived:
                    self._agent_threads.archive_thread(specialist_id, owner)
                thread_id = None

        if thread_id is None:
            chosen_host_id, chosen_workspace = self._pick_online_host(conversation, caller_user_id)
            if not chosen_host_id:
                raise ValueError("No online host is available to start this specialist.")
            target_harness_agent_id = spec_dict.get("chat_agent_id") or conversation.agent_id
            if not target_harness_agent_id:
                raise ValueError("Cannot determine harness agent for the specialist thread.")
            if self._permission_store is not None and caller_user_id:
                self._permission_store.ensure_user(caller_user_id)
            created_conv = self._conversation_store.create_conversation(
                title=spec_name,
                agent_id=target_harness_agent_id,
                project_id=specialist_id,
                host_id=chosen_host_id,
                workspace=chosen_workspace,
                git_branch=conversation.git_branch,
                harness_override=(
                    spec_dict.get("worker_harness") or conversation.harness_override
                ),
                model_override=spec_dict.get("model") or conversation.model_override,
                reasoning_effort=spec_dict.get("effort") or conversation.reasoning_effort,
            )
            if self._permission_store is not None and caller_user_id:
                try:
                    self._permission_store.grant(caller_user_id, created_conv.id, LEVEL_OWNER)
                except Exception:
                    self._conversation_store.update_conversation(created_conv.id, archived=True)
                    raise
            thread_id, claimed = self._agent_threads.claim_thread(
                specialist_id, owner, created_conv.id
            )
            thread_created = claimed

        created_task_payload: dict[str, Any] | None = None
        if inp.title and inp.title.strip() and self._state_machine is not None:
            owns_session = conv_owner is None or conv_owner == owner
            requester_session_id = (
                parse_uuid(conversation.id) if (owns_session and conversation.id) else None
            )
            source_url = _chat_source_url(conversation) if owns_session else None
            task = self._state_machine.create_task(
                owner_user_id=owner,
                agent_id=specialist_id,
                project_id=specialist_id,
                title=inp.title.strip(),
                change_summary="Delegated from coordinating Omni Agent",
                goal_id=goal_id,
                priority=inp.priority,
                form_factor=TaskFormFactor.TASK,
                execution_mode=ExecutionMode.DIRECT_WORKER,
                source_kind=TaskSourceKind.USER,
                source_url=source_url,
                requester_session_id=requester_session_id,
            )
            created_task_payload = _serialize_task(task)

        caller_record = self._agent_service.get_agent(caller_agent_id, caller_user_id)
        caller_name = (
            str(caller_record.to_dict().get("name"))
            if caller_record is not None
            else "Coordinating Omni Agent"
        )
        prompt_lines = [
            f"Delegated work from {caller_name}:",
            "",
            inp.request.strip(),
        ]
        if created_task_payload is not None:
            prompt_lines.append("")
            prompt_lines.append(
                f"Tracked task: {created_task_payload['title']} (id: {created_task_payload['id']})"
            )
        prompt_lines.append("")
        prompt_lines.append(
            "Start executing immediately and report progress and results directly."
        )

        delivery_req = TurnDeliveryRequest(
            workspace_id=current_workspace_id(),
            project_id=specialist_id,
            stable_id=uuid.uuid4().hex,
            text="\n".join(prompt_lines),
            user_id=caller_user_id,
            automatic="specialist_delegate",
            level_cap=turn.level_cap,
        )
        receipt: dict[str, Any] = {
            "delegated": True,
            "specialist": {"id": specialist_id, "name": spec_name},
            "thread_id": thread_id,
            "thread_created": thread_created,
            "host_id": chosen_host_id,
        }
        if created_task_payload is not None:
            receipt["task"] = created_task_payload
        return receipt, thread_id, delivery_req

    async def _call_specialist_delegate(
        self,
        conversation: Conversation,
        arguments: Mapping[str, Any],
        actor: dict[str, str] | None,
    ) -> dict[str, Any]:
        receipt, thread_id, delivery_req = await asyncio.to_thread(
            self._prepare_specialist_delegation,
            conversation,
            arguments,
            actor,
        )
        assert self._turn_delivery is not None
        delivered = await self._turn_delivery.deliver(thread_id, delivery_req)
        if delivered is False:
            return _err("Could not deliver delegated work to the specialist's session.")
        receipt["delivery_status"] = "delivering" if delivered is True else "queued"
        return _ok(receipt)
