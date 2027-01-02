"""Request schemas for the Omni Agents orchestration HTTP routes."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import HTTPException
from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from omnigent.db.omni_agents_models import OMNI_GROUP_KEY_MAX_CHARS
from omnigent.omni_agents.models import (
    SUBTASK_STEP_KEY_MAX_CHARS,
    ExecutionMode,
    HandoffState,
    SubtaskRole,
    SubtaskStep,
    TaskFormFactor,
    TaskLifecycleState,
    TaskPriority,
    TaskSourceKind,
)
from omnigent.omni_agents.store import MAX_CHILD_TASKS
from omnigent.util.uuid import parse_uuid

__all__ = [
    "AnswerNeedsYouRequest",
    "BulkUnblockRequest",
    "CreateHandoffRequest",
    "CreateTaskRequest",
    "DispatchPlainRequest",
    "Id",
    "SubtaskStepRequest",
    "TransitionHandoffRequest",
    "TransitionTaskRequest",
]


def _require_uuid(value: str) -> str:
    parsed = parse_uuid(value)
    if parsed is None:
        raise ValueError("must be a 32-character hex id")
    return parsed


# Every orchestration id is stored as 16 bytes; reject anything else at the edge.
Id = Annotated[str, AfterValidator(_require_uuid)]


class SubtaskStepRequest(BaseModel):
    """How a child sub-task fits into its parent; required with ``parent_task_id``."""

    model_config = ConfigDict(extra="forbid")

    step_key: str = Field(
        min_length=1,
        max_length=SUBTASK_STEP_KEY_MAX_CHARS,
        pattern=r"^[a-z0-9_-]+$",
        description=(
            "Short identifier for this step, unique among the parent's steps, "
            "e.g. 'backup_tables'. Lowercase letters, digits, '_' and '-'."
        ),
    )
    role: SubtaskRole = Field(
        default=SubtaskRole.DISTINCT_STEP,
        description=(
            "'distinct_step' for one of several concrete steps of the parent; "
            "'delegated_owner' to hand the parent's work to a different agent_id."
        ),
    )
    planned_step_count: int = Field(
        default=2,
        ge=1,
        le=MAX_CHILD_TASKS,
        description=(
            "How many steps the parent is split into in total. A parent's first "
            "'distinct_step' needs at least 2; a single step is the parent itself."
        ),
    )

    def to_step(self) -> SubtaskStep:
        return SubtaskStep(
            step_key=self.step_key, role=self.role, planned_step_count=self.planned_step_count
        )


class CreateTaskRequest(BaseModel):
    agent_id: Id
    project_id: Id
    title: str = Field(min_length=1)
    description: str | None = Field(default=None, max_length=16_000)
    ticket_id: Id | None = None
    parent_task_id: Id | None = None
    step: SubtaskStepRequest | None = Field(
        default=None,
        description="Structure of a child sub-task; required when parent_task_id is set.",
    )
    goal_id: Id | None = None
    priority: TaskPriority = TaskPriority.NORMAL
    form_factor: TaskFormFactor = TaskFormFactor.TASK
    execution_mode: ExecutionMode = ExecutionMode.DIRECT_WORKER
    change_summary: str = ""
    source_kind: TaskSourceKind | None = None
    source_url: str | None = None
    requester_session_id: Id | None = None


class TransitionTaskRequest(BaseModel):
    # Worker and host bindings are set only by dispatch, which checks session ownership;
    # naming them here is an error rather than a silently dropped field.
    model_config = ConfigDict(extra="forbid")

    state: TaskLifecycleState
    change_summary: str
    result_summary: str | None = None
    blocker_group_key: str | None = Field(default=None, max_length=OMNI_GROUP_KEY_MAX_CHARS)


class DispatchPlainRequest(BaseModel):
    worker_session_id: Id | None = None
    host_id: Id | None = None


class CreateHandoffRequest(BaseModel):
    target_agent_id: Id
    target_ticket_id: Id | None = None


class TransitionHandoffRequest(BaseModel):
    state: HandoffState
    result_summary: str | None = None


class AnswerNeedsYouRequest(BaseModel):
    answer: dict[str, Any] | None = None
    text: str | None = None

    def normalized(self) -> dict[str, Any]:
        """The answer as a dict; plain ``text`` becomes ``{"text": ...}``."""
        if self.answer is not None:
            return self.answer
        if self.text is not None:
            return {"text": self.text}
        raise HTTPException(status_code=422, detail="answer or text is required")


class BulkUnblockRequest(BaseModel):
    group_key: str = Field(min_length=1, max_length=OMNI_GROUP_KEY_MAX_CHARS)
