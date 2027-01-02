"""Two-primitive specialization for Omni Agents: ephemeral workers vs. sidebar specialists."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from enum import Enum
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from omnigent.db.db_models import SqlProject, current_workspace_id
from omnigent.util.uuid import nonsecret_uuid4_hex


class ExecutionPrimitive(str, Enum):
    """The only two permitted execution primitives — no hidden persistent internal roles."""

    EPHEMERAL_WORKER = "ephemeral_worker"
    SPECIALIST_AGENT = "specialist_agent"


class HiddenInternalRoleError(ValueError):
    """Raised when code attempts to create a hidden persistent internal board role."""


def validate_execution_primitive(
    *,
    persistent: bool,
    sidebar_visible: bool,
) -> ExecutionPrimitive:
    """Enforce the two-primitive invariant: zero hidden persistent internal roles."""
    if persistent and not sidebar_visible:
        raise HiddenInternalRoleError(
            "Hidden persistent internal board roles are not allowed; use an ephemeral worker "
            "(persistent=False, sidebar_visible=False) or a user-facing specialist Omni Agent "
            "(persistent=True, sidebar_visible=True)."
        )
    if persistent and sidebar_visible:
        return ExecutionPrimitive.SPECIALIST_AGENT
    if not persistent and not sidebar_visible:
        return ExecutionPrimitive.EPHEMERAL_WORKER
    raise ValueError(
        "Ephemeral workers cannot be sidebar-visible; set persistent=True for a specialist agent."
    )


@dataclass(frozen=True)
class EphemeralWorkerSpec:
    """Specification for an invisible single-task worker execution run."""

    task_id: str
    parent_agent_id: str
    brief: str
    goal_id: str | None = None
    sidebar_visible: Literal[False] = False
    persistent: Literal[False] = False

    def __post_init__(self) -> None:
        validate_execution_primitive(
            persistent=self.persistent,
            sidebar_visible=self.sidebar_visible,
        )
        if not self.task_id.strip():
            raise ValueError("task_id must be non-empty")
        if not self.parent_agent_id.strip():
            raise ValueError("parent_agent_id must be non-empty")
        if not self.brief.strip():
            raise ValueError("brief must be non-empty")


@dataclass(frozen=True)
class SpecialistAgentSpec:
    """Specification for a persistent, user-facing specialist Omni Agent."""

    name: str
    domain: str
    description: str
    owner_user_id: str | None
    created_by_agent_id: str | None = None
    initial_goals: tuple[str, ...] = ()
    sidebar_visible: Literal[True] = True
    persistent: Literal[True] = True

    def __post_init__(self) -> None:
        validate_execution_primitive(
            persistent=self.persistent,
            sidebar_visible=self.sidebar_visible,
        )
        if not self.name.strip():
            raise ValueError("name must be non-empty")
        if not self.domain.strip():
            raise ValueError("domain must be non-empty")


@dataclass(frozen=True)
class SpecialistRecord:
    """Persisted user-facing specialist Omni Agent record."""

    id: str
    name: str
    domain: str
    description: str
    owner_user_id: str | None
    created_by_agent_id: str | None
    sidebar_visible: bool = True
    created_at: int = 0


def _decode_omni_agent_config(raw_config: str | None) -> dict[str, Any] | None:
    if not raw_config:
        return None
    try:
        parsed = json.loads(raw_config)
    except ValueError:
        return None
    if not isinstance(parsed, dict):
        return None
    omni_agent = parsed.get("omni_agent")
    if not isinstance(omni_agent, dict):
        return None
    return omni_agent


def create_specialist_agent(
    session_maker: sessionmaker[Session],
    spec: SpecialistAgentSpec,
    *,
    goal_store: Any | None = None,
    project_store: Any = None,
) -> SpecialistRecord:
    """Create a real user-facing ``SqlProject`` specialist Omni Agent visible in the sidebar.

    With *project_store*, the row is written through ``ProjectStore.create`` so name
    uniqueness and the store's transaction rules apply. Without it, a raw session
    insert is used.
    """
    validate_execution_primitive(
        persistent=spec.persistent,
        sidebar_visible=spec.sidebar_visible,
    )

    agent_id = nonsecret_uuid4_hex()
    created_at = int(time.time())
    name = spec.name.strip()
    domain = spec.domain.strip()
    description = spec.description.strip()

    config_payload = {
        "omni_agent": {
            "kind": "specialist",
            "domain": domain,
            "description": description,
            "sidebar_visible": True,
            "created_by_agent_id": spec.created_by_agent_id,
            "archived": False,
        }
    }

    if project_store is not None:
        project = project_store.create(
            project_id=agent_id,
            name=name,
            user_id=spec.owner_user_id,
            config=config_payload,
        )
        created_at = int(project.created_at)
    else:
        with session_maker() as session:
            row = SqlProject(
                workspace_id=current_workspace_id(),
                id=agent_id,
                name=name,
                user_id=spec.owner_user_id,
                created_at=created_at,
                updated_at=None,
                config=json.dumps(config_payload, separators=(",", ":")),
            )
            session.add(row)
            session.commit()

    if goal_store is not None and spec.initial_goals:
        for goal_title in spec.initial_goals:
            cleaned = goal_title.strip()
            if cleaned:
                goal_store.create_goal(
                    title=cleaned,
                    agent_id=agent_id,
                    owner_user_id=spec.owner_user_id,
                    created_by="agent",
                )

    return SpecialistRecord(
        id=agent_id,
        name=name,
        domain=domain,
        description=description,
        owner_user_id=spec.owner_user_id,
        created_by_agent_id=spec.created_by_agent_id,
        sidebar_visible=True,
        created_at=created_at,
    )


def list_specialist_agents(
    session_maker: sessionmaker[Session],
    *,
    owner_user_id: str | None = None,
    include_archived: bool = False,
) -> list[SpecialistRecord]:
    """List sidebar-visible specialist Omni Agents stored in ``projects``."""
    stmt = (
        select(SqlProject)
        .where(SqlProject.workspace_id == current_workspace_id())
        .order_by(SqlProject.created_at, SqlProject.name, SqlProject.id)
    )
    if owner_user_id is not None:
        stmt = stmt.where(SqlProject.user_id == owner_user_id)

    records: list[SpecialistRecord] = []
    with session_maker() as session:
        for row in session.scalars(stmt):
            meta = _decode_omni_agent_config(row.config)
            if meta is None:
                continue
            if meta.get("kind") != "specialist" or meta.get("sidebar_visible") is not True:
                continue
            if not include_archived and bool(meta.get("archived")):
                continue
            records.append(
                SpecialistRecord(
                    id=row.id,
                    name=row.name,
                    domain=str(meta.get("domain", "")),
                    description=str(meta.get("description", "")),
                    owner_user_id=row.user_id,
                    created_by_agent_id=(
                        str(meta["created_by_agent_id"])
                        if meta.get("created_by_agent_id") is not None
                        else None
                    ),
                    sidebar_visible=True,
                    created_at=row.created_at,
                )
            )
    return records


def promote_legacy_role_to_specialist(
    session_maker: sessionmaker[Session],
    *,
    role_name: str,
    domain: str,
    description: str,
    owner_user_id: str | None,
    source_project_id: str | None = None,
    goal_store: Any | None = None,
    initial_goals: tuple[str, ...] = (),
) -> SpecialistRecord:
    """Promote a legacy internal board role into a sidebar-visible specialist Omni Agent."""
    spec = SpecialistAgentSpec(
        name=role_name,
        domain=domain,
        description=description,
        owner_user_id=owner_user_id,
        created_by_agent_id=source_project_id,
        initial_goals=initial_goals,
    )
    return create_specialist_agent(session_maker, spec, goal_store=goal_store)


__all__ = [
    "EphemeralWorkerSpec",
    "ExecutionPrimitive",
    "HiddenInternalRoleError",
    "SpecialistAgentSpec",
    "SpecialistRecord",
    "create_specialist_agent",
    "list_specialist_agents",
    "promote_legacy_role_to_specialist",
    "validate_execution_primitive",
]
