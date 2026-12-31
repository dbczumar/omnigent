"""When a board's sweep is added, and when it isn't."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from omnigent.omni_agents.automations import SWEEP_AUTOMATION_NAME
from omnigent.omni_agents.sweep import SWEEP_ADDED_KEY, ensure_sweep, sweep_task_id

OWNER = "alice@example.com"


class _Tasks:
    def __init__(self, *tasks: Any, create_fails: bool = False) -> None:
        self.tasks = {task.id: task for task in tasks}
        self.create_fails = create_fails
        self.created: list[dict[str, Any]] = []

    def list(self, **_: Any) -> list[Any]:
        return list(self.tasks.values())

    def get(self, task_id: str) -> Any:
        return self.tasks.get(task_id)

    def create(self, task_id: str, name: str, *args: Any, **kwargs: Any) -> Any:
        if self.create_fails:
            raise RuntimeError("duplicate id")
        self.created.append({"id": task_id, "name": name, **kwargs})
        return SimpleNamespace(id=task_id, name=name)


class _Projects:
    def __init__(self, project: Any) -> None:
        self.project = project

    def get(self, _id: str, *, user_id: str | None) -> Any:
        return self.project

    def update(self, _id: str, *, user_id: str | None, config: dict[str, Any]) -> Any:
        self.project = SimpleNamespace(**{**vars(self.project), "config": config})
        return self.project


def _project(**block: Any) -> Any:
    return SimpleNamespace(
        id="agent",
        user_id=OWNER,
        config={"omni_agent": {"v": 1, "description": "", "instructions": "", **block}},
    )


def _task(**fields: Any) -> Any:
    base = {
        "id": "watch",
        "name": "Weekday Slack watch",
        "kind": "automation",
        "state": "active",
        "project_id": "agent",
        "user_id": OWNER,
        "agent_id": "harness",
        "timezone": "UTC",
        "mcp_services": ("slack",),
        "execution_target": "connected_host",
        "host_id": "host-1",
        "workspace": None,
    }
    return SimpleNamespace(**{**base, **fields})


def _ensure(tasks: _Tasks, projects: _Projects, task: Any) -> Any:
    return ensure_sweep(
        task_store=tasks,  # type: ignore[arg-type]
        project_store=projects,  # type: ignore[arg-type]
        conversation_store=None,  # type: ignore[arg-type]
        factory=None,
        project=projects.project,
        task=task,
    )


def test_the_first_watch_adds_the_sweep_where_it_runs_and_marks_the_board() -> None:
    tasks, projects = _Tasks(), _Projects(_project())
    added = _ensure(tasks, projects, _task())
    assert added is not None and added.id == sweep_task_id("agent")
    (made,) = tasks.created
    assert made["name"] == SWEEP_AUTOMATION_NAME
    assert made["session_mode"] == "new"
    # Every connection on the host, not just the watch's own source.
    assert made["host_id"] == "host-1" and "mcp_services" not in made
    assert projects.project.config["omni_agent"][SWEEP_ADDED_KEY] > 0


def test_a_board_marked_or_with_its_own_sweep_gets_none() -> None:
    marked = _Projects(_project(**{SWEEP_ADDED_KEY: 1}))
    assert _ensure(_Tasks(), marked, _task()) is None
    own = _Tasks(_task(id="own", name=SWEEP_AUTOMATION_NAME.upper()))
    assert _ensure(own, _Projects(_project()), _task()) is None
    assert own.created == []


def test_only_the_owners_live_automations_add_it() -> None:
    for task in (
        _task(user_id="bob@example.com"),
        _task(name=SWEEP_AUTOMATION_NAME),
        _task(kind="timer"),
        _task(state="paused"),
        _task(project_id="other"),
    ):
        tasks = _Tasks()
        assert _ensure(tasks, _Projects(_project()), task) is None
        assert tasks.created == []
    deleted = _Projects(_project(deleted={"at": 1}))
    assert _ensure(_Tasks(), deleted, _task()) is None


def test_a_managed_watchs_sweep_gets_its_own_sandbox() -> None:
    tasks = _Tasks()
    _ensure(tasks, _Projects(_project()), _task(execution_target="managed_sandbox"))
    (made,) = tasks.created
    assert made["execution_target"] == "managed_sandbox" and made["host_id"] is None


def test_a_failed_create_keeps_the_mark_so_it_isnt_retried_every_fire() -> None:
    tasks, projects = _Tasks(create_fails=True), _Projects(_project())
    assert _ensure(tasks, projects, _task()) is None
    assert SWEEP_ADDED_KEY in projects.project.config["omni_agent"]
