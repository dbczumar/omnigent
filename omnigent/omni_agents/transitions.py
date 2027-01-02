"""Typed form-factor transitions, deliverable curation, and sub-task validation."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Literal, NoReturn, Protocol
from uuid import uuid4

_INACTIVE_TASK_STATUSES = frozenset(
    {"done", "canceled", "scaled_up", "folded_inline", "folded_into_task"}
)


class FormFactor(str, Enum):
    INLINE = "inline"
    TASK = "task"
    PROJECT = "project"


class TransitionKind(str, Enum):
    INLINE_TO_TASK = "inline_to_task"
    TASK_TO_PROJECT = "task_to_project"
    PROJECT_TO_TASK = "project_to_task"
    TASK_TO_INLINE = "task_to_inline"


_TRANSITION_FORMS: dict[TransitionKind, tuple[FormFactor, FormFactor]] = {
    TransitionKind.INLINE_TO_TASK: (FormFactor.INLINE, FormFactor.TASK),
    TransitionKind.TASK_TO_PROJECT: (FormFactor.TASK, FormFactor.PROJECT),
    TransitionKind.PROJECT_TO_TASK: (FormFactor.PROJECT, FormFactor.TASK),
    TransitionKind.TASK_TO_INLINE: (FormFactor.TASK, FormFactor.INLINE),
}


class TaskSourceKind(str, Enum):
    SLACK = "slack"
    PAGERDUTY = "pagerduty"
    GITHUB_PR = "github_pr"
    EMAIL = "email"
    CALENDAR = "calendar"
    CHAT = "chat"
    WEB = "web"


@dataclass(frozen=True)
class TaskSourceAttribution:
    """Structured link back to the source that triggered a task."""

    kind: TaskSourceKind
    url: str | None
    label: str
    external_id: str | None = None

    def to_dict(self) -> dict[str, str | None]:
        return {
            "kind": self.kind.value,
            "url": self.url,
            "label": self.label,
            "external_id": self.external_id,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> TaskSourceAttribution:
        raw = data["kind"]
        kind = raw if isinstance(raw, TaskSourceKind) else TaskSourceKind(str(raw))
        url, ext = data.get("url"), data.get("external_id")
        return cls(
            kind=kind,
            url=str(url) if url is not None else None,
            label=str(data["label"]),
            external_id=str(ext) if ext is not None else None,
        )


class ArtifactKind(str, Enum):
    """Producer-declared classification of an artifact created by a task."""

    DELIVERABLE = "deliverable"
    SCRATCH = "scratch"


@dataclass(frozen=True)
class DeliverableItem:
    """An artifact produced by a task, tagged by its producer with ``artifact_kind``."""

    name: str
    path_or_url: str
    kind: Literal["file", "pr", "doc", "report", "export"]
    artifact_kind: ArtifactKind = ArtifactKind.DELIVERABLE


def curate_deliverables(items: Sequence[DeliverableItem]) -> list[DeliverableItem]:
    """Keep only producer-tagged ``ArtifactKind.DELIVERABLE`` items with non-empty fields."""
    return [
        i
        for i in items
        if i.artifact_kind is ArtifactKind.DELIVERABLE
        and bool(i.name.strip())
        and bool(i.path_or_url.strip())
    ]


@dataclass(frozen=True)
class TransitionResult:
    """Outcome of a form-factor transition operation."""

    kind: TransitionKind
    source_form: FormFactor
    target_form: FormFactor
    source_id: str
    target_id: str
    migrated_child_ids: tuple[str, ...] = ()
    goal_id: str | None = None
    archived_source: bool = False
    notice: str = ""


_TK = TransitionKind


def _res(
    kind: TransitionKind,
    src: str,
    dst: str,
    goal_id: str | None,
    notice: str,
    migrated: Sequence[str] = (),
    archived: bool = True,
) -> TransitionResult:
    sf, tf = _TRANSITION_FORMS[kind]
    return TransitionResult(kind, sf, tf, src, dst, tuple(migrated), goal_id, archived, notice)


class ConfirmationRequiredError(ValueError):
    """Raised when a destructive transition requires explicit user confirmation."""

    def __init__(self, question: str, *, project_id: str, open_task_count: int) -> None:
        super().__init__(question)
        self.question = question
        self.project_id = project_id
        self.open_task_count = open_task_count


class SubtaskStepRole(str, Enum):
    """Typed structural role of a child sub-task relative to its parent task."""

    DISTINCT_STEP = "distinct_step"
    DELEGATED_OWNER = "delegated_owner"
    RESTATES_PARENT = "restates_parent"


@dataclass(frozen=True)
class SubtaskStepMetadata:
    """Typed structural metadata supplied on the tool schema when filing a child sub-task."""

    step_key: str
    role: SubtaskStepRole = SubtaskStepRole.DISTINCT_STEP
    planned_step_count: int = 2


class RestatingSubtaskError(ValueError):
    """Raised when a child sub-task violates structural parent/child decomposition rules."""

    def __init__(self, parent_title: str, child_title: str, reason: str) -> None:
        super().__init__(reason)
        self.parent_title = parent_title
        self.child_title = child_title
        self.reason = reason


def validate_subtask_structure(
    parent_task_id: str,
    parent_title: str,
    child_title: str,
    step_metadata: SubtaskStepMetadata | None,
    *,
    existing_sibling_step_keys: Collection[str] = (),
) -> SubtaskStepMetadata:
    """Validate structural parent/child and distinct-step metadata for a child sub-task."""

    def _reject(prefix: str) -> NoReturn:
        hint = "execute directly on the parent task or file at least 2 distinct concrete steps."
        raise RestatingSubtaskError(parent_title, child_title, f"{prefix}; {hint}")

    if not child_title.strip():
        _reject("Sub-task title must be non-empty")
    if step_metadata is None:
        _reject("Sub-task requires structured step_metadata (step_key, role, planned_step_count)")
    if step_metadata.role is SubtaskStepRole.RESTATES_PARENT:
        _reject("Sub-task role cannot restate its parent task")
    norm_key = step_metadata.step_key.strip()
    if not norm_key:
        _reject("Sub-task step_key must be non-empty")
    if norm_key == parent_task_id:
        _reject("Sub-task step_key cannot equal its parent task id")
    if norm_key in existing_sibling_step_keys:
        _reject(f"Duplicate sub-task step_key {norm_key!r} under parent task")
    if (
        not existing_sibling_step_keys
        and step_metadata.planned_step_count < 2
        and step_metadata.role is not SubtaskStepRole.DELEGATED_OWNER
    ):
        _reject("A lone sub-task with planned_step_count < 2 requires a distinct delegated owner")
    return SubtaskStepMetadata(
        step_key=norm_key,
        role=step_metadata.role,
        planned_step_count=step_metadata.planned_step_count,
    )


@dataclass
class TaskRecord:
    """Stored representation of a background task."""

    id: str
    agent_id: str
    title: str
    description: str = ""
    status: str = "open"
    goal_id: str | None = None
    parent_task_id: str | None = None
    step_key: str | None = None
    project_id: str | None = None
    scaled_project_id: str | None = None
    source: TaskSourceAttribution | None = None
    priority: str = "normal"
    target_date: str | None = None
    origin_session_id: str | None = None
    idempotency_key: str | None = None
    history: list[str] = field(default_factory=list)

    @property
    def is_active(self) -> bool:
        return self.status not in _INACTIVE_TASK_STATUSES


@dataclass
class ProjectRecord:
    """Stored representation of a long-running project."""

    id: str
    name: str
    owner_user_id: str
    status: str = "active"
    goal_id: str | None = None
    target_date: str | None = None
    inherited_skills: tuple[str, ...] = ()
    inherited_memory_scope: str | None = None
    source_task_id: str | None = None
    folded_into_task_id: str | None = None

    @property
    def is_active(self) -> bool:
        return self.status == "active"


class TransitionStoreProtocol(Protocol):
    """Storage interface required by :class:`FormFactorTransitionService`."""

    def create_task(
        self,
        agent_id: str,
        title: str,
        description: str,
        *,
        goal_id: str | None = None,
        parent_task_id: str | None = None,
        step_key: str | None = None,
        source: TaskSourceAttribution | None = None,
        priority: str = "normal",
        target_date: str | None = None,
        origin_session_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> TaskRecord: ...

    def get_task(self, task_id: str) -> TaskRecord | None: ...
    def list_child_tasks(self, parent_task_id: str) -> list[TaskRecord]: ...
    def update_task(self, task_id: str, **fields: Any) -> TaskRecord: ...

    def create_project(
        self,
        name: str,
        *,
        owner_user_id: str,
        goal_id: str | None = None,
        target_date: str | None = None,
        inherited_skills: Sequence[str] = (),
        inherited_memory_scope: str | None = None,
        source_task_id: str | None = None,
    ) -> ProjectRecord: ...

    def get_project(self, project_id: str) -> ProjectRecord | None: ...
    def list_project_tasks(self, project_id: str) -> list[TaskRecord]: ...

    def archive_project(
        self, project_id: str, *, folded_into_task_id: str | None = None
    ) -> ProjectRecord: ...


class InMemoryTransitionStore:
    """In-memory reference implementation of :class:`TransitionStoreProtocol`."""

    def __init__(self) -> None:
        self._tasks: dict[str, TaskRecord] = {}
        self._projects: dict[str, ProjectRecord] = {}
        self._idem: dict[tuple[str, str], str] = {}

    def create_task(
        self, agent_id: str, title: str, description: str, **kwargs: Any
    ) -> TaskRecord:
        origin, idem = kwargs.get("origin_session_id"), kwargs.get("idempotency_key")
        if origin is not None and idem is not None:
            hit = self._idem.get((origin, idem))
            if hit is not None and hit in self._tasks:
                return self._tasks[hit]
        rec = TaskRecord(f"task_{uuid4().hex[:12]}", agent_id, title, description, **kwargs)
        self._tasks[rec.id] = rec
        if origin is not None and idem is not None:
            self._idem[(origin, idem)] = rec.id
        return rec

    def get_task(self, task_id: str) -> TaskRecord | None:
        return self._tasks.get(task_id)

    def list_child_tasks(self, parent_task_id: str) -> list[TaskRecord]:
        return [t for t in self._tasks.values() if t.parent_task_id == parent_task_id]

    def update_task(self, task_id: str, **fields: Any) -> TaskRecord:
        rec = self._tasks.get(task_id)
        if rec is None:
            raise ValueError(f"Task not found: {task_id}")
        for key, value in fields.items():
            if not hasattr(rec, key):
                raise ValueError(f"Unknown TaskRecord field: {key}")
            setattr(rec, key, value)
        return rec

    def create_project(self, name: str, *, owner_user_id: str, **kwargs: Any) -> ProjectRecord:
        if "inherited_skills" in kwargs:
            kwargs["inherited_skills"] = tuple(kwargs["inherited_skills"])
        rec = ProjectRecord(f"proj_{uuid4().hex[:12]}", name, owner_user_id, **kwargs)
        self._projects[rec.id] = rec
        return rec

    def get_project(self, project_id: str) -> ProjectRecord | None:
        return self._projects.get(project_id)

    def list_project_tasks(self, project_id: str) -> list[TaskRecord]:
        return [t for t in self._tasks.values() if t.project_id == project_id]

    def archive_project(
        self, project_id: str, *, folded_into_task_id: str | None = None
    ) -> ProjectRecord:
        rec = self._projects.get(project_id)
        if rec is None:
            raise ValueError(f"Project not found: {project_id}")
        rec.status = "archived"
        if folded_into_task_id is not None:
            rec.folded_into_task_id = folded_into_task_id
        return rec

    def active_tasks(self) -> list[TaskRecord]:
        return [t for t in self._tasks.values() if t.is_active]

    def active_projects(self) -> list[ProjectRecord]:
        return [p for p in self._projects.values() if p.is_active]


class FormFactorTransitionService:
    """Server-side orchestrator for ``inline <-> task <-> project`` transitions."""

    def __init__(self, store: TransitionStoreProtocol) -> None:
        self._store = store
        self._escalation_keys: dict[tuple[str, str], str] = {}

    def _require_task(self, task_id: str, label: str = "Task") -> TaskRecord:
        task = self._store.get_task(task_id)
        if task is None:
            raise ValueError(f"{label} not found: {task_id}")
        return task

    def _close_task(self, task: TaskRecord, status: str, note: str, **extra: Any) -> None:
        self._store.update_task(task.id, status=status, history=[*task.history, note], **extra)

    def escalate_inline_to_task(
        self,
        agent_id: str,
        origin_session_id: str,
        title: str,
        description: str = "",
        *,
        goal_id: str | None = None,
        source: TaskSourceAttribution | None = None,
        priority: str = "normal",
        target_date: str | None = None,
        idempotency_key: str | None = None,
    ) -> TransitionResult:
        """Promote an inline chat ask into a background task (idempotent per session+key)."""
        cached = (
            self._escalation_keys.get((origin_session_id, idempotency_key))
            if idempotency_key is not None
            else None
        )
        task = self._store.get_task(cached) if cached is not None else None
        if task is None:
            src = source or TaskSourceAttribution(
                TaskSourceKind.CHAT, None, f"Chat session {origin_session_id}", origin_session_id
            )
            task = self._store.create_task(
                agent_id,
                title,
                description,
                goal_id=goal_id,
                source=src,
                priority=priority,
                target_date=target_date,
                origin_session_id=origin_session_id,
                idempotency_key=idempotency_key,
            )
            if idempotency_key is not None:
                self._escalation_keys[(origin_session_id, idempotency_key)] = task.id
        msg = f"Moved to background task '{task.title}'."
        return _res(_TK.INLINE_TO_TASK, origin_session_id, task.id, task.goal_id, msg, (), False)

    def scale_up_task_to_project(
        self,
        task_id: str,
        *,
        project_name: str | None = None,
        owner_user_id: str,
        inherited_skills: Sequence[str] = (),
        inherited_memory_scope: str | None = None,
    ) -> TransitionResult:
        """Promote a task to a Project, migrating open children and retiring the source task."""
        task = self._require_task(task_id)
        if task.status == "scaled_up" and task.scaled_project_id is not None:
            existing = self._store.get_project(task.scaled_project_id)
            if existing is not None:
                msg = f"Task '{task.title}' is already scaled up to '{existing.name}'."
                return _res(_TK.TASK_TO_PROJECT, task.id, existing.id, existing.goal_id, msg)
        project = self._store.create_project(
            project_name or task.title,
            owner_user_id=owner_user_id,
            goal_id=task.goal_id,
            target_date=task.target_date,
            inherited_skills=tuple(inherited_skills),
            inherited_memory_scope=inherited_memory_scope,
            source_task_id=task.id,
        )
        open_children = [c for c in self._store.list_child_tasks(task.id) if c.is_active]
        for child in open_children:
            self._store.update_task(
                child.id,
                project_id=project.id,
                parent_task_id=None,
                goal_id=child.goal_id if child.goal_id is not None else task.goal_id,
                history=[*child.history, f"Migrated from task {task.id} to project {project.id}"],
            )
        self._close_task(
            task, "scaled_up", f"Scaled up to project {project.id}", scaled_project_id=project.id
        )
        migrated = [c.id for c in open_children]
        msg = f"Scaled '{task.title}' to '{project.name}' ({len(migrated)} open items migrated)."
        return _res(_TK.TASK_TO_PROJECT, task.id, project.id, project.goal_id, msg, migrated)

    def fold_project_to_task(
        self, project_id: str, *, target_agent_id: str, confirmed_by_user: bool = False
    ) -> TransitionResult:
        """Fold a Project back into a single Task, asking once if the Project is active."""
        project = self._store.get_project(project_id)
        if project is None:
            raise ValueError(f"Project not found: {project_id}")
        if not project.is_active and project.folded_into_task_id is not None:
            msg = f"Project '{project.name}' was already folded into a task."
            return _res(
                _TK.PROJECT_TO_TASK, project.id, project.folded_into_task_id, project.goal_id, msg
            )
        open_tasks = [t for t in self._store.list_project_tasks(project.id) if t.is_active]
        if project.is_active and not confirmed_by_user:
            raise ConfirmationRequiredError(
                f"Fold active project '{project.name}' ({len(open_tasks)} open items) "
                "back into a single task?",
                project_id=project.id,
                open_task_count=len(open_tasks),
            )
        lines = [f"- {t.title}" for t in open_tasks]
        hdr = f"Folded from project '{project.name}'"
        desc = (
            f"{hdr} ({len(open_tasks)} open items).\n" + "\n".join(lines) if lines else f"{hdr}."
        )
        folded = self._store.create_task(
            target_agent_id,
            project.name,
            desc,
            goal_id=project.goal_id,
            target_date=project.target_date,
        )
        self._store.update_task(
            folded.id,
            history=[
                *folded.history,
                f"Folded from project {project.id} ('{project.name}')",
                *(f"Absorbed project task {t.id}: {t.title}" for t in open_tasks),
            ],
        )
        for item in open_tasks:
            self._close_task(
                item, "folded_into_task", f"Folded with project {project.id} into task {folded.id}"
            )
        self._store.archive_project(project.id, folded_into_task_id=folded.id)
        folded_ids = [t.id for t in open_tasks]
        msg = f"Folded project '{project.name}' into task '{folded.title}'."
        return _res(_TK.PROJECT_TO_TASK, project.id, folded.id, folded.goal_id, msg, folded_ids)

    def simplify_task_to_inline(
        self, task_id: str, *, target_session_id: str, summary: str
    ) -> TransitionResult:
        """Fold a simple task back into inline chat, preserving history cleanly."""
        task = self._require_task(task_id)
        open_kids = [c for c in self._store.list_child_tasks(task.id) if c.is_active]
        for child in open_kids:
            self._close_task(
                child, "folded_inline", f"Folded inline with {task.id} into {target_session_id}"
            )
        self._close_task(
            task, "folded_inline", f"Folded inline into session {target_session_id}: {summary}"
        )
        msg = f"Simplified task '{task.title}' back into chat."
        return _res(
            _TK.TASK_TO_INLINE,
            task.id,
            target_session_id,
            task.goal_id,
            msg,
            [c.id for c in open_kids],
        )

    def create_subtask(
        self,
        parent_task_id: str,
        *,
        title: str,
        step_metadata: SubtaskStepMetadata | None = None,
        description: str = "",
        goal_id: str | None = None,
        source: TaskSourceAttribution | None = None,
        priority: str = "normal",
        target_date: str | None = None,
    ) -> TaskRecord:
        """Create a child sub-task after validating its typed structural step metadata."""
        parent = self._require_task(parent_task_id, label="Parent task")
        siblings = self._store.list_child_tasks(parent.id)
        existing_keys = {s.step_key for s in siblings if s.step_key is not None}
        validated = validate_subtask_structure(
            parent.id,
            parent.title,
            title,
            step_metadata,
            existing_sibling_step_keys=existing_keys,
        )
        return self._store.create_task(
            parent.agent_id,
            title,
            description,
            goal_id=goal_id if goal_id is not None else parent.goal_id,
            parent_task_id=parent.id,
            step_key=validated.step_key,
            source=source if source is not None else parent.source,
            priority=priority,
            target_date=target_date if target_date is not None else parent.target_date,
        )
