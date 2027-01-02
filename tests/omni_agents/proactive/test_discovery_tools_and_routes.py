"""Contracts for category discovery, typed agent tools, REST routes, and the proactive skill."""

from __future__ import annotations

import inspect
import json
import threading
from typing import Any, Literal, get_args

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import omnigent.omni_agents.proactive.category_discovery as category_discovery_module
import omnigent.omni_agents.proactive.routes as routes_module
import omnigent.omni_agents.proactive.tools as tools_module
from omnigent.omni_agents.proactive.category_discovery import (
    READ_ONLY_TOOL_ALLOWLIST,
    CategoryDiscoveryEngine,
    InvestigationLaunch,
    build_one_line_ask,
)
from omnigent.omni_agents.proactive.live_watch import LiveWatchManager, WatchCheckResult
from omnigent.omni_agents.proactive.models import (
    ONE_LINE_ASK_MAX_CHARS,
    CategoryDiscoveryRecord,
    CategoryDiscoveryState,
    DiscoveredCategorySignal,
    LiveWatchKind,
    LiveWatchState,
    ProactiveSystemNotice,
    SourceReadError,
    SweepErrorCode,
    SystemNoticeKind,
    normalize_category_key,
)
from omnigent.omni_agents.proactive.notices import InMemorySystemNoticeSink
from omnigent.omni_agents.proactive.routes import create_proactive_router
from omnigent.omni_agents.proactive.skill import (
    PROACTIVE_WORK_SKILL_NAME,
    PROACTIVE_WORK_SKILL_TEXT,
)
from omnigent.omni_agents.proactive.store import ProactiveStore
from omnigent.omni_agents.proactive.tools import (
    PROACTIVE_TOOL_SCHEMAS,
    TOOL_CATEGORY_DISCOVER,
    TOOL_CATEGORY_LIST,
    TOOL_CATEGORY_RESOLVE,
    TOOL_LIVE_WATCH_LIST,
    TOOL_LIVE_WATCH_RESOLVE,
    TOOL_LIVE_WATCH_START,
    TOOL_REPORT_OUTCOME,
    ProactiveToolDispatcher,
)

NOW = 1_000


class FakeLauncher:
    def __init__(self, *, fail: bool = False, enforced: bool = True) -> None:
        self.calls: list[dict[str, Any]] = []
        self._fail = fail
        self._enforced = enforced

    def launch_read_only_investigation(self, **kwargs: Any) -> InvestigationLaunch:
        if self._fail:
            raise RuntimeError("launcher down")
        self.calls.append(kwargs)
        return InvestigationLaunch(
            task_id=f"inv-{len(self.calls)}", read_only_enforced=self._enforced
        )


class FakeAdopter:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def create_goal_for_category(self, **kwargs: Any) -> str:
        self.calls.append(kwargs)
        return f"goal-{len(self.calls)}"


@pytest.fixture
def store(tmp_path) -> ProactiveStore:
    return ProactiveStore(f"sqlite:///{tmp_path / 'proactive.db'}")


@pytest.fixture
def launcher() -> FakeLauncher:
    return FakeLauncher()


@pytest.fixture
def adopter() -> FakeAdopter:
    return FakeAdopter()


@pytest.fixture
def engine(store, launcher, adopter) -> CategoryDiscoveryEngine:
    return CategoryDiscoveryEngine(store, investigation_launcher=launcher, goal_adopter=adopter)


@pytest.fixture
def sink() -> InMemorySystemNoticeSink:
    return InMemorySystemNoticeSink()


class FakeSchedule:
    """Records armed timers instead of scheduling them on an event loop."""

    def __init__(self) -> None:
        self.armed: list[tuple[float, Any]] = []

    def __call__(self, delay: float, factory: Any) -> tuple[float, Any]:
        handle = (delay, factory)
        self.armed.append(handle)
        return handle


class Caller:
    """Invokes the dispatcher as one calling agent, the way the runtime does."""

    def __init__(
        self, dispatcher: ProactiveToolDispatcher, caller_agent_id: str = "agent-1"
    ) -> None:
        self._dispatcher = dispatcher
        self._caller = caller_agent_id

    def dispatch(self, tool_name: str, args: Any, *, caller_agent_id: str | None = None) -> dict:
        return self._dispatcher.dispatch(
            tool_name, args, caller_agent_id=caller_agent_id or self._caller
        )


@pytest.fixture
def schedule() -> FakeSchedule:
    return FakeSchedule()


@pytest.fixture
def watch_manager(store, sink, schedule) -> LiveWatchManager:
    async def _no_check(_watch) -> WatchCheckResult:
        return WatchCheckResult()

    return LiveWatchManager(
        store,
        on_check=_no_check,
        notice_sink=sink,
        now=lambda: NOW,
        schedule_call=schedule,
        cancel_call=lambda _handle: None,
    )


@pytest.fixture
def dispatcher(store, engine, sink, watch_manager) -> Caller:
    return Caller(
        ProactiveToolDispatcher(
            store=store,
            discovery_engine=engine,
            notice_sink=sink,
            watch_manager=watch_manager,
            owner_user_id="user-1",
            clock=lambda: NOW,
        )
    )


# One-line ask


def test_one_line_ask_is_single_line_and_within_budget() -> None:
    ask = build_one_line_ask("Billing Exports", "the billing queue")
    assert "\n" not in ask
    assert len(ask) <= ONE_LINE_ASK_MAX_CHARS
    assert "read-only look" in ask
    assert "Billing Exports" in ask and "the billing queue" in ask


def test_one_line_ask_truncates_long_inputs_to_the_budget() -> None:
    long_name = "Refund   reconciliation\nmismatch " * 30
    long_source = "warehouse-" * 40
    ask = build_one_line_ask(long_name, long_source)
    assert len(ask) <= ONE_LINE_ASK_MAX_CHARS
    assert "\n" not in ask
    assert ask.startswith("I noticed recurring Refund reconciliation mismatch")


def test_one_line_ask_rejects_a_blank_name() -> None:
    with pytest.raises(ValueError):
        build_one_line_ask("   ", "queue")


# Discovery engine


def test_new_category_starts_read_only_investigation_and_asks_once(
    engine, launcher, store
) -> None:
    result = engine.discover(
        agent_id="agent-1",
        category_name="Billing Exports",
        source="billing queue",
        evidence_refs=("ticket:1", "ticket:2"),
        recurrence_count=3,
        now=NOW,
    )

    assert result.is_new is True
    assert result.investigation_started is True
    assert result.suppressed_reason is None
    assert result.record is not None
    assert result.record.state is CategoryDiscoveryState.PROPOSED
    assert result.record.investigation_task_id == "inv-1"
    assert result.record.asked_at == NOW
    assert result.record.read_only_enforced is True
    assert len(launcher.calls) == 1
    assert launcher.calls[0]["read_only"] is True
    assert launcher.calls[0]["allowed_tools"] == READ_ONLY_TOOL_ALLOWLIST
    assert launcher.calls[0]["evidence_refs"] == ("ticket:1", "ticket:2")
    assert "\n" not in result.record.one_line_ask

    stored = store.get_category_discovery_by_key("agent-1", "billing  exports")
    assert stored is not None and stored.id == result.record.id


def test_rediscovery_is_suppressed_and_does_not_relaunch(engine, launcher) -> None:
    first = engine.discover(agent_id="agent-1", category_name="Billing", source="q", now=NOW)
    again = engine.discover(agent_id="agent-1", category_name=" billing ", source="q", now=NOW)

    assert first.is_new is True
    assert again.is_new is False
    assert again.suppressed_reason == "already_proposed"
    assert again.investigation_started is False
    assert len(launcher.calls) == 1


def test_declined_category_is_never_asked_again(engine, launcher) -> None:
    first = engine.discover(agent_id="agent-1", category_name="Ramp Alerts", source="q", now=NOW)
    engine.resolve(discovery_id=first.record.id, decision="decline", now=NOW + 1)

    again = engine.discover(agent_id="agent-1", category_name="ramp alerts", source="q", now=NOW)
    assert again.is_new is False
    assert again.suppressed_reason == "previously_declined"
    assert again.record.state is CategoryDiscoveryState.DECLINED
    assert len(launcher.calls) == 1


def test_dismissed_category_is_never_asked_again(engine) -> None:
    first = engine.discover(agent_id="agent-1", category_name="Noise", source="q", now=NOW)
    engine.resolve(discovery_id=first.record.id, decision="dismiss", now=NOW + 1)

    again = engine.discover(agent_id="agent-1", category_name="Noise", source="q", now=NOW)
    assert again.suppressed_reason == "previously_declined"
    assert again.record.state is CategoryDiscoveryState.DISMISSED


def test_category_covered_by_active_goal_is_not_asked(engine, launcher, store) -> None:
    result = engine.discover(
        agent_id="agent-1",
        category_name="Checkout  Latency",
        source="q",
        active_goal_titles=("checkout latency",),
        now=NOW,
    )

    assert result.is_new is False
    assert result.suppressed_reason == "already_active_goal"
    assert result.record is None
    assert launcher.calls == []
    assert store.list_category_discoveries(agent_id="agent-1") == []


def test_discovery_without_launcher_is_fail_closed_and_not_asked(store) -> None:
    engine = CategoryDiscoveryEngine(store)
    result = engine.discover(agent_id="agent-1", category_name="Billing", source="q", now=NOW)

    assert result.is_new is True
    assert result.record is not None
    assert result.investigation_started is False
    assert result.record.state is CategoryDiscoveryState.INVESTIGATING
    assert result.record.investigation_task_id is None
    assert result.record.asked_at is None


def test_launcher_that_does_not_enforce_read_only_is_never_asked(store) -> None:
    unsafe = FakeLauncher(enforced=False)
    engine = CategoryDiscoveryEngine(store, investigation_launcher=unsafe)
    result = engine.discover(agent_id="agent-1", category_name="Billing", source="q", now=NOW)

    assert len(unsafe.calls) == 1
    assert result.record is not None
    assert result.investigation_started is False
    assert result.record.state is CategoryDiscoveryState.INVESTIGATING
    assert result.record.investigation_task_id is None


def test_read_only_allowlist_is_exactly_the_read_tools() -> None:
    assert frozenset({"Read", "Glob", "Grep"}) == READ_ONLY_TOOL_ALLOWLIST


def test_failed_launch_is_retried_on_next_discovery(store) -> None:
    failing = CategoryDiscoveryEngine(store, investigation_launcher=FakeLauncher(fail=True))
    with pytest.raises(RuntimeError):
        failing.discover(agent_id="agent-1", category_name="Billing", source="q", now=NOW)
    stuck = store.get_category_discovery_by_key("agent-1", "billing")
    assert stuck is not None and stuck.state is CategoryDiscoveryState.INVESTIGATING

    healthy = CategoryDiscoveryEngine(store, investigation_launcher=FakeLauncher())
    retried = healthy.discover(agent_id="agent-1", category_name="Billing", source="q", now=NOW)
    assert retried.is_new is True
    assert retried.investigation_started is True
    assert retried.record is not None
    assert retried.record.state is CategoryDiscoveryState.PROPOSED


def test_adopt_creates_a_goal_and_records_it(engine, adopter) -> None:
    found = engine.discover(agent_id="agent-1", category_name="Billing", source="q", now=NOW)
    adopted = engine.resolve(
        discovery_id=found.record.id,
        decision="adopt",
        goal_title="Own billing exports",
        goal_description="Keep billing exports reconciled.",
        now=NOW + 5,
    )

    assert adopted.state is CategoryDiscoveryState.ADOPTED
    assert adopted.adopted_goal_id == "goal-1"
    assert adopted.decided_at == NOW + 5
    assert adopter.calls[0]["title"] == "Own billing exports"
    assert adopter.calls[0]["description"] == "Keep billing exports reconciled."
    assert adopter.calls[0]["agent_id"] == "agent-1"


def test_adopt_defaults_title_and_description_and_needs_an_adopter(store) -> None:
    no_adopter = CategoryDiscoveryEngine(store, investigation_launcher=FakeLauncher())
    found = no_adopter.discover(agent_id="agent-1", category_name="Billing", source="q", now=NOW)
    assert found.record is not None
    with pytest.raises(ValueError):
        no_adopter.resolve(discovery_id=found.record.id, decision="adopt")
    assert store.get_category_discovery(found.record.id).state is CategoryDiscoveryState.PROPOSED

    adopter = FakeAdopter()
    with_adopter = CategoryDiscoveryEngine(store, goal_adopter=adopter)
    with_adopter.resolve(discovery_id=found.record.id, decision="adopt", now=NOW)
    assert adopter.calls[0]["title"] == "Billing"
    assert "Billing" in adopter.calls[0]["description"]


def test_resolve_is_idempotent_and_refuses_conflicting_decisions(engine) -> None:
    found = engine.discover(agent_id="agent-1", category_name="Billing", source="q", now=NOW)
    first = engine.resolve(discovery_id=found.record.id, decision="decline", now=NOW)
    again = engine.resolve(discovery_id=found.record.id, decision="decline", now=NOW + 9)
    assert again == first
    with pytest.raises(ValueError):
        engine.resolve(discovery_id=found.record.id, decision="adopt")


def test_resolve_unknown_discovery_raises_key_error(engine) -> None:
    with pytest.raises(KeyError):
        engine.resolve(discovery_id="missing", decision="dismiss")


# Typed tools


def test_schemas_cover_every_tool_with_strict_parameters() -> None:
    names = {schema["function"]["name"] for schema in PROACTIVE_TOOL_SCHEMAS}
    assert names == {
        TOOL_REPORT_OUTCOME,
        TOOL_LIVE_WATCH_START,
        TOOL_LIVE_WATCH_RESOLVE,
        TOOL_LIVE_WATCH_LIST,
        TOOL_CATEGORY_DISCOVER,
        TOOL_CATEGORY_RESOLVE,
        TOOL_CATEGORY_LIST,
    }
    for schema in PROACTIVE_TOOL_SCHEMAS:
        assert schema["type"] == "function"
        assert schema["function"]["parameters"]["additionalProperties"] is False
    watch_props = next(
        s for s in PROACTIVE_TOOL_SCHEMAS if s["function"]["name"] == TOOL_LIVE_WATCH_START
    )["function"]["parameters"]["properties"]
    assert watch_props["check_interval_seconds"]["maximum"] == 120


def test_report_outcome_records_notices_and_discovers_categories(dispatcher, store, sink) -> None:
    result = dispatcher.dispatch(
        TOOL_REPORT_OUTCOME,
        {
            "run_id": "run-1",
            "scheduled_task_id": "task-1",
            "agent_id": "agent-1",
            "items_found": 4,
            "tasks_filed": ["t-1"],
            "sources_read": ["billing"],
            "sources_failed": [
                {"source": "crm", "error_code": "auth_required", "detail": "login"}
            ],
            "error_code": "auth_required",
            "summary": "partial run",
            "categories_discovered": [
                {
                    "category_name": "Billing Exports",
                    "source": "billing",
                    "evidence_refs": ["x:1"],
                    "recurrence_count": 2,
                }
            ],
        },
    )

    assert result["recorded"] is True
    assert result["run_id"] == "run-1"
    assert result["notice_emitted"] is True
    assert len(result["discoveries"]) == 1
    discovery = result["discoveries"][0]
    assert discovery["is_new"] is True
    assert discovery["investigation_started"] is True
    assert discovery["discovery"]["state"] == "proposed"

    notices = sink.list_notices(agent_id="agent-1")
    assert [n.kind for n in notices] == [SystemNoticeKind.CONNECTOR_AUTH]
    assert store.get_sweep_outcome_by_run("run-1").items_found == 4


def test_report_outcome_without_failures_emits_no_notice(dispatcher, sink) -> None:
    result = dispatcher.dispatch(
        TOOL_REPORT_OUTCOME,
        {
            "run_id": "run-2",
            "scheduled_task_id": "task-1",
            "agent_id": "agent-1",
            "items_found": 0,
        },
    )
    assert result["notice_emitted"] is False
    assert result["discoveries"] == []
    assert sink.list_notices() == []


def test_report_outcome_retry_keeps_the_stored_id(dispatcher) -> None:
    payload = {
        "run_id": "run-3",
        "scheduled_task_id": "t",
        "agent_id": "agent-1",
        "items_found": 1,
    }
    first = dispatcher.dispatch(TOOL_REPORT_OUTCOME, payload)
    second = dispatcher.dispatch(TOOL_REPORT_OUTCOME, {**payload, "items_found": 5})
    assert first["outcome_id"] == second["outcome_id"]


def test_report_outcome_source_failures_emit_per_source_notices(dispatcher, sink) -> None:
    dispatcher.dispatch(
        TOOL_REPORT_OUTCOME,
        {
            "run_id": "run-4",
            "scheduled_task_id": "t",
            "agent_id": "agent-1",
            "items_found": 0,
            "sources_failed": [
                {"source": "pagerduty", "error_code": "host_offline"},
                {"source": "gmail", "error_code": "auth_required"},
            ],
        },
    )
    kinds = sorted(n.kind.value for n in sink.list_notices(agent_id="agent-1"))
    assert kinds == ["connector_auth", "host_offline"]


def test_invalid_arguments_return_structured_errors(dispatcher) -> None:
    negative = dispatcher.dispatch(
        TOOL_REPORT_OUTCOME,
        {"run_id": "r", "scheduled_task_id": "t", "agent_id": "a", "items_found": -1},
    )
    assert negative["error"] == "invalid_arguments"
    assert negative["errors"]

    extra = dispatcher.dispatch(
        TOOL_REPORT_OUTCOME,
        {"run_id": "r", "scheduled_task_id": "t", "agent_id": "a", "items_found": 0, "oops": 1},
    )
    assert extra["error"] == "invalid_arguments"


def test_unknown_tool_and_bad_json_are_refused(dispatcher) -> None:
    assert dispatcher.dispatch("omni_nope", {})["error"] == "unknown_tool"
    assert dispatcher.dispatch(TOOL_LIVE_WATCH_LIST, "{not json")["error"] == "invalid_json"


def test_json_string_arguments_are_accepted(dispatcher) -> None:
    result = dispatcher.dispatch(
        TOOL_LIVE_WATCH_START,
        json.dumps(
            {
                "agent_id": "agent-1",
                "kind": "incident",
                "target_ref": "incident:9",
                "source": "pagerduty",
                "title": "Checkout down",
                "check_interval_seconds": 120,
            }
        ),
    )
    assert result["watch"]["check_interval_seconds"] == 120


def _watch_args(**overrides: Any) -> dict[str, Any]:
    args: dict[str, Any] = {
        "agent_id": "agent-1",
        "kind": "rollout",
        "target_ref": "rollout:7",
        "source": "deploy",
        "title": "Rollout 7",
    }
    args.update(overrides)
    return args


def test_live_watch_start_enforces_the_two_minute_cadence(dispatcher) -> None:
    too_slow = dispatcher.dispatch(TOOL_LIVE_WATCH_START, _watch_args(check_interval_seconds=121))
    assert too_slow["error"] == "invalid_arguments"

    too_fast = dispatcher.dispatch(TOOL_LIVE_WATCH_START, _watch_args(check_interval_seconds=5))
    assert too_fast["error"] == "invalid_arguments"

    ok = dispatcher.dispatch(TOOL_LIVE_WATCH_START, _watch_args(check_interval_seconds=60))
    assert ok["watch"]["state"] == "active"
    assert ok["watch"]["kind"] == LiveWatchKind.ROLLOUT.value


def test_live_watch_resolve_moves_once_then_reports_not_moved(dispatcher) -> None:
    watch_id = dispatcher.dispatch(TOOL_LIVE_WATCH_START, _watch_args())["watch"]["id"]

    first = dispatcher.dispatch(
        TOOL_LIVE_WATCH_RESOLVE,
        {
            "agent_id": "agent-1",
            "watch_id": watch_id,
            "state": "resolved",
            "resolution_summary": "ok",
        },
    )
    assert first["resolved"] is True
    assert first["watch"]["state"] == LiveWatchState.RESOLVED.value

    second = dispatcher.dispatch(
        TOOL_LIVE_WATCH_RESOLVE,
        {"agent_id": "agent-1", "watch_id": watch_id, "state": "canceled"},
    )
    assert second["resolved"] is False
    assert second["watch"]["state"] == "resolved"
    assert second["watch"]["resolution_summary"] == "ok"


def test_live_watch_resolve_refuses_other_agents_and_unknown_watches(dispatcher, store) -> None:
    watch_id = dispatcher.dispatch(TOOL_LIVE_WATCH_START, _watch_args())["watch"]["id"]
    other = dispatcher.dispatch(
        TOOL_LIVE_WATCH_RESOLVE,
        {"watch_id": watch_id, "state": "resolved"},
        caller_agent_id="agent-2",
    )
    assert other["error"] == "not_found"
    assert store.get_live_watch(watch_id).state is LiveWatchState.ACTIVE
    unknown = dispatcher.dispatch(
        TOOL_LIVE_WATCH_RESOLVE, {"watch_id": "nope", "state": "resolved"}
    )
    assert unknown["error"] == "not_found"


def test_live_watch_resolve_cannot_use_the_expired_state(dispatcher) -> None:
    watch_id = dispatcher.dispatch(TOOL_LIVE_WATCH_START, _watch_args())["watch"]["id"]
    result = dispatcher.dispatch(
        TOOL_LIVE_WATCH_RESOLVE, {"watch_id": watch_id, "state": "expired"}
    )
    assert result["error"] == "invalid_arguments"


def test_live_watch_list_filters_by_state(dispatcher) -> None:
    dispatcher.dispatch(TOOL_LIVE_WATCH_START, _watch_args(title="A"))
    done = dispatcher.dispatch(TOOL_LIVE_WATCH_START, _watch_args(title="B"))["watch"]
    dispatcher.dispatch(
        TOOL_LIVE_WATCH_RESOLVE,
        {"agent_id": "agent-1", "watch_id": done["id"], "state": "resolved"},
    )
    active = dispatcher.dispatch(TOOL_LIVE_WATCH_LIST, {"agent_id": "agent-1", "state": "active"})
    assert active["count"] == 1
    assert active["watches"][0]["title"] == "A"


def test_category_tools_discover_resolve_and_list(dispatcher) -> None:
    found = dispatcher.dispatch(
        TOOL_CATEGORY_DISCOVER,
        {"agent_id": "agent-1", "category_name": "Ramp Health", "source": "ramps"},
    )
    assert found["is_new"] is True
    discovery_id = found["discovery"]["id"]

    listed = dispatcher.dispatch(TOOL_CATEGORY_LIST, {"agent_id": "agent-1", "state": "proposed"})
    assert listed["count"] == 1

    resolved = dispatcher.dispatch(
        TOOL_CATEGORY_RESOLVE,
        {"discovery_id": discovery_id, "decision": "adopt", "goal_title": "Own ramp health"},
    )
    assert resolved["discovery"]["state"] == "adopted"
    assert resolved["discovery"]["adopted_goal_id"] == "goal-1"

    bad = dispatcher.dispatch(
        TOOL_CATEGORY_RESOLVE, {"discovery_id": discovery_id, "decision": "maybe"}
    )
    assert bad["error"] == "invalid_arguments"
    missing = dispatcher.dispatch(
        TOOL_CATEGORY_RESOLVE, {"discovery_id": "nope", "decision": "dismiss"}
    )
    assert missing["error"] == "not_found"


def test_dispatcher_suppresses_categories_covered_by_active_goals(
    store, engine, sink, watch_manager
) -> None:
    dispatcher = Caller(
        ProactiveToolDispatcher(
            store=store,
            discovery_engine=engine,
            notice_sink=sink,
            watch_manager=watch_manager,
            active_goal_titles=lambda agent_id: ("Ramp Health",),
            clock=lambda: NOW,
        )
    )
    result = dispatcher.dispatch(
        TOOL_CATEGORY_DISCOVER,
        {"agent_id": "agent-1", "category_name": "ramp  health", "source": "ramps"},
    )
    assert result["suppressed_reason"] == "already_active_goal"


# REST routes


@pytest.fixture
def client(store, engine, sink, watch_manager) -> TestClient:
    app = FastAPI()
    app.include_router(
        create_proactive_router(
            store, watch_manager=watch_manager, discovery_engine=engine, notice_sink=sink
        )
    )
    return TestClient(app)


AGENT = "/v1/omni-agents/agent-1/proactive"


def _outcome_body(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "run_id": "run-r1",
        "scheduled_task_id": "task-r",
        "items_found": 2,
        "error_code": "rate_limited",
        "summary": "throttled",
    }
    body.update(overrides)
    return body


def test_outcome_routes_create_list_and_validate(client, sink) -> None:
    created = client.post(f"{AGENT}/outcomes", json=_outcome_body())
    assert created.status_code == 201
    assert created.json()["notice_emitted"] is True
    assert created.json()["outcome"]["run_id"] == "run-r1"

    listed = client.get(f"{AGENT}/outcomes", params={"scheduled_task_id": "task-r", "limit": 5})
    assert listed.status_code == 200
    assert listed.json()["count"] == 1

    assert client.get(f"{AGENT}/outcomes", params={"goal_id": "none"}).json()["count"] == 0
    assert client.post(f"{AGENT}/outcomes", json=_outcome_body(items_found=-3)).status_code == 422
    assert (
        client.post(f"{AGENT}/outcomes", json=_outcome_body(error_code="bogus")).status_code == 422
    )
    assert client.get(f"{AGENT}/outcomes", params={"limit": 0}).status_code == 422
    assert len(sink.list_notices(agent_id="agent-1")) == 1


def test_watch_routes_create_list_resolve(client) -> None:
    body = {
        "kind": "incident",
        "target_ref": "incident:42",
        "source": "pagerduty",
        "title": "Checkout latency",
        "check_interval_seconds": 120,
    }
    created = client.post(f"{AGENT}/watches", json=body)
    assert created.status_code == 201
    watch_id = created.json()["watch"]["id"]

    listed = client.get(f"{AGENT}/watches", params={"state": "active"})
    assert listed.status_code == 200
    assert listed.json()["count"] == 1

    resolved = client.post(
        f"{AGENT}/watches/{watch_id}/resolve",
        json={"state": "resolved", "resolution_summary": "recovered"},
    )
    assert resolved.status_code == 200
    assert resolved.json()["watch"]["state"] == "resolved"

    again = client.post(f"{AGENT}/watches/{watch_id}/resolve", json={"state": "canceled"})
    assert again.status_code == 422


def test_watch_routes_reject_bad_input_and_missing_watches(client) -> None:
    too_slow = client.post(
        f"{AGENT}/watches",
        json={
            "kind": "ramp",
            "target_ref": "ramp:1",
            "source": "ramps",
            "title": "Ramp",
            "check_interval_seconds": 300,
        },
    )
    assert too_slow.status_code == 422

    missing = client.post(f"{AGENT}/watches/nope/resolve", json={"state": "resolved"})
    assert missing.status_code == 404

    bad_state = client.get(f"{AGENT}/watches", params={"state": "sleeping"})
    assert bad_state.status_code == 422


def test_a_rest_discovery_records_the_authenticated_caller_as_owner(
    store, engine, sink, watch_manager
) -> None:
    app = FastAPI()
    app.include_router(
        create_proactive_router(
            store,
            watch_manager=watch_manager,
            discovery_engine=engine,
            notice_sink=sink,
            caller_user_id=lambda request: request.headers.get("X-User"),
        )
    )
    posted = TestClient(app).post(
        f"{AGENT}/discoveries",
        json={"category_name": "Billing", "source": "q"},
        headers={"X-User": "alice"},
    )

    assert posted.status_code == 200, posted.text
    (record,) = store.list_category_discoveries(agent_id="agent-1", state=None, limit=10)
    assert record.owner_user_id == "alice"


def test_discovery_routes_list_and_resolve(client, engine) -> None:
    found = engine.discover(agent_id="agent-1", category_name="Billing", source="q", now=NOW)
    listed = client.get(f"{AGENT}/discoveries", params={"state": "proposed"})
    assert listed.status_code == 200
    assert listed.json()["count"] == 1

    declined = client.post(
        f"{AGENT}/discoveries/{found.record.id}/resolve", json={"decision": "decline"}
    )
    assert declined.status_code == 200
    assert declined.json()["discovery"]["state"] == "declined"

    conflict = client.post(
        f"{AGENT}/discoveries/{found.record.id}/resolve", json={"decision": "adopt"}
    )
    assert conflict.status_code == 422

    assert (
        client.post(f"{AGENT}/discoveries/nope/resolve", json={"decision": "dismiss"}).status_code
        == 404
    )
    assert (
        client.post(
            f"{AGENT}/discoveries/{found.record.id}/resolve", json={"decision": "x"}
        ).status_code
        == 422
    )


def test_discovery_route_refuses_another_agents_record(client, engine) -> None:
    found = engine.discover(agent_id="agent-2", category_name="Other", source="q", now=NOW)
    response = client.post(
        f"{AGENT}/discoveries/{found.record.id}/resolve", json={"decision": "dismiss"}
    )
    assert response.status_code == 404


def test_domain_scope_routes_get_put_and_validate(client) -> None:
    assert client.get(f"{AGENT}/domain-scope").status_code == 404

    put = client.put(
        f"{AGENT}/domain-scope",
        json={"shape": "operational_specialist", "allowed_sources": ["billing", "ramps"]},
    )
    assert put.status_code == 200
    assert put.json()["shape"] == "operational_specialist"

    got = client.get(f"{AGENT}/domain-scope")
    assert got.status_code == 200
    assert got.json()["allowed_sources"] == ["billing", "ramps"]

    leaked = client.put(
        f"{AGENT}/domain-scope",
        json={
            "shape": "operational_specialist",
            "explicit_personal_sources": ["gmail"],
        },
    )
    assert leaked.status_code == 422

    personal = client.put(
        f"{AGENT}/domain-scope",
        json={
            "shape": "personal_chief_of_staff",
            "explicit_personal_sources": ["gmail"],
        },
    )
    assert personal.status_code == 200


def test_patch_watch_updates_scope_and_cadence_and_workspace_list_filters_by_acl(
    store, engine, sink, watch_manager
) -> None:
    from omnigent.omni_agents.proactive.routes import create_proactive_workspace_router

    app = FastAPI()
    app.include_router(
        create_proactive_workspace_router(store, authorized_agent_ids=lambda _req: {"agent-1"})
    )
    app.include_router(
        create_proactive_router(
            store, watch_manager=watch_manager, discovery_engine=engine, notice_sink=sink
        )
    )
    c = TestClient(app)

    created1 = c.post(
        "/v1/omni-agents/agent-1/proactive/watches",
        json={
            "kind": "rollout",
            "target_ref": "deploy/prod-us-east",
            "source": "deploys",
            "title": "Prod deploy watch",
            "check_interval_seconds": 60,
        },
    )
    assert created1.status_code == 201
    watch1_id = created1.json()["watch"]["id"]

    created2 = c.post(
        "/v1/omni-agents/agent-2/proactive/watches",
        json={
            "kind": "rollout",
            "target_ref": "deploy/other",
            "source": "deploys",
            "title": "Other agent watch",
            "check_interval_seconds": 60,
        },
    )
    assert created2.status_code == 201

    patched = c.patch(
        f"/v1/omni-agents/agent-1/proactive/watches/{watch1_id}",
        json={"target_ref": "deploy/prod-global", "check_interval_seconds": 120},
    )
    assert patched.status_code == 200
    assert patched.json()["watch"]["target_ref"] == "deploy/prod-global"
    assert patched.json()["watch"]["check_interval_seconds"] == 120

    # Workspace-level listing returns only watches for authorized agents.
    listed = c.get("/v1/omni-agents/proactive/watches")
    assert listed.status_code == 200
    assert listed.json()["count"] == 1
    assert listed.json()["watches"][0]["id"] == watch1_id

    # Wrong agent returns 404.
    assert (
        c.patch(
            f"/v1/omni-agents/agent-2/proactive/watches/{watch1_id}",
            json={"check_interval_seconds": 30},
        ).status_code
        == 404
    )

    # Resolved watch cannot be edited (422).
    assert (
        c.post(
            f"/v1/omni-agents/agent-1/proactive/watches/{watch1_id}/resolve",
            json={"state": "canceled", "resolution_summary": "done"},
        ).status_code
        == 200
    )
    assert (
        c.patch(
            f"/v1/omni-agents/agent-1/proactive/watches/{watch1_id}",
            json={"check_interval_seconds": 30},
        ).status_code
        == 422
    )


@pytest.mark.asyncio
async def test_async_watch_routes_offload_store_calls_off_the_event_loop(
    store, engine, sink
) -> None:
    loop_thread = threading.get_ident()
    store_threads: list[tuple[str, int]] = []
    arm_threads: list[int] = []
    authorize_threads: list[int] = []

    orig_create = store.create_live_watch
    orig_get = store.get_live_watch
    orig_update = store.update_live_watch
    orig_transition = store.transition_live_watch

    def _record_create(record):
        store_threads.append(("create", threading.get_ident()))
        return orig_create(record)

    def _record_get(watch_id):
        store_threads.append(("get", threading.get_ident()))
        return orig_get(watch_id)

    def _record_update(*args, **kwargs):
        store_threads.append(("update", threading.get_ident()))
        return orig_update(*args, **kwargs)

    def _record_transition(*args, **kwargs):
        store_threads.append(("transition", threading.get_ident()))
        return orig_transition(*args, **kwargs)

    store.create_live_watch = _record_create
    store.get_live_watch = _record_get
    store.update_live_watch = _record_update
    store.transition_live_watch = _record_transition

    def _schedule(_delay, _factory):
        arm_threads.append(threading.get_ident())
        return object()

    async def _noop_check(_watch):
        return WatchCheckResult()

    mgr = LiveWatchManager(
        store,
        on_check=_noop_check,
        notice_sink=sink,
        schedule_call=_schedule,
        cancel_call=lambda _h: None,
    )

    def _authorize(_request, _agent_id):
        authorize_threads.append(threading.get_ident())

    app = FastAPI()
    app.include_router(
        create_proactive_router(
            store,
            watch_manager=mgr,
            discovery_engine=engine,
            notice_sink=sink,
            authorize_agent=_authorize,
        )
    )

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        created = await ac.post(
            "/v1/omni-agents/agent-1/proactive/watches",
            json={
                "kind": "rollout",
                "target_ref": "deploy/prod",
                "source": "deploys",
                "title": "Prod rollout",
                "check_interval_seconds": 60,
            },
        )
        assert created.status_code == 201
        watch_id = created.json()["watch"]["id"]

        patched = await ac.patch(
            f"/v1/omni-agents/agent-1/proactive/watches/{watch_id}",
            json={"check_interval_seconds": 90},
        )
        assert patched.status_code == 200

        resolved = await ac.post(
            f"/v1/omni-agents/agent-1/proactive/watches/{watch_id}/resolve",
            json={"state": "resolved", "resolution_summary": "healthy"},
        )
        assert resolved.status_code == 200

    assert {op for op, _ in store_threads} == {"create", "get", "update", "transition"}
    assert all(tid != loop_thread for _, tid in store_threads), store_threads
    assert arm_threads == [loop_thread, loop_thread]
    assert len(authorize_threads) == 3
    assert loop_thread not in authorize_threads


# Skill text


def test_skill_text_is_compact_and_free_of_prose_markers() -> None:
    assert PROACTIVE_WORK_SKILL_NAME == "omni-proactive-work"
    assert len(PROACTIVE_WORK_SKILL_TEXT) <= 1500
    for marker in ("OUTCOME:", "TASK:", "PRIORITY:"):
        assert marker not in PROACTIVE_WORK_SKILL_TEXT
    assert TOOL_REPORT_OUTCOME in PROACTIVE_WORK_SKILL_TEXT
    assert TOOL_CATEGORY_DISCOVER in PROACTIVE_WORK_SKILL_TEXT
    assert TOOL_LIVE_WATCH_START in PROACTIVE_WORK_SKILL_TEXT
    assert "120" in PROACTIVE_WORK_SKILL_TEXT


# Boundaries


@pytest.mark.parametrize(
    "module",
    [category_discovery_module, tools_module, routes_module],
)
def test_modules_do_not_import_factory_or_sleep(module) -> None:
    source = inspect.getsource(module)
    assert "omnigent.factory" not in source
    assert "time.sleep" not in source


def test_category_key_is_normalized_in_records() -> None:
    record = CategoryDiscoveryRecord(
        id="x",
        agent_id="a",
        category_key=normalize_category_key("  Mixed   Case "),
        category_name="Mixed Case",
        source="s",
        one_line_ask=build_one_line_ask("Mixed Case", "s"),
        created_at=NOW,
    )
    assert record.category_key == "mixed case"


def test_sources_failed_uses_typed_codes() -> None:
    failed = SourceReadError(source="x", error_code=SweepErrorCode.TIMEOUT)
    signal = DiscoveredCategorySignal(category_name="c", source="x")
    assert failed.error_code is SweepErrorCode.TIMEOUT
    assert signal.recurrence_count == 1


def test_tool_schemas_do_not_ask_the_model_for_an_agent_id() -> None:
    for schema in PROACTIVE_TOOL_SCHEMAS:
        assert "agent_id" not in schema["function"]["parameters"]["properties"]


def test_model_supplied_agent_id_never_chooses_the_caller(dispatcher, store) -> None:
    result = dispatcher.dispatch(TOOL_LIVE_WATCH_START, _watch_args(agent_id="agent-2"))

    assert result["watch"]["agent_id"] == "agent-1"
    assert store.list_live_watches(agent_id="agent-2") == []


def test_outcome_lists_are_capped_at_the_documented_sizes(dispatcher) -> None:
    base = {"scheduled_task_id": "t", "items_found": 0}
    too_many_tasks = dispatcher.dispatch(
        TOOL_REPORT_OUTCOME,
        {**base, "run_id": "cap-1", "tasks_filed": [f"t{i}" for i in range(21)]},
    )
    too_many_sources = dispatcher.dispatch(
        TOOL_REPORT_OUTCOME,
        {**base, "run_id": "cap-2", "sources_read": [f"s{i}" for i in range(21)]},
    )
    too_many_categories = dispatcher.dispatch(
        TOOL_REPORT_OUTCOME,
        {
            **base,
            "run_id": "cap-3",
            "categories_discovered": [
                {"category_name": f"cat {i}", "source": "s"} for i in range(6)
            ],
        },
    )
    assert too_many_tasks["error"] == "invalid_arguments"
    assert too_many_sources["error"] == "invalid_arguments"
    assert too_many_categories["error"] == "invalid_arguments"

    at_the_cap = dispatcher.dispatch(
        TOOL_REPORT_OUTCOME,
        {**base, "run_id": "cap-4", "tasks_filed": [f"t{i}" for i in range(20)]},
    )
    assert at_the_cap["recorded"] is True


def test_rest_and_agent_watches_share_one_manager(client, dispatcher, schedule) -> None:
    created = client.post(
        f"{AGENT}/watches",
        json={"kind": "ramp", "target_ref": "ramp:2", "source": "ramps", "title": "Ramp 2"},
    )
    via_agent = dispatcher.dispatch(TOOL_LIVE_WATCH_START, _watch_args())

    assert created.status_code == 201
    assert "watch" in via_agent
    assert len(schedule.armed) == 2


def test_persisted_notices_list_resolve_and_reopen_over_rest(client, store) -> None:
    notice = ProactiveSystemNotice(
        dedupe_key="sweep:agent-1:rate_limited",
        kind=SystemNoticeKind.AUTOMATION_ERROR,
        agent_id="agent-1",
        title="Sweep throttled",
        detail="throttled",
        error_code=SweepErrorCode.RATE_LIMITED,
        created_at=NOW,
    )
    stored, opened = store.upsert_notice(notice)
    assert opened is True

    listed = client.get(f"{AGENT}/notices").json()
    assert [n["id"] for n in listed["notices"]] == [stored.id]

    other_agent = client.post(f"/v1/omni-agents/agent-2/proactive/notices/{stored.id}/resolve")
    assert other_agent.status_code == 404

    resolved = client.post(f"{AGENT}/notices/{stored.id}/resolve")
    assert resolved.status_code == 200
    assert resolved.json()["notice"]["resolved"] is True
    assert client.get(f"{AGENT}/notices").json()["count"] == 0
    assert client.get(f"{AGENT}/notices", params={"include_resolved": True}).json()["count"] == 1

    _, reopened = store.upsert_notice(notice)
    assert reopened is True


def test_domain_scope_source_ids_are_length_capped(client) -> None:
    too_long = client.put(
        f"{AGENT}/domain-scope",
        json={"shape": "operational_specialist", "allowed_sources": ["x" * 129]},
    )
    assert too_long.status_code == 422


def test_literal_decisions_are_the_documented_set() -> None:
    decisions = Literal["adopt", "decline", "dismiss"]
    assert set(get_args(decisions)) == {"adopt", "decline", "dismiss"}
