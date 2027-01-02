"""Tests for typed form-factor transitions, deliverable curation, and sub-task validation."""

from __future__ import annotations

import pytest

from omnigent.omni_agents.transitions import (
    ArtifactKind,
    ConfirmationRequiredError,
    DeliverableItem,
    FormFactor,
    FormFactorTransitionService,
    InMemoryTransitionStore,
    RestatingSubtaskError,
    SubtaskStepMetadata,
    SubtaskStepRole,
    TaskSourceAttribution,
    TaskSourceKind,
    TransitionKind,
    curate_deliverables,
    validate_subtask_structure,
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
    def test_filters_strictly_on_typed_artifact_kind_not_filenames(self) -> None:
        items = [
            DeliverableItem(
                name="kpi_report.md",
                path_or_url="/out/kpi_report.md",
                kind="report",
                artifact_kind=ArtifactKind.DELIVERABLE,
            ),
            DeliverableItem(
                name="Fix retry loop",
                path_or_url="https://github.com/org/repo/pull/42",
                kind="pr",
            ),
            DeliverableItem(
                name="debug_incident.log",
                path_or_url="/out/debug_incident.log",
                kind="file",
                artifact_kind=ArtifactKind.DELIVERABLE,
            ),
            DeliverableItem(
                name="scratch_notes.md",
                path_or_url="/work/scratch_notes.md",
                kind="doc",
                artifact_kind=ArtifactKind.SCRATCH,
            ),
            DeliverableItem(
                name="Final report",
                path_or_url="artifacts/final.pdf",
                kind="report",
                artifact_kind=ArtifactKind.SCRATCH,
            ),
            DeliverableItem(
                name="   ",
                path_or_url="/out/unnamed.md",
                kind="doc",
                artifact_kind=ArtifactKind.DELIVERABLE,
            ),
        ]

        curated = curate_deliverables(items)
        assert [d.name for d in curated] == [
            "kpi_report.md",
            "Fix retry loop",
            "debug_incident.log",
        ]


class TestSubtaskValidation:
    def test_rejects_restating_role_and_missing_metadata(self) -> None:
        with pytest.raises(RestatingSubtaskError) as exc_info:
            validate_subtask_structure(
                "task_parent",
                "Find KPI 3 violations and address them",
                "Step A",
                SubtaskStepMetadata(step_key="step_a", role=SubtaskStepRole.RESTATES_PARENT),
            )
        assert exc_info.value.parent_title == "Find KPI 3 violations and address them"
        assert "2 distinct concrete steps" in exc_info.value.reason

        with pytest.raises(RestatingSubtaskError):
            validate_subtask_structure(
                "task_parent",
                "Find KPI 3 violations and address them",
                "Query dashboard metrics",
                None,
            )

    def test_accepts_distinct_step_and_delegated_owner_regardless_of_title_words(self) -> None:
        validated = validate_subtask_structure(
            "task_parent",
            "Find KPI 3 violations and address them",
            "Find KPI 3 violations in runner",
            SubtaskStepMetadata(
                step_key="rank_error_classes",
                role=SubtaskStepRole.DISTINCT_STEP,
                planned_step_count=2,
            ),
        )
        assert validated.step_key == "rank_error_classes"

        delegated = validate_subtask_structure(
            "task_parent",
            "Find KPI 3 violations and address them",
            "Delegate KPI 3 audit",
            SubtaskStepMetadata(
                step_key="delegate_audit",
                role=SubtaskStepRole.DELEGATED_OWNER,
                planned_step_count=1,
            ),
        )
        assert delegated.role is SubtaskStepRole.DELEGATED_OWNER

    def test_rejects_lone_non_delegated_step_and_duplicate_step_keys(self) -> None:
        with pytest.raises(RestatingSubtaskError):
            validate_subtask_structure(
                "task_parent",
                "Fix checkout timeout bug",
                "Single wrapper step",
                SubtaskStepMetadata(
                    step_key="only_step",
                    role=SubtaskStepRole.DISTINCT_STEP,
                    planned_step_count=1,
                ),
            )

        with pytest.raises(RestatingSubtaskError):
            validate_subtask_structure(
                "task_parent",
                "Fix checkout timeout bug",
                "Re-run step 1",
                SubtaskStepMetadata(step_key="step_1", role=SubtaskStepRole.DISTINCT_STEP),
                existing_sibling_step_keys={"step_1"},
            )

        with pytest.raises(RestatingSubtaskError):
            validate_subtask_structure(
                "task_parent",
                "Fix checkout timeout bug",
                "Empty key",
                SubtaskStepMetadata(step_key="   "),
            )

        with pytest.raises(RestatingSubtaskError):
            validate_subtask_structure(
                "task_parent",
                "Fix checkout timeout bug",
                "Same id as parent",
                SubtaskStepMetadata(step_key="task_parent"),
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
                step_metadata=SubtaskStepMetadata(
                    step_key="restate",
                    role=SubtaskStepRole.RESTATES_PARENT,
                ),
            )
        assert store.list_child_tasks(res.target_id) == []

        child = service.create_subtask(
            res.target_id,
            title="Query dashboard metrics to rank top 3 error classes",
            step_metadata=SubtaskStepMetadata(
                step_key="rank_top_3_error_classes",
                role=SubtaskStepRole.DISTINCT_STEP,
                planned_step_count=2,
            ),
        )
        assert child.parent_task_id == res.target_id
        assert child.step_key == "rank_top_3_error_classes"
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
            step_metadata=SubtaskStepMetadata(step_key="rank_errors", planned_step_count=3),
        )
        open_child_2 = service.create_subtask(
            parent.target_id,
            title="Patch runner disconnect recovery path",
            step_metadata=SubtaskStepMetadata(step_key="patch_disconnect", planned_step_count=3),
        )
        done_child = service.create_subtask(
            parent.target_id,
            title="Confirm baseline error rate",
            step_metadata=SubtaskStepMetadata(step_key="baseline_rate", planned_step_count=3),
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
            step_metadata=SubtaskStepMetadata(step_key="smoke_signing", planned_step_count=2),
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
