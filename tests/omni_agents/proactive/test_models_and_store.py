"""Contracts for proactive records, the store, and the system-notice adapter."""

from __future__ import annotations

from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from omnigent.db.db_models import workspace_scope
from omnigent.omni_agents.proactive.models import (
    AgentShape,
    CategoryDiscoveryRecord,
    CategoryDiscoveryState,
    DiscoveredCategorySignal,
    DomainScopeConfig,
    LiveWatchKind,
    LiveWatchRecord,
    LiveWatchState,
    ProactiveSystemNotice,
    SourceReadError,
    SweepErrorCode,
    SweepOutcomeRecord,
    SystemNoticeKind,
    normalize_category_key,
)
from omnigent.omni_agents.proactive.notices import (
    InMemorySystemNoticeSink,
    emit_sweep_error_notice,
    error_code_to_notice_kind,
)
from omnigent.omni_agents.proactive.store import ProactiveStore
from omnigent.omni_agents.proactive.tables import SqlSweepOutcome


def _sweep(run_id: str = "run-1", **overrides: object) -> SweepOutcomeRecord:
    fields: dict[str, object] = {
        "id": uuid4().hex,
        "run_id": run_id,
        "scheduled_task_id": "task-1",
        "agent_id": "agent-1",
        "items_found": 3,
        "recorded_at": 1_000,
    }
    fields.update(overrides)
    return SweepOutcomeRecord(**fields)  # type: ignore[arg-type]


def _watch(watch_id: str = "watch-1", **overrides: object) -> LiveWatchRecord:
    fields: dict[str, object] = {
        "id": watch_id,
        "agent_id": "agent-1",
        "kind": LiveWatchKind.INCIDENT,
        "target_ref": "incident:123",
        "source": "pagerduty",
        "title": "Checkout latency",
        "created_at": 1_000,
    }
    fields.update(overrides)
    return LiveWatchRecord(**fields)  # type: ignore[arg-type]


def _discovery(name: str = "Billing  Exports", **overrides: object) -> CategoryDiscoveryRecord:
    fields: dict[str, object] = {
        "id": uuid4().hex,
        "agent_id": "agent-1",
        "category_key": normalize_category_key(name),
        "category_name": name,
        "source": "sweep",
        "one_line_ask": "Adopt billing exports as a goal?",
        "created_at": 1_000,
    }
    fields.update(overrides)
    return CategoryDiscoveryRecord(**fields)  # type: ignore[arg-type]


@pytest.fixture
def store(tmp_path) -> ProactiveStore:
    return ProactiveStore(f"sqlite:///{tmp_path / 'proactive.db'}")


# Enum contracts


def test_enum_values_match_the_published_contracts() -> None:
    assert {s.value for s in AgentShape} == {
        "personal_chief_of_staff",
        "operational_specialist",
        "mission_owner",
    }
    assert {c.value for c in SweepErrorCode} == {
        "auth_required",
        "connector_missing",
        "rate_limited",
        "host_offline",
        "budget_exhausted",
        "timeout",
        "incomplete",
        "execution_failed",
    }
    assert {k.value for k in SystemNoticeKind} == {
        "budget_paused",
        "host_offline",
        "connector_auth",
        "stalled_chat",
        "setup_warning",
        "automation_error",
    }
    assert {k.value for k in LiveWatchKind} == {"incident", "rollout", "ramp", "pr_ci", "custom"}
    assert {s.value for s in LiveWatchState} == {"active", "resolved", "expired", "canceled"}
    assert {s.value for s in CategoryDiscoveryState} == {
        "investigating",
        "proposed",
        "adopted",
        "declined",
        "dismissed",
    }


# Sweep outcome validators


def test_sweep_items_found_must_be_non_negative() -> None:
    with pytest.raises(ValidationError):
        _sweep(items_found=-1)
    assert _sweep(items_found=0).items_found == 0


def test_sweep_record_is_frozen() -> None:
    record = _sweep()
    with pytest.raises(ValidationError):
        record.items_found = 9  # type: ignore[misc]


def test_sweep_source_failure_carries_typed_error_code() -> None:
    failed = SourceReadError(source="gmail", error_code=SweepErrorCode.AUTH_REQUIRED)
    record = _sweep(sources_failed=(failed,))
    assert record.sources_failed[0].error_code is SweepErrorCode.AUTH_REQUIRED
    with pytest.raises(ValidationError):
        SourceReadError(source="gmail", error_code="not-a-code")  # type: ignore[arg-type]


def test_discovered_category_signal_defaults() -> None:
    signal = DiscoveredCategorySignal(category_name="Ramps", source="rollouts")
    assert signal.recurrence_count == 1
    assert signal.evidence_refs == ()


# Live watch validators


@pytest.mark.parametrize("interval", [15, 60, 120])
def test_live_watch_interval_accepts_the_two_minute_ceiling(interval: int) -> None:
    assert _watch(check_interval_seconds=interval).check_interval_seconds == interval


@pytest.mark.parametrize("interval", [14, 121, 600])
def test_live_watch_interval_rejects_values_outside_fifteen_to_two_minutes(interval: int) -> None:
    with pytest.raises(ValidationError):
        _watch(check_interval_seconds=interval)


@pytest.mark.parametrize("ttl", [59, 604_801])
def test_live_watch_ttl_bounds(ttl: int) -> None:
    with pytest.raises(ValidationError):
        _watch(ttl_seconds=ttl)


def test_live_watch_defaults_to_active() -> None:
    watch = _watch()
    assert watch.state is LiveWatchState.ACTIVE
    assert watch.check_interval_seconds == 60
    assert watch.ttl_seconds == 86_400


# Category discovery validators


def test_one_line_ask_accepts_exactly_180_characters() -> None:
    assert len(_discovery(one_line_ask="x" * 180).one_line_ask) == 180


@pytest.mark.parametrize("ask", ["x" * 181, "first line\nsecond", "carriage\rreturn", ""])
def test_one_line_ask_rejects_long_multiline_or_empty(ask: str) -> None:
    with pytest.raises(ValidationError):
        _discovery(one_line_ask=ask)


def test_category_key_must_be_normalized() -> None:
    with pytest.raises(ValidationError):
        _discovery(category_key="Billing Exports")
    assert _discovery(category_key="billing exports").category_key == "billing exports"


def test_recurrence_count_is_at_least_one() -> None:
    with pytest.raises(ValidationError):
        _discovery(recurrence_count=0)


def test_normalize_category_key_collapses_whitespace_and_casefolds() -> None:
    assert normalize_category_key("  Billing \t Exports  ") == "billing exports"
    assert normalize_category_key("Straße") == "strasse"


def test_discovery_defaults_are_read_only_and_investigating() -> None:
    record = _discovery()
    assert record.state is CategoryDiscoveryState.INVESTIGATING
    assert record.read_only_enforced is True


# Domain scope validator


def test_explicit_personal_sources_require_a_personal_shape() -> None:
    with pytest.raises(ValidationError):
        DomainScopeConfig(
            agent_id="agent-1",
            shape=AgentShape.OPERATIONAL_SPECIALIST,
            explicit_personal_sources=("personal-mail",),
            updated_at=1,
        )
    scope = DomainScopeConfig(
        agent_id="agent-1",
        shape=AgentShape.PERSONAL_CHIEF_OF_STAFF,
        explicit_personal_sources=("personal-mail",),
        updated_at=1,
    )
    assert scope.explicit_personal_sources == ("personal-mail",)


# Store: sweep outcomes


def test_sweep_upsert_creates_then_replaces_the_same_run(store: ProactiveStore) -> None:
    first = store.upsert_sweep_outcome(_sweep("run-1", items_found=1))
    replay = store.upsert_sweep_outcome(_sweep("run-1", items_found=5, summary="retried"))

    assert replay.id == first.id
    assert replay.items_found == 5
    assert replay.summary == "retried"
    assert store.get_sweep_outcome_by_run("run-1") == replay
    assert len(store.list_sweep_outcomes()) == 1


def test_sweep_round_trips_nested_typed_fields(store: ProactiveStore) -> None:
    record = _sweep(
        "run-typed",
        error_code=SweepErrorCode.RATE_LIMITED,
        goal_id="goal-9",
        tasks_filed=("task-a",),
        sources_read=("slack", "github"),
        sources_failed=(SourceReadError(source="jira", error_code=SweepErrorCode.TIMEOUT),),
        categories_discovered=(
            DiscoveredCategorySignal(category_name="Ramps", source="rollouts", recurrence_count=2),
        ),
    )
    stored = store.upsert_sweep_outcome(record)
    loaded = store.get_sweep_outcome_by_run("run-typed")
    assert loaded == stored
    assert loaded is not None
    assert loaded.error_code is SweepErrorCode.RATE_LIMITED
    assert loaded.sources_failed[0].error_code is SweepErrorCode.TIMEOUT
    assert loaded.categories_discovered[0].recurrence_count == 2


def test_sweep_list_is_newest_first_filtered_and_limited(store: ProactiveStore) -> None:
    store.upsert_sweep_outcome(_sweep("r1", recorded_at=1))
    store.upsert_sweep_outcome(_sweep("r2", recorded_at=3, goal_id="g1"))
    store.upsert_sweep_outcome(_sweep("r3", recorded_at=2, scheduled_task_id="task-2"))

    assert [r.run_id for r in store.list_sweep_outcomes()] == ["r2", "r3", "r1"]
    assert [r.run_id for r in store.list_sweep_outcomes(limit=2)] == ["r2", "r3"]
    assert [r.run_id for r in store.list_sweep_outcomes(goal_id="g1")] == ["r2"]
    assert [r.run_id for r in store.list_sweep_outcomes(scheduled_task_id="task-2")] == ["r3"]
    assert store.list_sweep_outcomes(agent_id="someone-else") == []


def test_sweep_list_rejects_a_non_positive_limit(store: ProactiveStore) -> None:
    with pytest.raises(ValueError):
        store.list_sweep_outcomes(limit=0)


def test_sweep_run_id_is_unique_at_the_database_level(store: ProactiveStore) -> None:
    store.upsert_sweep_outcome(_sweep("dup"))
    with Session(store._engine) as session, pytest.raises(IntegrityError):
        session.add(
            SqlSweepOutcome(
                id=uuid4().hex,
                workspace_id=0,
                run_id="dup",
                scheduled_task_id="task-1",
                agent_id="agent-1",
                items_found=0,
                tasks_filed=[],
                sources_read=[],
                sources_failed=[],
                summary="",
                categories_discovered=[],
                recorded_at=1,
            )
        )
        session.commit()


# Store: live watches


def test_live_watch_create_and_get(store: ProactiveStore) -> None:
    watch = _watch(goal_id="g1", task_id="t1", check_interval_seconds=90)
    store.create_live_watch(watch)
    assert store.get_live_watch("watch-1") == watch
    assert store.get_live_watch("missing") is None


def test_live_watch_list_filters_by_goal_and_state(store: ProactiveStore) -> None:
    store.create_live_watch(_watch("w1", goal_id="g1"))
    store.create_live_watch(_watch("w2", goal_id="g1"))
    store.create_live_watch(_watch("w3", goal_id="g2"))
    store.transition_live_watch("w2", LiveWatchState.RESOLVED, resolved_at=5)

    assert {w.id for w in store.list_live_watches(goal_id="g1")} == {"w1", "w2"}
    assert [w.id for w in store.list_live_watches(goal_id="g1", state=LiveWatchState.ACTIVE)] == [
        "w1"
    ]
    assert {w.id for w in store.list_live_watches(state=LiveWatchState.ACTIVE)} == {"w1", "w3"}


def test_record_check_counts_only_active_watches(store: ProactiveStore) -> None:
    store.create_live_watch(_watch("w1"))
    assert store.record_live_watch_check("w1", checked_at=10) is True
    assert store.record_live_watch_check("w1", checked_at=20) is True

    watch = store.get_live_watch("w1")
    assert watch is not None
    assert watch.check_count == 2
    assert watch.last_checked_at == 20

    store.transition_live_watch("w1", LiveWatchState.RESOLVED, resolved_at=30)
    assert store.record_live_watch_check("w1", checked_at=40) is False
    assert store.record_live_watch_check("missing", checked_at=40) is False


def test_transition_is_idempotent_and_keeps_the_first_resolution(store: ProactiveStore) -> None:
    store.create_live_watch(_watch("w1"))
    assert store.transition_live_watch(
        "w1", LiveWatchState.RESOLVED, resolution_summary="rolled back", resolved_at=50
    )
    assert not store.transition_live_watch(
        "w1", LiveWatchState.RESOLVED, resolution_summary="second try", resolved_at=60
    )
    assert not store.transition_live_watch("w1", LiveWatchState.EXPIRED)

    watch = store.get_live_watch("w1")
    assert watch is not None
    assert watch.state is LiveWatchState.RESOLVED
    assert watch.resolution_summary == "rolled back"
    assert watch.resolved_at == 50


def test_transition_defaults_resolved_at_to_now(store: ProactiveStore) -> None:
    store.create_live_watch(_watch("w1"))
    store.transition_live_watch("w1", LiveWatchState.CANCELED)
    watch = store.get_live_watch("w1")
    assert watch is not None
    assert watch.resolved_at is not None


def test_transition_back_to_active_is_refused(store: ProactiveStore) -> None:
    store.create_live_watch(_watch("w1"))
    with pytest.raises(ValueError):
        store.transition_live_watch("w1", LiveWatchState.ACTIVE)


# Store: category discoveries


def test_discovery_create_and_lookup_by_normalized_key(store: ProactiveStore) -> None:
    created = store.create_category_discovery(_discovery("Billing  Exports"))
    assert created.category_key == "billing exports"
    assert store.get_category_discovery(created.id) == created
    assert store.get_category_discovery_by_key("agent-1", "  BILLING exports ") == created
    assert store.get_category_discovery_by_key("agent-2", "billing exports") is None


def test_rediscovering_a_category_returns_the_existing_record(store: ProactiveStore) -> None:
    first = store.create_category_discovery(_discovery("Ramps"))
    again = store.create_category_discovery(_discovery("RAMPS", one_line_ask="Ask again?"))

    assert again.id == first.id
    assert again.one_line_ask == first.one_line_ask
    assert len(store.list_category_discoveries()) == 1


def test_discovery_unique_key_holds_at_the_database_level(store: ProactiveStore) -> None:
    store.create_category_discovery(_discovery("Ramps"))
    # The store's idempotent path leaves one row; a bare duplicate insert must fail.
    with store._engine.begin() as conn, pytest.raises(IntegrityError):
        conn.exec_driver_sql(
            "INSERT INTO omni_category_discoveries (id, workspace_id, agent_id, category_key, "
            "category_name, source, evidence_refs, recurrence_count, state, read_only_enforced, "
            "one_line_ask, created_at) VALUES ('dup', 0, 'agent-1', 'ramps', 'Ramps', 'x', "
            "'[]', 1, 'investigating', 1, 'Ask?', 1)"
        )


def test_discovery_update_changes_only_given_fields(store: ProactiveStore) -> None:
    created = store.create_category_discovery(_discovery("Ramps"))
    updated = store.update_category_discovery(
        created.id,
        state=CategoryDiscoveryState.PROPOSED,
        investigation_task_id="task-9",
        asked_at=100,
    )
    assert updated.state is CategoryDiscoveryState.PROPOSED
    assert updated.investigation_task_id == "task-9"
    assert updated.asked_at == 100
    assert updated.one_line_ask == created.one_line_ask

    cleared = store.update_category_discovery(created.id, investigation_task_id=None)
    assert cleared.investigation_task_id is None
    assert cleared.state is CategoryDiscoveryState.PROPOSED


def test_discovery_update_of_unknown_id_raises(store: ProactiveStore) -> None:
    with pytest.raises(KeyError):
        store.update_category_discovery("nope", state=CategoryDiscoveryState.DECLINED)


def test_discovery_list_filters_by_state(store: ProactiveStore) -> None:
    a = store.create_category_discovery(_discovery("Alpha"))
    store.create_category_discovery(_discovery("Beta"))
    store.update_category_discovery(
        a.id, state=CategoryDiscoveryState.ADOPTED, adopted_goal_id="g"
    )

    adopted = store.list_category_discoveries(state=CategoryDiscoveryState.ADOPTED)
    assert [r.category_name for r in adopted] == ["Alpha"]
    assert len(store.list_category_discoveries(agent_id="agent-1")) == 2


# Store: domain scopes


def test_domain_scope_upsert_replaces_and_reads_back(store: ProactiveStore) -> None:
    store.upsert_domain_scope(
        DomainScopeConfig(
            agent_id="agent-1",
            shape=AgentShape.MISSION_OWNER,
            allowed_sources=("github",),
            updated_at=1,
        )
    )
    store.upsert_domain_scope(
        DomainScopeConfig(
            agent_id="agent-1",
            shape=AgentShape.OPERATIONAL_SPECIALIST,
            allowed_sources=("github", "jira"),
            updated_at=2,
        )
    )
    scope = store.get_domain_scope("agent-1")
    assert scope is not None
    assert scope.shape is AgentShape.OPERATIONAL_SPECIALIST
    assert scope.allowed_sources == ("github", "jira")
    assert scope.updated_at == 2
    assert store.get_domain_scope("agent-404") is None


# Workspace isolation


def test_records_are_isolated_by_workspace(store: ProactiveStore) -> None:
    with workspace_scope(1):
        store.upsert_sweep_outcome(_sweep("shared-run", workspace_id=1))
        store.create_live_watch(_watch("w-ws1", workspace_id=1))
        assert store.get_sweep_outcome_by_run("shared-run") is not None

    assert store.get_sweep_outcome_by_run("shared-run") is None
    assert store.list_sweep_outcomes() == []
    assert store.get_live_watch("w-ws1") is None

    with workspace_scope(1):
        assert store.get_live_watch("w-ws1") is not None


def test_a_record_for_another_workspace_is_refused(store: ProactiveStore) -> None:
    with pytest.raises(ValueError):
        store.upsert_sweep_outcome(_sweep(workspace_id=7))
    with pytest.raises(ValueError):
        store.create_live_watch(_watch(workspace_id=7))


# Notices


@pytest.mark.parametrize(
    ("code", "kind"),
    [
        (SweepErrorCode.AUTH_REQUIRED, SystemNoticeKind.CONNECTOR_AUTH),
        (SweepErrorCode.CONNECTOR_MISSING, SystemNoticeKind.SETUP_WARNING),
        (SweepErrorCode.BUDGET_EXHAUSTED, SystemNoticeKind.BUDGET_PAUSED),
        (SweepErrorCode.HOST_OFFLINE, SystemNoticeKind.HOST_OFFLINE),
        (SweepErrorCode.RATE_LIMITED, SystemNoticeKind.AUTOMATION_ERROR),
        (SweepErrorCode.TIMEOUT, SystemNoticeKind.AUTOMATION_ERROR),
        (SweepErrorCode.INCOMPLETE, SystemNoticeKind.AUTOMATION_ERROR),
        (SweepErrorCode.EXECUTION_FAILED, SystemNoticeKind.AUTOMATION_ERROR),
    ],
)
def test_error_code_maps_to_notice_kind(code: SweepErrorCode, kind: SystemNoticeKind) -> None:
    assert error_code_to_notice_kind(code) is kind


def test_sink_deduplicates_by_workspace_and_key() -> None:
    sink = InMemorySystemNoticeSink()
    notice = ProactiveSystemNotice(
        dedupe_key="k1",
        kind=SystemNoticeKind.AUTOMATION_ERROR,
        agent_id="a",
        title="t",
        detail="d",
        created_at=1,
    )
    other_workspace = notice.model_copy(update={"workspace_id": 2})

    assert sink.emit(notice) is True
    assert sink.emit(notice) is False
    assert sink.emit(other_workspace) is True
    assert len(sink.list_notices(agent_id="a")) == 2
    assert sink.list_notices(agent_id="nobody") == []


def test_resolve_lets_a_recurrence_surface_again() -> None:
    sink = InMemorySystemNoticeSink()
    notice = ProactiveSystemNotice(
        dedupe_key="k1",
        kind=SystemNoticeKind.SETUP_WARNING,
        agent_id="a",
        title="t",
        detail="d",
        created_at=1,
    )
    sink.emit(notice)
    assert sink.resolve("k1") is True
    assert sink.resolve("k1") is False
    assert sink.emit(notice) is True


def test_run_level_error_emits_one_deduplicated_notice() -> None:
    sink = InMemorySystemNoticeSink()
    first = emit_sweep_error_notice(
        sink,
        _sweep("r1", error_code=SweepErrorCode.AUTH_REQUIRED, summary="token expired"),
        action_url="https://example.invalid/connectors",
    )
    assert first is not None
    assert first.kind is SystemNoticeKind.CONNECTOR_AUTH
    assert first.action_url == "https://example.invalid/connectors"

    # The same failure on a later run of the same task is not surfaced again.
    again = emit_sweep_error_notice(
        sink, _sweep("r2", error_code=SweepErrorCode.AUTH_REQUIRED, recorded_at=2000)
    )
    assert again is None
    assert len(sink.list_notices()) == 1


def test_failed_sources_emit_one_grouped_notice_per_error_code() -> None:
    sink = InMemorySystemNoticeSink()
    outcome = _sweep(
        "r1",
        sources_failed=(
            SourceReadError(source="gmail", error_code=SweepErrorCode.AUTH_REQUIRED),
            SourceReadError(source="calendar", error_code=SweepErrorCode.AUTH_REQUIRED),
            SourceReadError(source="jira", error_code=SweepErrorCode.CONNECTOR_MISSING),
        ),
    )
    first = emit_sweep_error_notice(sink, outcome)
    assert first is not None
    assert first.source is None
    notices = sink.list_notices()
    assert len(notices) == 2
    by_kind = {n.kind: n for n in notices}
    assert set(by_kind) == {
        SystemNoticeKind.CONNECTOR_AUTH,
        SystemNoticeKind.SETUP_WARNING,
    }
    assert by_kind[SystemNoticeKind.CONNECTOR_AUTH].details["sources"] == ["calendar", "gmail"]
    assert by_kind[SystemNoticeKind.SETUP_WARNING].details["sources"] == ["jira"]


def test_clean_outcome_emits_nothing() -> None:
    sink = InMemorySystemNoticeSink()
    assert emit_sweep_error_notice(sink, _sweep("ok")) is None
    assert sink.list_notices() == []
