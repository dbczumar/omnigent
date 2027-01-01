"""Tests for typed form-factor transitions, deliverable curation, and sub-task validation."""

from __future__ import annotations

import pytest

from omnigent.omni_agents.transitions import (
    ConfirmationRequiredError,
    DeliverableItem,
    FormFactor,
    FormFactorTransitionService,
    InMemoryTransitionStore,
    RestatingSubtaskError,
    TaskSourceAttribution,
    TaskSourceKind,
    TransitionKind,
    curate_deliverables,
    validate_subtask_not_restating_parent,
)


class TestTaskSourceAttribution:
    def test_round_trip_dict(self) -> None:
        source = TaskSourceAttribution(
            kind=TaskSourceKind.SLACK,
            url="https://example.slack.com/archives/C123/p456",
            label="#ops-alerts thread",
            external_id="C123:p456",
        )
        raw = source.to_dict()
        assert raw == {
            "kind": "slack",
            "url": "https://example.slack.com/archives/C123/p456",
            "label": "#ops-alerts thread",
            "external_id": "C123:p456",
        }
        assert TaskSourceAttribution.from_dict(raw) == source

    def test_from_dict_optional_fields(self) -> None:
        source = TaskSourceAttribution.from_dict(
            {"kind": "pagerduty", "url": None, "label": "Incident #99"}
        )
        assert source.kind is TaskSourceKind.PAGERDUTY
        assert source.url is None
        assert source.external_id is None


class TestCurateDeliverables:
    def test_keeps_real_deliverables_and_filters_junk(self) -> None:
        items = [
            DeliverableItem(name="kpi_report.md", path_or_url="/out/kpi_report.md", kind="report"),
            DeliverableItem(
                name="Fix retry loop",
                path_or_url="https://github.com/org/repo/pull/42",
                kind="pr",
            ),
            DeliverableItem(name="design.md", path_or_url="docs/design.md", kind="doc"),
            DeliverableItem(name="metrics.csv", path_or_url="exports/metrics.csv", kind="export"),
            DeliverableItem(name="worker.log", path_or_url="/tmp/worker.log", kind="file"),
            DeliverableItem(name="partial.tmp", path_or_url="/work/partial.tmp", kind="file"),
            DeliverableItem(name="mod.pyc", path_or_url="pkg/mod.pyc", kind="file"),
            DeliverableItem(name="config.bak", path_or_url="/work/config.bak", kind="file"),
            DeliverableItem(
                name="debug_trace.json", path_or_url="/work/debug_trace.json", kind="file"
            ),
            DeliverableItem(
                name="scratch_notes.md", path_or_url="/work/scratch_notes.md", kind="doc"
            ),
            DeliverableItem(
                name="transitions.cpython-312.pyc",
                path_or_url="omnigent/__pycache__/transitions.cpython-312.pyc",
                kind="file",
            ),
            DeliverableItem(
                name="lastfailed",
                path_or_url=".pytest_cache/v/cache/lastfailed",
                kind="file",
            ),
            DeliverableItem(
                name="index.js",
                path_or_url="web/node_modules/pkg/index.js",
                kind="file",
            ),
        ]

        curated = curate_deliverables(items)
        assert [d.name for d in curated] == [
            "kpi_report.md",
            "Fix retry loop",
            "design.md",
            "metrics.csv",
        ]

    def test_filters_junk_in_path_even_when_name_is_clean(self) -> None:
        items = [
            DeliverableItem(name="Summary", path_or_url="/work/debug_summary.txt", kind="report"),
            DeliverableItem(name="Trace", path_or_url="artifacts/run.log", kind="file"),
            DeliverableItem(name="Final report", path_or_url="artifacts/final.pdf", kind="report"),
        ]
        curated = curate_deliverables(items)
        assert [d.name for d in curated] == ["Final report"]


class TestSubtaskValidation:
    def test_rejects_lone_restating_subtask_exact_spec_example(self) -> None:
        with pytest.raises(RestatingSubtaskError) as exc_info:
            validate_subtask_not_restating_parent(
                "Find KPI 3 violations and address them",
                "Find and address KPI 3 violations",
                existing_sibling_count=0,
            )
        assert exc_info.value.parent_title == "Find KPI 3 violations and address them"
        assert exc_info.value.child_title == "Find and address KPI 3 violations"
        assert "2 distinct concrete steps" in exc_info.value.reason

    def test_accepts_concrete_distinct_first_subtask(self) -> None:
        validate_subtask_not_restating_parent(
            "Find KPI 3 violations and address them",
            "Query dashboard metrics to rank top 3 error classes",
            existing_sibling_count=0,
        )

    def test_rejects_empty_or_stopword_only_subtask(self) -> None:
        with pytest.raises(RestatingSubtaskError):
            validate_subtask_not_restating_parent(
                "Investigate latency spike",
                "the and for of",
                existing_sibling_count=0,
            )

    def test_rejects_parent_subset_of_child_high_overlap(self) -> None:
        with pytest.raises(RestatingSubtaskError):
            validate_subtask_not_restating_parent(
                "Fix checkout timeout bug",
                "Fix checkout timeout bug quickly",
                existing_sibling_count=0,
            )

    def test_accepts_distinct_child_when_siblings_exist_but_rejects_exact_duplicate(self) -> None:
        validate_subtask_not_restating_parent(
            "Find KPI 3 violations and address them",
            "Address KPI 3 violations in runner",
            existing_sibling_count=1,
        )
        with pytest.raises(RestatingSubtaskError):
            validate_subtask_not_restating_parent(
                "Find KPI 3 violations and address them",
                "  find kpi 3 violations and address them  ",
                existing_sibling_count=2,
            )


class TestFormFactorTransitions:
    def test_escalate_inline_to_task_and_idempotency(self) -> None:
        store = InMemoryTransitionStore()
        service = FormFactorTransitionService(store)
        source = TaskSourceAttribution(
            kind=TaskSourceKind.GITHUB_PR,
            url="https://github.com/org/repo/pull/101",
            label="PR #101",
            external_id="101",
        )

        first = service.escalate_inline_to_task(
            agent_id="agent_1",
            origin_session_id="sess_1",
            title="Review PR #101 error handling",
            description="Check retry boundaries and add tests.",
            goal_id="goal_reliability",
            source=source,
            priority="high",
            target_date="2027-01-15",
            idempotency_key="turn_42",
        )
        assert first.kind is TransitionKind.INLINE_TO_TASK
        assert first.source_form is FormFactor.INLINE
        assert first.target_form is FormFactor.TASK
        assert first.source_id == "sess_1"
        assert first.goal_id == "goal_reliability"
        assert first.archived_source is False
        assert "\n" not in first.notice
        assert "Review PR #101 error handling" in first.notice

        task = store.get_task(first.target_id)
        assert task is not None
        assert task.source == source
        assert task.goal_id == "goal_reliability"
        assert task.target_date == "2027-01-15"
        assert task.priority == "high"
        assert task.origin_session_id == "sess_1"

        # Retry with the same service instance -> idempotent, zero duplicate rows.
        retry_same = service.escalate_inline_to_task(
            agent_id="agent_1",
            origin_session_id="sess_1",
            title="Review PR #101 error handling",
            goal_id="goal_reliability",
            idempotency_key="turn_42",
        )
        assert retry_same.target_id == first.target_id

        # Retry with a fresh service instance over the same store -> still idempotent.
        fresh_service = FormFactorTransitionService(store)
        retry_fresh = fresh_service.escalate_inline_to_task(
            agent_id="agent_1",
            origin_session_id="sess_1",
            title="Review PR #101 error handling",
            goal_id="goal_reliability",
            idempotency_key="turn_42",
        )
        assert retry_fresh.target_id == first.target_id
        assert len(store.active_tasks()) == 1

    def test_create_subtask_enforces_restating_validation(self) -> None:
        store = InMemoryTransitionStore()
        service = FormFactorTransitionService(store)
        res = service.escalate_inline_to_task(
            agent_id="agent_1",
            origin_session_id="sess_2",
            title="Find KPI 3 violations and address them",
            goal_id="goal_kpi3",
            target_date="2027-02-01",
        )

        with pytest.raises(RestatingSubtaskError):
            service.create_subtask(
                res.target_id,
                title="Find and address KPI 3 violations",
            )
        assert store.list_child_tasks(res.target_id) == []

        child = service.create_subtask(
            res.target_id,
            title="Query dashboard metrics to rank top 3 error classes",
        )
        assert child.parent_task_id == res.target_id
        assert child.goal_id == "goal_kpi3"
        assert child.target_date == "2027-02-01"
        assert len(store.list_child_tasks(res.target_id)) == 1

    def test_scale_up_task_to_project_migrates_open_children_and_retires_source(self) -> None:
        store = InMemoryTransitionStore()
        service = FormFactorTransitionService(store)

        parent = service.escalate_inline_to_task(
            agent_id="agent_1",
            origin_session_id="sess_3",
            title="Reduce mid-session errors below 1%",
            goal_id="goal_kpi3",
            target_date="2027-03-01",
        )
        open_child_1 = service.create_subtask(
            parent.target_id,
            title="Query dashboard metrics to rank top 3 error classes",
        )
        open_child_2 = service.create_subtask(
            parent.target_id,
            title="Patch runner disconnect recovery path",
        )
        done_child = service.create_subtask(
            parent.target_id,
            title="Confirm baseline error rate",
        )
        store.update_task(done_child.id, status="done")

        scaled = service.scale_up_task_to_project(
            parent.target_id,
            project_name="KPI 3 Reliability Initiative",
            owner_user_id="user_1",
            inherited_skills=("kpi-triage", "runner-debug"),
            inherited_memory_scope="agent:agent_1",
        )

        assert scaled.kind is TransitionKind.TASK_TO_PROJECT
        assert scaled.source_form is FormFactor.TASK
        assert scaled.target_form is FormFactor.PROJECT
        assert scaled.source_id == parent.target_id
        assert scaled.goal_id == "goal_kpi3"
        assert scaled.archived_source is True
        assert set(scaled.migrated_child_ids) == {open_child_1.id, open_child_2.id}

        project = store.get_project(scaled.target_id)
        assert project is not None
        assert project.name == "KPI 3 Reliability Initiative"
        assert project.goal_id == "goal_kpi3"
        assert project.target_date == "2027-03-01"
        assert project.inherited_skills == ("kpi-triage", "runner-debug")
        assert project.inherited_memory_scope == "agent:agent_1"
        assert project.source_task_id == parent.target_id

        # Source task is marked non-active (zero duplicate active rows).
        source_task = store.get_task(parent.target_id)
        assert source_task is not None
        assert source_task.status == "scaled_up"
        assert source_task.scaled_project_id == project.id
        assert source_task.is_active is False

        # Open children migrated to project with preserved history; done child stays untouched.
        project_tasks = store.list_project_tasks(project.id)
        assert {t.id for t in project_tasks} == {open_child_1.id, open_child_2.id}
        for child in project_tasks:
            assert child.parent_task_id is None
            assert child.goal_id == "goal_kpi3"
            assert any(project.id in entry for entry in child.history)

        assert store.get_task(done_child.id).project_id is None  # type: ignore[union-attr]
        assert {t.id for t in store.active_tasks()} == {open_child_1.id, open_child_2.id}
        assert len(store.active_projects()) == 1

    def test_fold_project_to_task_requires_confirmation_then_folds_cleanly(self) -> None:
        store = InMemoryTransitionStore()
        service = FormFactorTransitionService(store)

        parent = service.escalate_inline_to_task(
            agent_id="agent_1",
            origin_session_id="sess_4",
            title="Harden release pipeline",
            goal_id="goal_release",
            target_date="2027-04-01",
        )
        child = service.create_subtask(
            parent.target_id,
            title="Add smoke check for package signing",
        )
        scaled = service.scale_up_task_to_project(
            parent.target_id,
            owner_user_id="user_1",
        )
        project_id = scaled.target_id

        # Unconfirmed fold MUST raise ConfirmationRequiredError with zero mutations.
        with pytest.raises(ConfirmationRequiredError) as exc_info:
            service.fold_project_to_task(
                project_id,
                target_agent_id="agent_1",
                confirmed_by_user=False,
            )

        err = exc_info.value
        assert err.project_id == project_id
        assert err.open_task_count == 1
        assert err.question == (
            "Fold active project 'Harden release pipeline' (1 open items) back into a single task?"
        )

        # Verify ZERO state mutations happened on refusal.
        project_before = store.get_project(project_id)
        assert project_before is not None
        assert project_before.is_active is True
        assert project_before.folded_into_task_id is None
        assert {t.id for t in store.active_tasks()} == {child.id}
        assert len(store.active_projects()) == 1

        # Confirmed fold creates one task, archives the project, and leaves zero duplicates.
        folded = service.fold_project_to_task(
            project_id,
            target_agent_id="agent_1",
            confirmed_by_user=True,
        )
        assert folded.kind is TransitionKind.PROJECT_TO_TASK
        assert folded.source_form is FormFactor.PROJECT
        assert folded.target_form is FormFactor.TASK
        assert folded.source_id == project_id
        assert folded.goal_id == "goal_release"
        assert folded.archived_source is True
        assert folded.migrated_child_ids == (child.id,)

        project_after = store.get_project(project_id)
        assert project_after is not None
        assert project_after.status == "archived"
        assert project_after.folded_into_task_id == folded.target_id

        folded_task = store.get_task(folded.target_id)
        assert folded_task is not None
        assert folded_task.goal_id == "goal_release"
        assert folded_task.target_date == "2027-04-01"
        assert "Add smoke check for package signing" in folded_task.description
        assert any(project_id in entry for entry in folded_task.history)

        assert store.get_task(child.id).is_active is False  # type: ignore[union-attr]
        assert [t.id for t in store.active_tasks()] == [folded.target_id]
        assert store.active_projects() == []

    def test_simplify_task_to_inline_preserves_history_and_closes_task(self) -> None:
        store = InMemoryTransitionStore()
        service = FormFactorTransitionService(store)

        res = service.escalate_inline_to_task(
            agent_id="agent_1",
            origin_session_id="sess_5",
            title="Check weekly deploy cadence",
            goal_id="goal_ops",
        )
        simplified = service.simplify_task_to_inline(
            res.target_id,
            target_session_id="sess_5",
            summary="Answered directly in chat: deploys run every Tuesday.",
        )

        assert simplified.kind is TransitionKind.TASK_TO_INLINE
        assert simplified.source_form is FormFactor.TASK
        assert simplified.target_form is FormFactor.INLINE
        assert simplified.source_id == res.target_id
        assert simplified.target_id == "sess_5"
        assert simplified.goal_id == "goal_ops"
        assert simplified.archived_source is True

        task = store.get_task(res.target_id)
        assert task is not None
        assert task.status == "folded_inline"
        assert task.is_active is False
        assert any(
            "Answered directly in chat: deploys run every Tuesday." in entry
            for entry in task.history
        )
        assert store.active_tasks() == []
