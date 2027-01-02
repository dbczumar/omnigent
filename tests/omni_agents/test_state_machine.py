"""The orchestration state machine and store against a real SQLite database."""

from __future__ import annotations

import itertools
import time
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import cast

import pytest
import sqlalchemy as sa
from alembic import command

from omnigent.db import OmnigentBase
from omnigent.db.omni_agents_models import (
    SqlOmniHandoff,
    SqlOmniNeedsYouItem,
    SqlOmniSystemNotice,
    SqlOmniTaskLifecycle,
)
from omnigent.db.utils import _build_alembic_config
from omnigent.omni_agents import feed_store
from omnigent.omni_agents import state_machine as state_machine_module
from omnigent.omni_agents import store as store_module
from omnigent.omni_agents.lifecycle_graph import RESTATEMENT_ERROR
from omnigent.omni_agents.models import (
    HandoffState,
    NeedsYouItem,
    NeedsYouItemKind,
    NeedsYouStatus,
    SubtaskRole,
    SubtaskStep,
    SystemNoticeKind,
    SystemNoticeStatus,
    TaskLifecycle,
    TaskLifecycleState,
    TaskPriority,
)
from omnigent.omni_agents.state_machine import InvalidTransitionError, TaskStateMachine
from omnigent.omni_agents.store import SqlAlchemyOmniOrchestrationStore
from omnigent.util.uuid import nonsecret_uuid4_hex

S = TaskLifecycleState
OWNER = "owner@example.com"
PROJECT = nonsecret_uuid4_hex()
AGENT = nonsecret_uuid4_hex()
_TABLES = (SqlOmniTaskLifecycle, SqlOmniHandoff, SqlOmniSystemNotice, SqlOmniNeedsYouItem)

# The lifecycle graph, written out independently of the implementation.
EXPECTED_EDGES = {
    S.QUEUED: {
        S.QUEUED,
        S.RUNNING,
        S.WAITING_ON_DEPENDENCY,
        S.PAUSED_BUDGET,
        S.STUCK,
        S.DONE,
        S.CANCELED,
    },
    # A running task may move anywhere, including staying put to report progress.
    S.RUNNING: set(S),
    S.WAITING_ON_USER: {
        S.WAITING_ON_USER,
        S.RUNNING,
        S.QUEUED,
        S.PAUSED_BUDGET,
        S.STUCK,
        S.DONE,
        S.CANCELED,
    },
    S.WAITING_ON_DEPENDENCY: {
        S.WAITING_ON_DEPENDENCY,
        S.RUNNING,
        S.QUEUED,
        S.PAUSED_BUDGET,
        S.STUCK,
        S.DONE,
        S.CANCELED,
    },
    S.PAUSED_BUDGET: {S.PAUSED_BUDGET, S.QUEUED, S.DONE, S.CANCELED},
    S.STUCK: {S.STUCK, S.QUEUED, S.RUNNING, S.PAUSED_BUDGET, S.DONE, S.CANCELED},
    S.DONE: set(),
    S.CANCELED: set(),
}


def _table(model: type[OmnigentBase]) -> sa.Table:
    return cast(sa.Table, model.__table__)


@pytest.fixture
def store(tmp_path: Path) -> Iterator[SqlAlchemyOmniOrchestrationStore]:
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'omni.db'}")
    OmnigentBase.metadata.create_all(engine, tables=[_table(model) for model in _TABLES])
    # A strictly increasing clock keeps "most recently updated" orders deterministic.
    yield SqlAlchemyOmniOrchestrationStore(engine, clock=itertools.count(1_700_000_000).__next__)
    engine.dispose()


@pytest.fixture
def machine(store: SqlAlchemyOmniOrchestrationStore) -> TaskStateMachine:
    return TaskStateMachine(store)


def _task(
    machine: TaskStateMachine, title: str = "Ship the release", **kwargs: object
) -> TaskLifecycle:
    kwargs.setdefault("owner_user_id", OWNER)
    kwargs.setdefault("agent_id", AGENT)
    return machine.create_task(project_id=PROJECT, title=title, **kwargs)  # type: ignore[arg-type]


def _force_state(
    store: SqlAlchemyOmniOrchestrationStore, task: TaskLifecycle, state: TaskLifecycleState
) -> TaskLifecycle:
    forced = replace(task, state=state)
    store.run_write("force", lambda session: store.update_task(session, forced))
    return forced


def _question(task: TaskLifecycle, **kwargs: object) -> NeedsYouItem:
    return NeedsYouItem(
        id=nonsecret_uuid4_hex(),
        owner_user_id=task.owner_user_id,
        item_kind=NeedsYouItemKind.QUESTION,
        status=NeedsYouStatus.OPEN,
        title="Which branch?",
        body="Pick the base branch.",
        created_at=1,
        updated_at=1,
        task_id=task.id,
        **kwargs,  # type: ignore[arg-type]
    )


def test_every_transition_matches_the_lifecycle_graph(
    store: SqlAlchemyOmniOrchestrationStore, machine: TaskStateMachine
) -> None:
    mismatches = []
    for current, new in itertools.product(S, S):
        task = _force_state(store, _task(machine), current)
        try:
            moved, _ = machine.transition_task(task.id, new, change_summary=f"{current}->{new}")
            accepted = True
            assert moved.state == new
            assert store.get_task(task.id).state == new  # type: ignore[union-attr]
        except InvalidTransitionError:
            accepted = False
            assert store.get_task(task.id).state == current  # type: ignore[union-attr]
        if accepted != (new in EXPECTED_EDGES[current]):
            mismatches.append((current, new, accepted))
    assert mismatches == []


@pytest.mark.parametrize("terminal", [S.DONE, S.CANCELED])
def test_ending_a_task_clears_its_items_and_cancels_open_handoffs(
    store: SqlAlchemyOmniOrchestrationStore,
    machine: TaskStateMachine,
    terminal: TaskLifecycleState,
) -> None:
    task = _task(machine)
    machine.transition_task(task.id, S.RUNNING, change_summary="Started")
    handoff, _ = machine.create_handoff(task.id, nonsecret_uuid4_hex())
    finished, _ = machine.create_handoff(task.id, nonsecret_uuid4_hex())
    machine.transition_handoff(finished.id, HandoffState.COMPLETED, result_summary="ok")
    store.create_or_update_needs_you_item(_question(task))
    machine.transition_task(task.id, S.RUNNING, change_summary="Resumed")

    ended, card = machine.transition_task(task.id, terminal, change_summary="Finished")

    assert ended.state == terminal and ended.blocker_group_key is None
    assert card is not None and card.state == terminal
    assert store.get_handoff(handoff.id).state == HandoffState.CANCELED  # type: ignore[union-attr]
    assert store.get_handoff(finished.id).state == HandoffState.COMPLETED  # type: ignore[union-attr]
    feed = store.list_needs_you_feed(OWNER, task_id=task.id)
    assert feed.items == [] and feed.systemic_banners == []


def test_a_distinct_step_is_accepted_even_when_its_title_copies_the_parent(
    machine: TaskStateMachine,
) -> None:
    parent = _task(machine, "Add the login page")

    first = _task(
        machine,
        "Add the login page",
        parent_task_id=parent.id,
        step=SubtaskStep(step_key="form", planned_step_count=2),
    )
    second = _task(
        machine, "add the LOGIN page!", parent_task_id=parent.id, step=SubtaskStep("route")
    )

    assert first.parent_task_id == second.parent_task_id == parent.id
    assert (first.step_key, second.step_key) == ("form", "route")
    stored = machine.store.list_child_tasks(parent.id)
    assert sorted(child.step_key or "" for child in stored) == ["form", "route"]


def test_a_sub_task_is_rejected_on_its_declared_structure_not_its_title(
    machine: TaskStateMachine,
) -> None:
    parent = _task(machine, "Add the login page")
    distinct_title = "Write the password reset email template"

    with pytest.raises(ValueError, match="step metadata"):
        _task(machine, distinct_title, parent_task_id=parent.id)
    with pytest.raises(ValueError, match=RESTATEMENT_ERROR):
        _task(
            machine,
            distinct_title,
            parent_task_id=parent.id,
            step=SubtaskStep("reset_email", planned_step_count=1),
        )
    with pytest.raises(ValueError, match="different agent"):
        _task(
            machine,
            distinct_title,
            parent_task_id=parent.id,
            step=SubtaskStep("reset_email", role=SubtaskRole.DELEGATED_OWNER),
        )
    assert machine.store.list_child_tasks(parent.id) == []

    _task(machine, "Build the form", parent_task_id=parent.id, step=SubtaskStep("form"))
    with pytest.raises(ValueError, match="Duplicate sub-task step_key 'form'"):
        _task(machine, distinct_title, parent_task_id=parent.id, step=SubtaskStep("form"))


def test_a_nested_step_cannot_reuse_its_parents_step_key(machine: TaskStateMachine) -> None:
    root = _task(machine, "Ship the release")
    step = _task(machine, "Cut the branch", parent_task_id=root.id, step=SubtaskStep("branch"))

    with pytest.raises(ValueError, match="restates its parent's step"):
        _task(machine, "Tag the commit", parent_task_id=step.id, step=SubtaskStep("branch"))


def test_a_lone_step_may_delegate_the_parents_work_to_another_agent(
    machine: TaskStateMachine,
) -> None:
    parent = _task(machine, "Review the security audit")
    delegated = _task(
        machine,
        "Review the security audit",
        agent_id=nonsecret_uuid4_hex(),
        parent_task_id=parent.id,
        step=SubtaskStep("audit_review", SubtaskRole.DELEGATED_OWNER, planned_step_count=1),
    )

    assert delegated.parent_task_id == parent.id and delegated.agent_id != parent.agent_id


def test_step_metadata_requires_a_parent_and_a_well_formed_key(machine: TaskStateMachine) -> None:
    with pytest.raises(ValueError, match="only to a sub-task"):
        _task(machine, step=SubtaskStep("orphan"))
    for bad_key in ("", "Has Caps", "x" * 65, "a/b"):
        with pytest.raises(ValueError, match="step_key"):
            SubtaskStep(bad_key)
    with pytest.raises(ValueError, match="planned_step_count"):
        SubtaskStep("ok", planned_step_count=0)


def test_progress_cards_are_emitted_only_when_their_content_changes(
    machine: TaskStateMachine,
) -> None:
    task = _task(machine, requester_session_id=nonsecret_uuid4_hex())

    _, first = machine.transition_task(task.id, S.RUNNING, change_summary="Cloning")
    _, repeat = machine.transition_task(task.id, S.RUNNING, change_summary="Cloning")
    _, new_summary = machine.transition_task(task.id, S.RUNNING, change_summary="Testing")
    _, new_state = machine.transition_task(task.id, S.WAITING_ON_USER, change_summary="Testing")

    assert first is not None and first.requester_session_id == task.requester_session_id
    assert repeat is None
    assert new_summary is not None and new_summary.card_hash != first.card_hash
    assert new_state is not None and new_state.state == S.WAITING_ON_USER


def test_a_finished_handoff_reports_its_result_to_the_source_task(
    store: SqlAlchemyOmniOrchestrationStore, machine: TaskStateMachine
) -> None:
    task = _task(machine, requester_session_id=nonsecret_uuid4_hex())
    machine.transition_task(task.id, S.RUNNING, change_summary="Planning")
    first, parked = machine.create_handoff(task.id, nonsecret_uuid4_hex())
    second, _ = machine.create_handoff(task.id, nonsecret_uuid4_hex())
    assert parked is not None and parked.state == S.WAITING_ON_DEPENDENCY

    _, accepted_card = machine.transition_handoff(first.id, HandoffState.ACCEPTED)
    _, first_card = machine.transition_handoff(
        first.id, HandoffState.COMPLETED, result_summary="Tests pass"
    )
    # Another hand-off is still open, so the task keeps waiting but shows the result.
    waiting = store.get_task(task.id)
    _, second_card = machine.transition_handoff(
        second.id, HandoffState.FAILED, result_summary="Lint failed"
    )

    assert accepted_card is None
    assert first_card is not None and first_card.result_summary == "Tests pass"
    assert waiting is not None and waiting.state == S.WAITING_ON_DEPENDENCY
    assert second_card is not None and second_card.state == S.RUNNING
    assert second_card.requester_session_id == task.requester_session_id
    resumed = store.get_task(task.id)
    assert resumed is not None and resumed.result_summary == "Lint failed"
    with pytest.raises(InvalidTransitionError):
        machine.transition_handoff(second.id, HandoffState.RUNNING)


def test_a_systemic_failure_is_one_banner_and_one_bulk_unblock(
    store: SqlAlchemyOmniOrchestrationStore, machine: TaskStateMachine
) -> None:
    agents = [nonsecret_uuid4_hex() for _ in range(3)]
    tasks = [_task(machine, f"Task {n}", agent_id=agents[n % 3]) for n in range(57)]
    for task in tasks[::2]:
        machine.transition_task(task.id, S.RUNNING, change_summary="Working")
    lone = store.create_or_update_needs_you_item(_question(tasks[0]))
    group = "budget:workspace"

    for _report in range(2):
        banner = machine.record_systemic_blocker(
            OWNER,
            SystemNoticeKind.BUDGET_EXHAUSTED,
            group,
            "Budget exhausted",
            "Raise the budget to resume paused work.",
            [task.id for task in tasks],
        )
    assert banner.affected_count == 57

    notices, _ = store.list_system_notices(OWNER)
    assert len(notices) == 1 and notices[0].metadata == {"affected_count": 57}
    feed = store.list_needs_you_feed(OWNER)
    assert [item.id for item in feed.items] == [lone.id]
    assert len(feed.systemic_banners) == 1
    (shown,) = feed.systemic_banners
    assert shown.affected_count == 57 and len(shown.item_ids) == 1
    assert sorted(shown.affected_task_ids) == sorted(task.id for task in tasks)
    assert {store.get_task(t.id).state for t in tasks} == {S.PAUSED_BUDGET}  # type: ignore[union-attr]

    result = machine.bulk_unblock(OWNER, group)

    assert sorted(result.resumed_task_ids) == sorted(task.id for task in tasks)
    assert result.resolved_notice_ids == [notices[0].id]
    assert result.cleared_item_ids == shown.item_ids
    for task in tasks:
        resumed = store.get_task(task.id)
        assert resumed is not None and resumed.state == S.QUEUED
        assert resumed.blocker_group_key is None
    assert store.list_system_notices(OWNER)[0] == []
    resolved, _ = store.list_system_notices(OWNER, status=SystemNoticeStatus.RESOLVED)
    assert [notice.id for notice in resolved] == [notices[0].id]
    after = store.list_needs_you_feed(OWNER)
    assert after.systemic_banners == [] and [item.id for item in after.items] == [lone.id]


def test_canceling_the_last_open_handoff_resumes_the_source_task(
    store: SqlAlchemyOmniOrchestrationStore, machine: TaskStateMachine
) -> None:
    task = _task(machine, requester_session_id=nonsecret_uuid4_hex())
    machine.transition_task(task.id, S.RUNNING, change_summary="Planning")
    handoff, parked = machine.create_handoff(task.id, nonsecret_uuid4_hex())
    assert parked is not None and parked.state == S.WAITING_ON_DEPENDENCY

    _, card = machine.transition_handoff(handoff.id, HandoffState.CANCELED)

    assert card is not None and card.state == S.RUNNING
    assert "was canceled" in card.change_summary
    resumed = store.get_task(task.id)
    assert resumed is not None and resumed.state == S.RUNNING


def test_one_owners_paused_tasks_never_affect_another_owners_blocker(
    store: SqlAlchemyOmniOrchestrationStore,
    machine: TaskStateMachine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A small cap stands in for the real one; owner A fills it, owner B shares the group.
    for module in (feed_store, store_module, state_machine_module):
        monkeypatch.setattr(module, "MAX_TASKS_PER_BLOCKER_GROUP", 3)
    other = "other@example.com"
    group = "budget:m1"
    a_tasks = [_task(machine, f"Owner A task {n}") for n in range(3)]
    b_task = _task(machine, "Owner B task", owner_user_id=other)
    machine.record_systemic_blocker(
        OWNER,
        SystemNoticeKind.BUDGET_EXHAUSTED,
        group,
        "Budget used up",
        "Paused.",
        [t.id for t in a_tasks],
    )

    banner = machine.record_systemic_blocker(
        other,
        SystemNoticeKind.BUDGET_EXHAUSTED,
        group,
        "Budget used up",
        "Paused.",
        [b_task.id],
    )

    assert banner.affected_task_ids == [b_task.id]
    paused = store.get_task(b_task.id)
    assert paused is not None and paused.state == S.PAUSED_BUDGET
    assert paused.change_summary == "Budget used up" and paused.last_card_hash is not None
    assert paused.last_progress_at > b_task.last_progress_at
    [b_banner] = store.list_needs_you_feed(other).systemic_banners
    assert b_banner.affected_task_ids == [b_task.id]
    [a_banner] = store.list_needs_you_feed(OWNER).systemic_banners
    assert sorted(a_banner.affected_task_ids) == sorted(t.id for t in a_tasks)
    assert [t.id for t in store.list_tasks_by_blocker_group(group, owner_user_id=other)] == [
        b_task.id
    ]

    result = machine.bulk_unblock(other, group)

    assert result.resumed_task_ids == [b_task.id]
    assert {store.get_task(t.id).state for t in a_tasks} == {S.PAUSED_BUDGET}  # type: ignore[union-attr]
    assert store.list_needs_you_feed(other).systemic_banners == []
    assert len(store.list_needs_you_feed(OWNER).systemic_banners) == 1


def test_task_list_filters_by_priority_and_text(
    store: SqlAlchemyOmniOrchestrationStore, machine: TaskStateMachine
) -> None:
    urgent = _task(machine, "Rotate the signing key", priority=TaskPriority.URGENT)
    _task(machine, "Rotate the logs")
    _task(machine, "Write docs", owner_user_id="someone-else@example.com")

    by_priority = store.list_tasks(owner_user_id=OWNER, priority=TaskPriority.URGENT)
    by_text = store.list_tasks(owner_user_id=OWNER, query="signing KEY")
    by_state = store.list_tasks(owner_user_id=OWNER, states=[S.RUNNING])

    assert [task.id for task in by_priority.tasks] == [urgent.id]
    assert [task.id for task in by_text.tasks] == [urgent.id]
    assert by_state.tasks == [] and by_state.next_cursor is None
    with pytest.raises(ValueError, match="invalid cursor"):
        store.list_tasks(owner_user_id=OWNER, cursor="not-a-cursor")


def test_indexed_task_pages_read_500_tasks_in_under_a_second(
    store: SqlAlchemyOmniOrchestrationStore,
) -> None:
    agents = [nonsecret_uuid4_hex() for _ in range(50)]
    goals = [nonsecret_uuid4_hex() for _ in range(5)]
    states = [S.QUEUED, S.RUNNING, S.WAITING_ON_USER, S.DONE]
    tasks = [
        TaskLifecycle(
            id=nonsecret_uuid4_hex(),
            agent_id=agents[n % 50],
            project_id=PROJECT,
            owner_user_id=OWNER,
            state=states[n % 4],
            title=f"Task {n}",
            change_summary="",
            last_progress_at=n,
            created_at=n,
            # Pairs of tasks share a timestamp so the id tiebreak is exercised.
            updated_at=n // 2,
            goal_id=goals[n % 5],
        )
        for n in range(500)
    ]

    def insert(session: sa.orm.Session) -> None:
        for task in tasks:
            store.insert_task(session, task)

    store.run_write("seed", insert)
    goal = goals[0]
    expected = sorted(
        (t for t in tasks if t.goal_id == goal), key=lambda t: (t.updated_at, t.id), reverse=True
    )

    started = time.perf_counter()
    seen: list[str] = []
    cursor = None
    while True:
        page = store.list_tasks(owner_user_id=OWNER, goal_id=goal, limit=20, cursor=cursor)
        seen.extend(task.id for task in page.tasks)
        if page.next_cursor is None:
            break
        cursor = page.next_cursor
    everything: list[str] = []
    cursor = None
    while True:
        page = store.list_tasks(owner_user_id=OWNER, limit=100, cursor=cursor)
        everything.extend(task.id for task in page.tasks)
        if page.next_cursor is None:
            break
        cursor = page.next_cursor
    elapsed = time.perf_counter() - started

    assert seen == [task.id for task in expected]
    assert len(everything) == len(set(everything)) == 500
    assert elapsed < 1.0


def test_the_migration_creates_the_tables_the_models_declare(tmp_path: Path) -> None:
    uri = f"sqlite:///{tmp_path / 'migrated.db'}"
    config = _build_alembic_config(uri)
    command.upgrade(config, "head")
    engine = sa.create_engine(uri)
    try:
        inspector = sa.inspect(engine)
        for model in _TABLES:
            table = _table(model)
            assert {c["name"] for c in inspector.get_columns(table.name)} == set(table.c.keys())
            assert inspector.get_pk_constraint(table.name)["constrained_columns"] == [
                "workspace_id",
                "id",
            ]
            migrated = {i["name"]: i["column_names"] for i in inspector.get_indexes(table.name)}
            declared = {i.name: [c.name for c in i.columns] for i in table.indexes}
            assert migrated == declared
            assert inspector.get_foreign_keys(table.name) == []

        command.downgrade(config, "9c27d4e8b6a1")
        assert not any(sa.inspect(engine).has_table(model.__tablename__) for model in _TABLES)
        command.upgrade(config, "head")
        assert all(sa.inspect(engine).has_table(model.__tablename__) for model in _TABLES)
    finally:
        engine.dispose()


def test_the_step_key_migration_round_trips(tmp_path: Path) -> None:
    uri = f"sqlite:///{tmp_path / 'step_key.db'}"
    config = _build_alembic_config(uri)
    command.upgrade(config, "e9b2d4c71a05")
    engine = sa.create_engine(uri)
    try:

        def step_key_state() -> tuple[bool, bool]:
            inspector = sa.inspect(engine)
            table = SqlOmniTaskLifecycle.__tablename__
            has_column = "step_key" in {c["name"] for c in inspector.get_columns(table)}
            checks = {c.get("name") for c in inspector.get_check_constraints(table)}
            return has_column, "ck_omni_task_lifecycles_step_key_bytes" in checks

        assert step_key_state() == (False, False)
        command.upgrade(config, "c5a8d2f7e1b6")
        assert step_key_state() == (True, True)
        command.downgrade(config, "e9b2d4c71a05")
        assert step_key_state() == (False, False)
    finally:
        engine.dispose()
