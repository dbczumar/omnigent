"""Typed agent tools and Pydantic input schemas for Omni Agent Goals."""

from __future__ import annotations

import inspect
from collections.abc import Mapping, Sequence
from dataclasses import asdict, is_dataclass
from datetime import UTC, datetime
from enum import Enum
from typing import TYPE_CHECKING, Any, Literal, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, field_validator

from omnigent.omni_agents.goals import (
    GOAL_DESCRIPTION_MAX_CHARS,
    GOAL_TITLE_MAX_CHARS,
    can_read_agent_goals,
    can_write_agent_goals,
)

if TYPE_CHECKING:
    from omnigent.omni_agents.goal_routes import GoalAccessResolver

GoalStatus = Literal["active", "achieved", "paused", "archived"]
GoalPriority = Literal["urgent", "high", "normal", "low"]

_TARGET_DATE_MAX_CHARS = 64


class GoalPermissionError(PermissionError):
    """Raised when a caller attempts an unauthorized Goal mutation."""


class GoalNotFoundError(LookupError):
    """Raised when a referenced Goal does not exist."""


@runtime_checkable
class GoalStoreProtocol(Protocol):
    """Duck-typed store contract satisfied by ``GoalStore`` and test doubles.

    Optional update fields default to "leave unchanged" for doubles and to
    ``_UNSET`` for the real store; callers must omit fields they do not change
    rather than passing ``None``, which clears ``description`` and ``target_date``
    on the real store.
    """

    def create_goal(
        self,
        *,
        title: str,
        description: str | None = None,
        agent_id: str | None = None,
        owner_user_id: str | None = None,
        priority: Any = "normal",
        target_date: Any = None,
        created_by: Any = "user",
    ) -> Any: ...

    def get_goal(self, goal_id: str) -> Any | None: ...

    def list_agent_goals(
        self,
        agent_id: str,
        *,
        status: Any = None,
        include_archived: bool = False,
    ) -> Sequence[Any]: ...

    def list_global_goals(
        self,
        *,
        user_id: str | None,
        accessible_agent_ids: Sequence[str] = (),
        status: Any = None,
        include_archived: bool = False,
    ) -> Sequence[Any]: ...

    def update_goal(
        self,
        goal_id: str,
        *,
        title: str | None = None,
        description: Any = None,
        status: Any = None,
        priority: Any = None,
        target_date: Any = None,
    ) -> Any: ...

    def delete_goal(self, goal_id: str) -> Any: ...


def _parse_target_date(value: Any) -> int | None:
    """Normalize an agent-supplied target date to epoch seconds, or ``None``."""
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError("target_date must be epoch seconds or an ISO-8601 date or datetime")
    if isinstance(value, int):
        if value < 0:
            raise ValueError("target_date epoch seconds must be non-negative")
        return value
    if not isinstance(value, str):
        raise ValueError("target_date must be epoch seconds or an ISO-8601 date or datetime")
    text = value.strip()
    if not text:
        return None
    if len(text) > _TARGET_DATE_MAX_CHARS:
        raise ValueError(f"target_date exceeds {_TARGET_DATE_MAX_CHARS} characters")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(
            f"target_date must be an ISO-8601 date (2027-03-01) or datetime, got {value!r}"
        ) from exc
    if parsed.tzinfo is None:
        # Date-only and naive values are interpreted as UTC so storage is deterministic.
        parsed = parsed.replace(tzinfo=UTC)
    return int(parsed.timestamp())


class GoalListInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    agent_id: str | None = Field(default=None, max_length=64)
    status: GoalStatus | None = None
    include_archived: bool = False
    include_personal: bool = True


class GoalCreateInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(..., min_length=1, max_length=GOAL_TITLE_MAX_CHARS)
    description: str | None = Field(default=None, max_length=GOAL_DESCRIPTION_MAX_CHARS)
    agent_id: str | None = Field(default=None, max_length=64)
    priority: GoalPriority = "normal"
    target_date: int | str | None = None

    @field_validator("target_date", mode="before")
    @classmethod
    def _normalize_target_date(cls, value: Any) -> int | None:
        return _parse_target_date(value)


class GoalUpdateInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    goal_id: str = Field(..., min_length=1, max_length=64)
    title: str | None = Field(default=None, min_length=1, max_length=GOAL_TITLE_MAX_CHARS)
    description: str | None = Field(default=None, max_length=GOAL_DESCRIPTION_MAX_CHARS)
    status: GoalStatus | None = None
    priority: GoalPriority | None = None
    target_date: int | str | None = None

    @field_validator("target_date", mode="before")
    @classmethod
    def _normalize_target_date(cls, value: Any) -> int | None:
        return _parse_target_date(value)


class GoalDeleteInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    goal_id: str = Field(..., min_length=1, max_length=64)


class GoalLinkFields(BaseModel):
    """Reusable ``goal_id`` mixin for ``sys_task_record`` and ``sys_task_scale_up``."""

    model_config = ConfigDict(extra="forbid")
    goal_id: str | None = Field(default=None, max_length=64)


def _read_attr(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, Mapping):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _serialize_value(value: Any) -> Any:
    return value.value if isinstance(value, Enum) else value


def _serialize_goal(goal: Any) -> dict[str, Any]:
    if isinstance(goal, BaseModel):
        return goal.model_dump(mode="json")
    if is_dataclass(goal) and not isinstance(goal, type):
        return {k: _serialize_value(v) for k, v in asdict(goal).items()}
    if isinstance(goal, Mapping):
        return {str(k): _serialize_value(v) for k, v in goal.items()}

    fields = (
        "id",
        "agent_id",
        "owner_user_id",
        "title",
        "description",
        "status",
        "priority",
        "target_date",
        "created_by",
        "created_at",
        "updated_at",
        "active_tasks",
        "done_tasks",
        "needs_you_count",
        "projects_count",
    )
    return {f: _serialize_value(getattr(goal, f)) for f in fields if hasattr(goal, f)}


def _extract_delete_counts(result: Any) -> tuple[int, int, int]:
    """Return ``(unlinked_tasks, unlinked_projects, unlinked_automations)``."""
    if isinstance(result, tuple) and len(result) == 2:
        return int(result[0] or 0), int(result[1] or 0), 0
    if isinstance(result, Mapping):
        return (
            int(result.get("unlinked_tasks", 0) or 0),
            int(result.get("unlinked_projects", 0) or 0),
            int(result.get("unlinked_automations", 0) or 0),
        )
    return (
        int(getattr(result, "unlinked_tasks", 0) or 0),
        int(getattr(result, "unlinked_projects", 0) or 0),
        int(getattr(result, "unlinked_automations", 0) or 0),
    )


def _merge_goals(agent_goals: Sequence[Any], personal_goals: Sequence[Any]) -> dict[str, Any]:
    merged: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for goal in (*agent_goals, *personal_goals):
        serialized = _serialize_goal(goal)
        goal_id = str(serialized.get("id", ""))
        if goal_id and goal_id in seen_ids:
            continue
        if goal_id:
            seen_ids.add(goal_id)
        merged.append(serialized)
    return {"goals": merged, "count": len(merged)}


def _create_kwargs(
    inp: GoalCreateInput,
    *,
    caller_user_id: str | None,
    target_agent_id: str | None,
) -> dict[str, Any]:
    return {
        "title": inp.title.strip(),
        "description": inp.description,
        "agent_id": target_agent_id,
        "owner_user_id": caller_user_id,
        "priority": inp.priority,
        "target_date": inp.target_date,
        "created_by": "agent",
    }


def _update_kwargs(inp: GoalUpdateInput) -> dict[str, Any]:
    """Return only the fields the caller sent, so omitted fields keep their stored value.

    ``GoalStore.update_goal`` treats an omitted ``description``/``target_date`` as
    unchanged but an explicit ``None`` as "clear", and doubles treat ``None`` as
    unchanged, so forwarding unsent fields as ``None`` would erase data.
    """
    values: dict[str, Any] = {
        "title": inp.title.strip() if inp.title is not None else None,
        "description": inp.description,
        "status": inp.status,
        "priority": inp.priority,
        "target_date": inp.target_date,
    }
    return {name: value for name, value in values.items() if name in inp.model_fields_set}


def _delete_response(goal_id: str, result: Any) -> dict[str, Any]:
    unlinked_tasks, unlinked_projects, unlinked_automations = _extract_delete_counts(result)
    return {
        "id": goal_id,
        "deleted": True,
        "unlinked_tasks": unlinked_tasks,
        "unlinked_projects": unlinked_projects,
        "unlinked_automations": unlinked_automations,
    }


async def _maybe_await(value: Any) -> Any:
    return await value if inspect.isawaitable(value) else value


class GoalToolSet:
    """Typed tool definitions and sync/async dispatch for ``sys_goal_*`` agent tools.

    Without ``access_resolver`` the toolset only reaches the session's own agent
    (``current_agent_id``). With it, every agent-scoped read and write is decided
    by the resolver for the calling user.

    ``call("sys_goal_delete")`` deletes at once. Agent sessions reach it only through
    :class:`~omnigent.omni_agents.work_tools.OmniWorkTools`, which asks the person first.
    """

    _TOOL_SPECS: tuple[tuple[str, str, type[BaseModel]], ...] = (
        (
            "sys_goal_list",
            "List active (or filtered) goals for the current agent and optional personal goals.",
            GoalListInput,
        ),
        (
            "sys_goal_create",
            "Create a persistent Goal for an agent or as a personal cross-agent goal.",
            GoalCreateInput,
        ),
        (
            "sys_goal_update",
            "Update a Goal's title, success criteria, status, priority, or target date.",
            GoalUpdateInput,
        ),
        (
            "sys_goal_delete",
            "Ask the person to confirm deleting a Goal; its tasks are kept and only unlinked. "
            "Never blocks and deletes nothing itself: it returns at once with status "
            "'pending_user_confirmation' while the person approves or keeps it from Needs you "
            "or the chat card, so finish the rest of the request in the same turn.",
            GoalDeleteInput,
        ),
    )

    def __init__(
        self,
        store: GoalStoreProtocol,
        *,
        access_resolver: GoalAccessResolver | None = None,
    ) -> None:
        self._store = store
        self._access_resolver = access_resolver

    def tool_definitions(self) -> list[dict[str, Any]]:
        """Return JSON-schema tool specifications for all ``sys_goal_*`` tools."""
        return [
            {
                "name": name,
                "description": description,
                "input_schema": model.model_json_schema(),
            }
            for name, description, model in self._TOOL_SPECS
        ]

    # -- authorization -----------------------------------------------------

    def _check_agent_read(
        self,
        agent_id: str,
        *,
        caller_user_id: str | None,
        current_agent_id: str | None,
    ) -> None:
        resolver = self._access_resolver
        if resolver is None:
            if agent_id != current_agent_id:
                raise GoalPermissionError("Goals for another agent are not accessible from here.")
            return
        access = resolver.resolve_agent(caller_user_id, agent_id)
        if access is None or not can_read_agent_goals(access):
            raise GoalPermissionError("You do not have permission to view goals for this agent.")

    def _check_agent_write(
        self,
        agent_id: str,
        *,
        caller_user_id: str | None,
        current_agent_id: str | None,
        can_manage_agent: bool,
    ) -> None:
        resolver = self._access_resolver
        if resolver is None:
            if agent_id != current_agent_id or not can_manage_agent:
                raise GoalPermissionError("Only a Manager may modify goals on this agent.")
            return
        access = resolver.resolve_agent(caller_user_id, agent_id)
        if access is None or not can_write_agent_goals(access):
            raise GoalPermissionError("Manager access is required to modify goals on this agent.")

    def _check_goal_mutation(
        self,
        existing: Any,
        *,
        caller_user_id: str | None,
        current_agent_id: str | None,
        can_manage_agent: bool,
    ) -> None:
        agent_id = _read_attr(existing, "agent_id")
        if agent_id is not None:
            self._check_agent_write(
                agent_id,
                caller_user_id=caller_user_id,
                current_agent_id=current_agent_id,
                can_manage_agent=can_manage_agent,
            )
            return
        owner_user_id = _read_attr(existing, "owner_user_id")
        if owner_user_id is None:
            # An ownerless personal goal is only reachable by unauthenticated callers.
            if caller_user_id is not None:
                raise GoalPermissionError("Cannot modify an unowned personal goal.")
            return
        if owner_user_id != caller_user_id:
            raise GoalPermissionError("Cannot modify another user's personal goal.")

    def _check_list_scope(
        self,
        inp: GoalListInput,
        *,
        caller_user_id: str | None,
        current_agent_id: str | None,
    ) -> tuple[str | None, list[str]]:
        """Return the agent to list and the agent ids whose goals a global listing may include."""
        if inp.agent_id is None:
            target = current_agent_id or None
            resolver = self._access_resolver
            if resolver is not None:
                accessible = [
                    access.agent_id for access in resolver.list_accessible_agents(caller_user_id)
                ]
            else:
                accessible = [current_agent_id] if current_agent_id else []
        else:
            target = inp.agent_id or None
            accessible = []
        if target is not None:
            self._check_agent_read(
                target, caller_user_id=caller_user_id, current_agent_id=current_agent_id
            )
        return target, accessible

    def _check_create_target(
        self,
        target_agent_id: str | None,
        *,
        caller_user_id: str | None,
        current_agent_id: str | None,
        can_manage_agent: bool,
    ) -> None:
        if target_agent_id is None:
            return  # personal goals belong to the caller
        self._check_agent_write(
            target_agent_id,
            caller_user_id=caller_user_id,
            current_agent_id=current_agent_id,
            can_manage_agent=can_manage_agent,
        )

    @staticmethod
    def _create_target(inp: GoalCreateInput, current_agent_id: str | None) -> str | None:
        if inp.agent_id is not None:
            return inp.agent_id.strip() or None
        return current_agent_id or None

    # -- dispatch ----------------------------------------------------------

    def call(
        self,
        name: str,
        arguments: Mapping[str, Any] | None,
        *,
        caller_user_id: str | None,
        current_agent_id: str | None,
        can_manage_agent: bool,
    ) -> dict[str, Any]:
        """Synchronously validate and dispatch an ``sys_goal_*`` tool call."""
        payload = dict(arguments or {})
        if name == "sys_goal_list":
            inp = GoalListInput.model_validate(payload)
            target, accessible = self._check_list_scope(
                inp, caller_user_id=caller_user_id, current_agent_id=current_agent_id
            )
            agent_goals = (
                self._store.list_agent_goals(
                    target, status=inp.status, include_archived=inp.include_archived
                )
                if target
                else ()
            )
            personal_goals: Sequence[Any] = ()
            if inp.include_personal or not target:
                global_goals = self._store.list_global_goals(
                    user_id=caller_user_id,
                    accessible_agent_ids=accessible,
                    status=inp.status,
                    include_archived=inp.include_archived,
                )
                # An explicit agent_id lists that agent's goals separately, so the global
                # result contributes only personal goals. Without one, the global result
                # already spans the accessible agents; duplicates are merged by id.
                personal_goals = (
                    [g for g in global_goals if _read_attr(g, "agent_id") is None]
                    if inp.agent_id is not None and target
                    else global_goals
                )
            return _merge_goals(agent_goals, personal_goals)

        if name == "sys_goal_create":
            inp = GoalCreateInput.model_validate(payload)
            target = self._create_target(inp, current_agent_id)
            self._check_create_target(
                target,
                caller_user_id=caller_user_id,
                current_agent_id=current_agent_id,
                can_manage_agent=can_manage_agent,
            )
            kwargs = _create_kwargs(inp, caller_user_id=caller_user_id, target_agent_id=target)
            return {"goal": _serialize_goal(self._store.create_goal(**kwargs))}

        if name == "sys_goal_update":
            inp = GoalUpdateInput.model_validate(payload)
            existing = self._store.get_goal(inp.goal_id)
            if existing is None:
                raise GoalNotFoundError(f"Goal not found: {inp.goal_id}")
            self._check_goal_mutation(
                existing,
                caller_user_id=caller_user_id,
                current_agent_id=current_agent_id,
                can_manage_agent=can_manage_agent,
            )
            updated = self._store.update_goal(inp.goal_id, **_update_kwargs(inp))
            return {"goal": _serialize_goal(updated)}

        if name == "sys_goal_delete":
            goal_id, _existing = self.authorize_delete(
                payload,
                caller_user_id=caller_user_id,
                current_agent_id=current_agent_id,
                can_manage_agent=can_manage_agent,
            )
            return _delete_response(goal_id, self._store.delete_goal(goal_id))

        raise ValueError(f"Unknown goal tool: {name!r}")

    def authorize_delete(
        self,
        arguments: Mapping[str, Any] | None,
        *,
        caller_user_id: str | None,
        current_agent_id: str | None,
        can_manage_agent: bool,
    ) -> tuple[str, Any]:
        """Check an ``sys_goal_delete`` call without deleting; ``(goal_id, goal)``.

        :raises GoalNotFoundError: The goal doesn't exist.
        :raises GoalPermissionError: The caller may not delete it.
        """
        inp = GoalDeleteInput.model_validate(dict(arguments or {}))
        existing = self._store.get_goal(inp.goal_id)
        if existing is None:
            raise GoalNotFoundError(f"Goal not found: {inp.goal_id}")
        self._check_goal_mutation(
            existing,
            caller_user_id=caller_user_id,
            current_agent_id=current_agent_id,
            can_manage_agent=can_manage_agent,
        )
        return inp.goal_id, existing

    async def acall(
        self,
        name: str,
        arguments: Mapping[str, Any] | None,
        *,
        caller_user_id: str | None,
        current_agent_id: str | None,
        can_manage_agent: bool,
    ) -> dict[str, Any]:
        """Asynchronously validate and dispatch an ``sys_goal_*`` tool call."""
        payload = dict(arguments or {})
        if name == "sys_goal_list":
            inp = GoalListInput.model_validate(payload)
            target, accessible = self._check_list_scope(
                inp, caller_user_id=caller_user_id, current_agent_id=current_agent_id
            )
            agent_goals: Sequence[Any] = (
                await _maybe_await(
                    self._store.list_agent_goals(
                        target, status=inp.status, include_archived=inp.include_archived
                    )
                )
                if target
                else ()
            )
            personal_goals: Sequence[Any] = ()
            if inp.include_personal or not target:
                global_goals = await _maybe_await(
                    self._store.list_global_goals(
                        user_id=caller_user_id,
                        accessible_agent_ids=accessible,
                        status=inp.status,
                        include_archived=inp.include_archived,
                    )
                )
                # An explicit agent_id lists that agent's goals separately, so the global
                # result contributes only personal goals. Without one, the global result
                # already spans the accessible agents; duplicates are merged by id.
                personal_goals = (
                    [g for g in global_goals if _read_attr(g, "agent_id") is None]
                    if inp.agent_id is not None and target
                    else global_goals
                )
            return _merge_goals(agent_goals, personal_goals)

        if name == "sys_goal_create":
            inp = GoalCreateInput.model_validate(payload)
            target = self._create_target(inp, current_agent_id)
            self._check_create_target(
                target,
                caller_user_id=caller_user_id,
                current_agent_id=current_agent_id,
                can_manage_agent=can_manage_agent,
            )
            kwargs = _create_kwargs(inp, caller_user_id=caller_user_id, target_agent_id=target)
            created = await _maybe_await(self._store.create_goal(**kwargs))
            return {"goal": _serialize_goal(created)}

        if name == "sys_goal_update":
            inp = GoalUpdateInput.model_validate(payload)
            existing = await _maybe_await(self._store.get_goal(inp.goal_id))
            if existing is None:
                raise GoalNotFoundError(f"Goal not found: {inp.goal_id}")
            self._check_goal_mutation(
                existing,
                caller_user_id=caller_user_id,
                current_agent_id=current_agent_id,
                can_manage_agent=can_manage_agent,
            )
            updated = await _maybe_await(
                self._store.update_goal(inp.goal_id, **_update_kwargs(inp))
            )
            return {"goal": _serialize_goal(updated)}

        if name == "sys_goal_delete":
            inp = GoalDeleteInput.model_validate(payload)
            existing = await _maybe_await(self._store.get_goal(inp.goal_id))
            if existing is None:
                raise GoalNotFoundError(f"Goal not found: {inp.goal_id}")
            self._check_goal_mutation(
                existing,
                caller_user_id=caller_user_id,
                current_agent_id=current_agent_id,
                can_manage_agent=can_manage_agent,
            )
            result = await _maybe_await(self._store.delete_goal(inp.goal_id))
            return _delete_response(inp.goal_id, result)

        raise ValueError(f"Unknown goal tool: {name!r}")


__all__ = [
    "GoalCreateInput",
    "GoalDeleteInput",
    "GoalLinkFields",
    "GoalListInput",
    "GoalNotFoundError",
    "GoalPermissionError",
    "GoalPriority",
    "GoalStatus",
    "GoalStoreProtocol",
    "GoalToolSet",
    "GoalUpdateInput",
]
