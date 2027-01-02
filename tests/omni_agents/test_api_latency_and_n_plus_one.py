"""Multi-board read latency and query-count bounds on a real app and SQLite database."""

from __future__ import annotations

import time
from collections.abc import Iterator
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.engine import Engine

from omnigent.db.utils import get_or_create_engine
from omnigent.omni_agents.models import (
    NeedsYouItem,
    NeedsYouItemKind,
    NeedsYouStatus,
    NoticeActionKind,
    SystemNotice,
    SystemNoticeKind,
    SystemNoticeSeverity,
    SystemNoticeStatus,
    TaskLifecycleState,
    TaskPriority,
)
from omnigent.omni_agents.module import OmniAgentsRuntime
from omnigent.stores.agent_store.sqlalchemy_store import SqlAlchemyAgentStore
from omnigent.stores.scheduled_task_store.sqlalchemy_store import SqlAlchemyScheduledTaskStore
from omnigent.util.uuid import nonsecret_uuid4_hex
from tests.server.test_project_access_provider import ALICE, _build_app

S = TaskLifecycleState
AS_ALICE = {"X-Forwarded-Email": ALICE}
LATENCY_BUDGET_S = 1.0
ITERATIONS = 5
TASK_COUNT = 300
_STATES = (S.QUEUED, S.RUNNING, S.WAITING_ON_USER, S.PAUSED_BUDGET, S.DONE)
_PRIORITIES = (TaskPriority.LOW, TaskPriority.NORMAL, TaskPriority.HIGH)


@dataclass
class Measurement:
    p95_seconds: float
    queries: int
    body: dict[str, Any]


@dataclass
class Board:
    client: TestClient
    engine: Engine
    agents: list[str]
    goals: list[str]
    owner: str
    statements: list[str]

    def measure(self, path: str, **params: Any) -> Measurement:
        """Time *ITERATIONS* requests and count the SQL statements of the last one."""
        durations: list[float] = []
        queries = 0
        body: dict[str, Any] = {}
        for _ in range(ITERATIONS):
            self.statements.clear()
            started = time.perf_counter()
            response = self.client.get(path, params=params, headers=AS_ALICE)
            durations.append(time.perf_counter() - started)
            assert response.status_code == 200, response.text
            queries, body = len(self.statements), response.json()
        durations.sort()
        return Measurement(durations[int(0.95 * (len(durations) - 1) + 0.5)], queries, body)


def _check(result: Measurement, max_queries: int) -> None:
    print(f"p95={result.p95_seconds * 1000:.1f}ms queries={result.queries}")
    assert result.p95_seconds < LATENCY_BUDGET_S
    assert result.queries <= max_queries


@pytest.fixture
def board(db_uri: str, tmp_path: Path) -> Iterator[Board]:
    app = _build_app(
        db_uri,
        tmp_path,
        None,
        "factory",
        scheduled_task_store=SqlAlchemyScheduledTaskStore(db_uri),
    )
    engine = get_or_create_engine(db_uri)
    statements: list[str] = []

    def count(conn: Any, cursor: Any, statement: str, *rest: Any) -> None:
        # SQLite connection setup pragmas are pool noise, not queries.
        if not statement.startswith("PRAGMA"):
            statements.append(statement)

    event.listen(engine, "before_cursor_execute", count)
    app.state.factory.start_beta_hooks()
    client = TestClient(app)
    omni: OmniAgentsRuntime = app.state.omni_agents
    projects = [
        client.post("/v1/projects", json={"name": f"Board {n}"}, headers=AS_ALICE).json()["id"]
        for n in range(10)
    ]
    agent_store = SqlAlchemyAgentStore(db_uri)
    agents = [nonsecret_uuid4_hex() for _ in range(12)]
    for n, agent_id in enumerate(agents):
        agent_store.create(agent_id=agent_id, name=f"agent-{n}", bundle_location=f"{agent_id}/b")
    goals = [nonsecret_uuid4_hex() for _ in range(8)]
    probe = client.post(
        "/v1/factory/tasks",
        json={"agent_id": agents[0], "project_id": projects[0], "title": "probe"},
        headers=AS_ALICE,
    )
    owner = probe.json()["owner_user_id"]
    _seed(omni, db_uri, owner, projects, agents, goals)
    yield Board(client, engine, agents, goals, owner, statements)
    event.remove(engine, "before_cursor_execute", count)
    app.state.factory.close()


def _seed(
    omni: OmniAgentsRuntime,
    db_uri: str,
    owner: str,
    projects: list[str],
    agents: list[str],
    goals: list[str],
) -> None:
    store, machine = omni.store, omni.state_machine
    task_ids: list[str] = []
    for n in range(TASK_COUNT):
        task = machine.create_task(
            owner_user_id=owner,
            agent_id=agents[n % len(agents)],
            project_id=projects[n % len(projects)],
            title=f"Task {n} for the board",
            goal_id=goals[n % len(goals)] if n % 3 else None,
            priority=_PRIORITIES[n % len(_PRIORITIES)],
        )
        state = _STATES[n % len(_STATES)]
        if state is not S.QUEUED:
            store.run_write(
                "seed", lambda s, t=task, st=state: store.update_task(s, replace(t, state=st))
            )
        task_ids.append(task.id)
    running = [
        t.id for t in store.list_tasks(owner_user_id=owner, states=[S.RUNNING], limit=100).tasks
    ]
    for group in range(6):
        machine.record_systemic_blocker(
            owner,
            SystemNoticeKind.BUDGET_EXHAUSTED,
            f"budget-{group}",
            f"Budget {group} exhausted",
            "Raise the cap to resume.",
            running[group * 3 : group * 3 + 3],
            agent_id=agents[group],
        )
    for n in range(24):
        store.upsert_system_notice(
            SystemNotice(
                id=nonsecret_uuid4_hex(),
                owner_user_id=owner,
                notice_kind=SystemNoticeKind.BUDGET_EXHAUSTED,
                group_key=f"notice-{n}",
                severity=SystemNoticeSeverity.INFO,
                status=SystemNoticeStatus.ACTIVE,
                title=f"Notice {n}",
                message="Heads up.",
                created_at=1_700_000_000 + n,
                updated_at=1_700_000_000 + n,
                agent_id=agents[n % 3],
                action_kind=NoticeActionKind.BULK_UNBLOCK,
            )
        )
    for n in range(60):
        store.create_or_update_needs_you_item(
            NeedsYouItem(
                id=nonsecret_uuid4_hex(),
                owner_user_id=owner,
                item_kind=NeedsYouItemKind.QUESTION,
                status=NeedsYouStatus.OPEN,
                title=f"Question {n}",
                body="Which branch?",
                created_at=1_700_000_000 + n,
                updated_at=1_700_000_000 + n,
                agent_id=agents[n % len(agents)],
                task_id=task_ids[n],
            )
        )
    scheduled = SqlAlchemyScheduledTaskStore(db_uri)
    for n in range(40):
        scheduled.create(
            nonsecret_uuid4_hex(),
            f"Automation {n}",
            "Summarize the board.",
            "FREQ=DAILY",
            owner,
            agents[n % len(agents)],
            "UTC",
        )


def test_task_board_reads_are_fast_and_constant_query(board: Board) -> None:
    # The agent and goal indexes are read one state partition at a time and merged, so
    # those reads cost one query per lifecycle state: a constant, never per task or board.
    per_state_reads = len(TaskLifecycleState) + 2
    filters: list[tuple[dict[str, Any], int]] = [
        ({}, 6),
        ({"state": "running"}, 6),
        ({"agent_id": board.agents[0]}, per_state_reads),
        ({"goal_id": board.goals[0]}, per_state_reads),
        ({"priority": "high"}, 6),
    ]
    for params, bound in filters:
        _check(board.measure("/v1/factory/tasks", **params), max_queries=bound)
    first = board.measure("/v1/factory/tasks", limit=25)
    assert first.body["next_cursor"]
    _check(board.measure("/v1/factory/tasks", limit=25, cursor=first.body["next_cursor"]), 6)


def test_needs_you_feed_is_fast_and_constant_query(board: Board) -> None:
    result = board.measure("/v1/needs-you", limit=100)
    assert result.body["open_count"] >= 60
    _check(result, max_queries=10)


def test_system_notices_are_fast_and_constant_query(board: Board) -> None:
    first = board.measure("/v1/system-notices", agent_id=board.agents[0], limit=5)
    assert first.body["notices"]
    _check(first, max_queries=6)
    paged = board.measure(
        "/v1/system-notices",
        agent_id=board.agents[0],
        limit=5,
        cursor=first.body["next_cursor"] or "",
    )
    _check(paged, max_queries=6)


def test_scheduled_tasks_are_fast_and_constant_query(board: Board) -> None:
    result = board.measure("/v1/scheduled-tasks")
    assert len(result.body["scheduled_tasks"]) == 40
    _check(result, max_queries=8)


def test_goals_are_fast_and_constant_query(board: Board) -> None:
    if board.client.get("/v1/goals", headers=AS_ALICE).status_code == 404:
        pytest.skip("GET /v1/goals not yet mounted on this branch")
    _check(board.measure("/v1/goals"), max_queries=8)
