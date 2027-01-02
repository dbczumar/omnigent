"""The auditor: provisioning, its self-edit log with verify/revert/Undo, passes and routes."""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from starlette.requests import HTTPConnection

from omnigent.errors import ErrorCode, OmnigentError
from omnigent.omni_agents.auditor import (
    AUDITOR_IDENTITY_UUID,
    AUDITOR_INSTRUCTIONS,
    AUDITOR_NAME,
    AUDITOR_SECTION,
    AuditActionRecord,
    AuditActionStatus,
    AuditDocKind,
    AuditEditRefusedError,
    DocAuditActionStore,
    InMemoryAuditActionStore,
    InMemoryAuditDocBackend,
    TroubleSignal,
    compute_edit_fingerprint,
    ensure_auditor,
)
from omnigent.omni_agents.auditor_passes import (
    PASS_INTERVAL_S,
    PASS_TICK_S,
    TROUBLE_WAKE_MAX_S,
    AuditorPasses,
    TroubleEvent,
    pass_idempotency_key,
)
from omnigent.omni_agents.auditor_routes import create_omni_auditor_router
from omnigent.omni_agents.learning_triggers import LearningLayer
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from omnigent.server.auth import LEVEL_MANAGE, LEVEL_READ, AuthProvider

PROJECT = "a" * 32
AGENT = "b" * 32


class FakeClock:
    def __init__(self) -> None:
        self.now = 1_800_000_000.0

    def __call__(self) -> float:
        return self.now


# --- provisioning -------------------------------------------------------------------


@dataclass
class FakeIdentities:
    existing: set[str] = field(default_factory=set)
    created: list[dict[str, Any]] = field(default_factory=list)
    fail_with: Exception | None = None
    appear_on_failure: bool = False

    def identity_exists(self, project_id: str, identity_id: str) -> bool:
        return identity_id in self.existing

    def create_identity(self, project_id: str, **kwargs: Any) -> object:
        if self.fail_with is not None:
            if self.appear_on_failure:
                self.existing.add(kwargs["identity_id"])
            raise self.fail_with
        self.created.append({"project_id": project_id, **kwargs})
        self.existing.add(kwargs["identity_id"])
        return object()


@dataclass
class FakeFactory:
    identities: FakeIdentities


@dataclass
class FakeProject:
    id: str = PROJECT
    user_id: str | None = "owner"
    config: dict[str, Any] = field(default_factory=dict)


def test_ensure_auditor_creates_once_as_owner() -> None:
    factory = FakeFactory(FakeIdentities())
    assert ensure_auditor(factory, FakeProject()) is True
    assert ensure_auditor(factory, FakeProject()) is True
    assert factory.identities.created == [
        {
            "project_id": PROJECT,
            "actor_user_id": "owner",
            "name": AUDITOR_NAME,
            "instructions": AUDITOR_INSTRUCTIONS,
            "identity_id": AUDITOR_IDENTITY_UUID,
        }
    ]


def test_ensure_auditor_respects_retired_state() -> None:
    factory = FakeFactory(FakeIdentities())
    retired = {"factory": {"retired_roles": {AUDITOR_IDENTITY_UUID: {"reason": "off"}}}}
    assert ensure_auditor(factory, FakeProject(config=retired)) is False
    assert factory.identities.created == []


def test_ensure_auditor_race_loser_still_succeeds() -> None:
    taken = OmnigentError("taken", code=ErrorCode.ALREADY_EXISTS)
    factory = FakeFactory(FakeIdentities(fail_with=taken, appear_on_failure=True))
    assert ensure_auditor(factory, FakeProject()) is True


def test_ensure_auditor_failure_is_logged_not_raised() -> None:
    factory = FakeFactory(FakeIdentities(fail_with=RuntimeError("db down")))
    assert ensure_auditor(factory, FakeProject()) is False


def test_auditor_guidance_is_compact_and_grounded() -> None:
    assert len(AUDITOR_SECTION) + len(AUDITOR_INSTRUCTIONS) <= 2_000
    for word in ("Goals", "Mandate", "Skill", "Memory", "Preferences", "Undo", "narrowest"):
        assert word in AUDITOR_SECTION


# --- self-edit log ------------------------------------------------------------------


class Layers:
    """A stand-in for the learning layers: the text each edit target holds."""

    def __init__(self) -> None:
        self.text: dict[str, str] = {"mandate": "after"}
        self.reverts: list[str] = []

    def revert(self, record: AuditActionRecord) -> None:
        self.reverts.append(record.id)
        self.text[record.target_id] = record.before_snapshot


def _record(store: InMemoryAuditActionStore, after: str = "after") -> AuditActionRecord:
    return store.record_action(
        AGENT,
        layer=LearningLayer.MANDATE,
        target_id="mandate",
        summary="Act without asking on flaky reruns",
        before_snapshot="before",
        after_snapshot=after,
    )


def test_list_actions_newest_first_and_bounded() -> None:
    clock = FakeClock()
    store = InMemoryAuditActionStore(clock=clock)
    ids = []
    for index in range(3):
        clock.now += 1
        ids.append(_record(store, after=f"after-{index}").id)
    assert [r.id for r in store.list_actions(AGENT)] == ids[::-1]
    assert len(store.list_actions(AGENT, limit=2)) == 2
    assert store.list_actions("c" * 32) == []


def test_verify_improved_keeps_the_edit() -> None:
    store, layers = InMemoryAuditActionStore(), Layers()
    record = _record(store)
    verified = store.verify_action(
        AGENT, record.id, improved=True, revert_fn=layers.revert, evidence="no ask next time"
    )
    assert verified.status is AuditActionStatus.VERIFIED
    assert verified.verified_at is not None
    assert layers.reverts == []
    with pytest.raises(OmnigentError):
        store.verify_action(AGENT, record.id, improved=False, revert_fn=layers.revert, evidence="")


def test_verify_regressed_reverts_automatically() -> None:
    store, layers = InMemoryAuditActionStore(), Layers()
    record = _record(store)
    reverted = store.verify_action(
        AGENT, record.id, improved=False, revert_fn=layers.revert, evidence="asked again"
    )
    assert reverted.status is AuditActionStatus.REVERTED
    assert layers.text["mandate"] == "before"
    assert store.get_action(AGENT, record.id) == reverted


def test_failed_revert_leaves_the_record_applied() -> None:
    store = InMemoryAuditActionStore()
    record = _record(store)

    def broken(_record: AuditActionRecord) -> None:
        raise RuntimeError("write failed")

    with pytest.raises(RuntimeError):
        store.verify_action(AGENT, record.id, improved=False, revert_fn=broken, evidence="")
    assert store.get_action(AGENT, record.id).status is AuditActionStatus.APPLIED


def test_undo_reverts_and_blocks_redo() -> None:
    store, layers = InMemoryAuditActionStore(), Layers()
    record = _record(store)
    undone = store.undo_action(AGENT, record.id, actor_user_id="manager", revert_fn=layers.revert)
    assert undone.status is AuditActionStatus.UNDONE
    assert (undone.undone_by, undone.do_not_redo) == ("manager", True)
    assert layers.text["mandate"] == "before"
    with pytest.raises(AuditEditRefusedError):
        _record(store)
    # A different edit to the same target is still allowed.
    assert _record(store, after="something else").status is AuditActionStatus.APPLIED
    # Undo twice is a no-op.
    again = store.undo_action(AGENT, record.id, actor_user_id="other", revert_fn=layers.revert)
    assert again == undone
    assert len(layers.reverts) == 1


def test_undo_of_reverted_edit_does_not_revert_twice() -> None:
    store, layers = InMemoryAuditActionStore(), Layers()
    record = _record(store)
    store.verify_action(AGENT, record.id, improved=False, revert_fn=layers.revert, evidence="")
    undone = store.undo_action(AGENT, record.id, actor_user_id="m", revert_fn=layers.revert)
    assert undone.do_not_redo is True
    assert len(layers.reverts) == 1


def test_edit_fingerprint_is_full_sha256_hex_and_validated() -> None:
    fingerprint = compute_edit_fingerprint(LearningLayer.MANDATE, "mandate", "after")
    assert re.fullmatch(r"[0-9a-f]{64}", fingerprint)
    store = InMemoryAuditActionStore()
    assert _record(store).edit_fingerprint == fingerprint
    given = compute_edit_fingerprint(LearningLayer.SKILL, "s", "x")
    explicit = store.record_action(
        AGENT,
        layer=LearningLayer.SKILL,
        target_id="s",
        summary="s",
        before_snapshot="a",
        after_snapshot="x",
        edit_fingerprint=given,
    )
    assert explicit.edit_fingerprint == given
    # Only a full SHA-256 digest: a 32-digit id is not a fingerprint.
    for bad in ("fp-error-triage-step2", "A" * 64, "a" * 32, "a" * 63, "a" * 65):
        with pytest.raises(ValueError):
            store.record_action(
                AGENT,
                layer=LearningLayer.SKILL,
                target_id="s",
                summary="s",
                before_snapshot="a",
                after_snapshot="y",
                edit_fingerprint=bad,
            )


def test_personal_preferences_edit_requires_an_owner() -> None:
    store = InMemoryAuditActionStore()
    with pytest.raises(ValueError):
        store.record_action(
            AGENT,
            layer=LearningLayer.PERSONAL_PREFERENCES,
            target_id="prefs",
            summary="s",
            before_snapshot="a",
            after_snapshot="b",
        )
    assert store.list_actions(AGENT) == []


class FlakyBackend(InMemoryAuditDocBackend):
    """A backend whose next write of *fail_kind* fails once."""

    def __init__(self) -> None:
        super().__init__()
        self.fail_kind: AuditDocKind | None = None

    def put(self, agent_id: str, kind: AuditDocKind, key: str, payload: dict[str, Any]) -> None:
        if kind is self.fail_kind:
            self.fail_kind = None
            raise RuntimeError("store write failed")
        super().put(agent_id, kind, key, payload)


def _flaky_store() -> tuple[DocAuditActionStore, FlakyBackend, Layers, AuditActionRecord]:
    backend = FlakyBackend()
    store = DocAuditActionStore(backend)
    return store, backend, Layers(), _record(store)  # type: ignore[arg-type]


@pytest.mark.parametrize("fail_kind", list(AuditDocKind))
def test_undo_store_failure_never_reverts_or_leaves_redo_unblocked(
    fail_kind: AuditDocKind,
) -> None:
    store, backend, layers, record = _flaky_store()
    backend.fail_kind = fail_kind
    with pytest.raises(RuntimeError):
        store.undo_action(AGENT, record.id, actor_user_id="manager", revert_fn=layers.revert)
    # Nothing was reverted, so the record is rightly still applied and a retry is safe.
    assert layers.reverts == []
    assert store.get_action(AGENT, record.id).status is AuditActionStatus.APPLIED
    if fail_kind is AuditDocKind.ACTION:
        # The block went first: the auditor can't reapply what the person asked to undo.
        with pytest.raises(AuditEditRefusedError):
            _record(store)  # type: ignore[arg-type]
    undone = store.undo_action(AGENT, record.id, actor_user_id="manager", revert_fn=layers.revert)
    assert undone.status is AuditActionStatus.UNDONE
    assert layers.reverts == [record.id]
    with pytest.raises(AuditEditRefusedError):
        _record(store)  # type: ignore[arg-type]


def test_undo_with_failing_revert_rolls_back_and_retries_once() -> None:
    store, _backend, layers, record = _flaky_store()
    calls: list[str] = []

    def broken(rec: AuditActionRecord) -> None:
        calls.append(rec.id)
        raise RuntimeError("layer write failed")

    with pytest.raises(RuntimeError):
        store.undo_action(AGENT, record.id, actor_user_id="manager", revert_fn=broken)
    assert calls == [record.id]
    assert store.get_action(AGENT, record.id).status is AuditActionStatus.APPLIED
    store.undo_action(AGENT, record.id, actor_user_id="manager", revert_fn=layers.revert)
    store.undo_action(AGENT, record.id, actor_user_id="manager", revert_fn=layers.revert)
    assert layers.reverts == [record.id]


def test_verify_store_failure_does_not_revert() -> None:
    store, backend, layers, record = _flaky_store()
    backend.fail_kind = AuditDocKind.ACTION
    with pytest.raises(RuntimeError):
        store.verify_action(AGENT, record.id, improved=False, revert_fn=layers.revert, evidence="")
    assert layers.reverts == []
    assert store.get_action(AGENT, record.id).status is AuditActionStatus.APPLIED


def test_version_mismatched_record_is_skipped_with_a_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    backend = InMemoryAuditDocBackend()
    store = DocAuditActionStore(backend)
    record = _record(store)  # type: ignore[arg-type]
    backend.put(AGENT, AuditDocKind.ACTION, f"action:{'f' * 32}", {"v": 99, "id": "f" * 32})
    with caplog.at_level(logging.WARNING, logger="omnigent.omni_agents.auditor"):
        assert [r.id for r in store.list_actions(AGENT)] == [record.id]
    assert any("payload version" in message for message in caplog.messages)


def test_documents_are_dispatched_by_their_kind_not_their_key() -> None:
    backend = InMemoryAuditDocBackend()
    store = DocAuditActionStore(backend)
    record = _record(store)  # type: ignore[arg-type]
    # A do-not-redo document whose key merely looks like a history key.
    lookalike = f"action:{'e' * 32}"
    backend.put(AGENT, AuditDocKind.DO_NOT_REDO, lookalike, {"v": 1, "id": "e" * 32})
    assert backend.get(AGENT, AuditDocKind.ACTION, lookalike) is None
    assert backend.get(AGENT, AuditDocKind.DO_NOT_REDO, lookalike) is not None
    assert store.get_action(AGENT, "e" * 32) is None
    assert [r.id for r in store.list_actions(AGENT)] == [record.id]
    assert [doc["id"] for doc in backend.list(AGENT, AuditDocKind.DO_NOT_REDO, limit=10)] == [
        "e" * 32
    ]


def test_get_action_with_malformed_id_is_none() -> None:
    store = InMemoryAuditActionStore()
    assert store.get_action(AGENT, "../etc") is None
    assert store.get_action(AGENT, "A" * 32) is None


# --- passes -------------------------------------------------------------------------


@dataclass
class FakeHost:
    projects: list[str] = field(default_factory=lambda: [PROJECT])
    last: dict[str, float] = field(default_factory=dict)
    changed: bool = True
    accept: bool = True
    delivered: list[tuple[str, str, str]] = field(default_factory=list)
    fail_record: bool = False

    async def auditor_projects(self) -> Sequence[str]:
        return self.projects

    async def last_pass_at(self, project_id: str) -> float | None:
        return self.last.get(project_id)

    async def record_pass(self, project_id: str, at: float) -> None:
        if self.fail_record:
            raise RuntimeError("record failed")
        self.last[project_id] = at

    async def changed_since(self, project_id: str, since: float) -> bool:
        return self.changed

    async def deliver_pass(self, project_id: str, idempotency_key: str, text: str) -> bool:
        self.delivered.append((project_id, idempotency_key, text))
        return self.accept


async def test_first_look_starts_the_interval_then_scheduled_pass_runs() -> None:
    clock, host = FakeClock(), FakeHost()
    passes = AuditorPasses(host, clock=clock)
    await passes.check_once()
    assert host.delivered == [] and host.last[PROJECT] == clock.now
    clock.now += PASS_INTERVAL_S - 1
    await passes.check_once()
    assert host.delivered == []
    clock.now += 1
    await passes.check_once()
    assert len(host.delivered) == 1
    assert "scheduled" in host.delivered[0][2]
    assert host.last[PROJECT] == clock.now


async def test_scheduled_pass_with_no_changes_spends_no_turn() -> None:
    clock, host = FakeClock(), FakeHost(changed=False, last={PROJECT: 1_800_000_000.0})
    passes = AuditorPasses(host, clock=clock)
    clock.now += PASS_INTERVAL_S
    await passes.check_once()
    assert host.delivered == []
    assert host.last[PROJECT] == clock.now


async def test_deferred_pass_retries_with_the_same_idempotency_key() -> None:
    clock = FakeClock()
    host = FakeHost(accept=False, last={PROJECT: clock.now})
    passes = AuditorPasses(host, clock=clock)
    clock.now += PASS_INTERVAL_S
    await passes.check_once()
    clock.now += PASS_TICK_S
    await passes.check_once()
    keys = {key for _, key, _ in host.delivered}
    assert keys == {pass_idempotency_key(PROJECT, 1_800_000_000.0)}
    assert len(host.delivered) == 2


async def test_trouble_signs_coalesce_into_one_pass_within_two_minutes() -> None:
    clock = FakeClock()
    host = FakeHost(last={PROJECT: clock.now})
    passes = AuditorPasses(host, clock=clock)
    start = clock.now
    # A burst that keeps arriving every 5 seconds still gets its pass in time.
    while not host.delivered:
        passes.record_trouble_signal(
            PROJECT, TroubleSignal.REPEATED_ASK, detail="asked for the workspace again"
        )
        passes.record_trouble_signal(PROJECT, TroubleSignal.USER_FRUSTRATION, links=["t/1"])
        clock.now += 5
        if int(clock.now - start) % PASS_TICK_S == 0:
            await passes.check_once()
    assert clock.now - start <= TROUBLE_WAKE_MAX_S
    assert len(host.delivered) == 1
    text = host.delivered[0][2]
    assert "trouble" in text and "repeated_ask" in text and "user_frustration" in text
    assert text.count("repeated_ask") == 1


async def test_quiet_trouble_sign_passes_after_one_tick() -> None:
    clock = FakeClock()
    host = FakeHost(changed=False, last={PROJECT: clock.now})
    passes = AuditorPasses(host, clock=clock)
    passes.record_trouble_signal(PROJECT, TroubleSignal.STUCK_WORK)
    clock.now += PASS_TICK_S
    await passes.check_once()
    # Trouble always runs, even when the scheduled check would see no changes.
    assert len(host.delivered) == 1
    assert passes.pending_trouble(PROJECT) == ()


async def test_trouble_for_project_without_active_auditor_is_dropped() -> None:
    clock, host = FakeClock(), FakeHost(projects=[])
    passes = AuditorPasses(host, clock=clock)
    passes.record_trouble_signal(PROJECT, TroubleSignal.GOAL_DRIFT)
    clock.now += PASS_TICK_S
    await passes.check_once()
    assert host.delivered == [] and passes.pending_trouble(PROJECT) == ()


def test_idempotency_key_covers_the_trouble_it_names() -> None:
    first = TroubleEvent(PROJECT, TroubleSignal.STUCK_WORK, "a", recorded_at=1.0)
    second = TroubleEvent(PROJECT, TroubleSignal.REPEATED_ASK, "b", recorded_at=2.0)
    last = 1_800_000_000.0
    assert pass_idempotency_key(PROJECT, last, [first]) == pass_idempotency_key(
        PROJECT, last, [first]
    )
    assert pass_idempotency_key(PROJECT, last, [first]) != pass_idempotency_key(PROJECT, last)
    assert pass_idempotency_key(PROJECT, last, [first]) != pass_idempotency_key(
        PROJECT, last, [first, second]
    )


async def test_new_trouble_after_unrecorded_pass_gets_a_new_key() -> None:
    clock = FakeClock()
    host = FakeHost(last={PROJECT: clock.now}, fail_record=True)
    passes = AuditorPasses(host, clock=clock)
    passes.record_trouble_signal(PROJECT, TroubleSignal.STUCK_WORK)
    clock.now += PASS_TICK_S
    await passes.check_once()
    # Delivered, but the pass couldn't be recorded: its trouble stays queued.
    assert len(host.delivered) == 1
    host.fail_record = False
    passes.record_trouble_signal(PROJECT, TroubleSignal.USER_FRUSTRATION, detail="new")
    clock.now += PASS_TICK_S
    await passes.check_once()
    assert len(host.delivered) == 2
    assert host.delivered[0][1] != host.delivered[1][1]
    assert "user_frustration" in host.delivered[1][2]


async def test_repeated_failures_back_off_and_reset_on_success() -> None:
    clock = FakeClock()
    host = FakeHost(accept=False, last={PROJECT: clock.now - PASS_INTERVAL_S})
    passes = AuditorPasses(host, clock=clock)
    attempts: list[float] = []
    start = clock.now
    for _ in range(int(600 / PASS_TICK_S)):
        before = len(host.delivered)
        await passes.check_once()
        if len(host.delivered) > before:
            attempts.append(clock.now - start)
        clock.now += PASS_TICK_S
    # 1st failure retries next tick; then 30 s, 60 s, 120 s, then 300 s at most.
    assert attempts[:6] == [0, 15, 45, 105, 225, 525]
    host.accept = True
    clock.now += 300
    await passes.check_once()
    assert host.last[PROJECT] == clock.now
    # After a success the backoff resets: the next failure retries on the next tick.
    host.accept = False
    host.last[PROJECT] = clock.now - PASS_INTERVAL_S
    count = len(host.delivered)
    await passes.check_once()
    clock.now += PASS_TICK_S
    await passes.check_once()
    assert len(host.delivered) == count + 2


@dataclass
class SlowHost(FakeHost):
    slow: str = PROJECT
    release: asyncio.Event = field(default_factory=asyncio.Event)

    async def deliver_pass(self, project_id: str, idempotency_key: str, text: str) -> bool:
        if project_id == self.slow:
            await self.release.wait()
        return await super().deliver_pass(project_id, idempotency_key, text)


async def test_slow_project_does_not_delay_another_projects_trouble_pass() -> None:
    clock, other = FakeClock(), "c" * 32
    host = SlowHost(projects=[PROJECT, other], last={PROJECT: clock.now, other: clock.now})
    passes = AuditorPasses(host, clock=clock)
    passes.record_trouble_signal(PROJECT, TroubleSignal.STUCK_WORK)
    passes.record_trouble_signal(other, TroubleSignal.STUCK_WORK)
    clock.now += PASS_TICK_S
    first = asyncio.create_task(passes.check_once())
    await asyncio.wait_for(_until(lambda: len(host.delivered) == 1), timeout=1)
    assert host.delivered[0][0] == other
    # A later tick runs while the slow project is still delivering, and skips it.
    passes.record_trouble_signal(other, TroubleSignal.REPEATED_ASK)
    clock.now += PASS_TICK_S
    await asyncio.wait_for(passes.check_once(), timeout=1)
    assert [project for project, _, _ in host.delivered] == [other, other]
    assert not first.done()
    host.release.set()
    await asyncio.wait_for(first, timeout=1)
    assert [project for project, _, _ in host.delivered] == [other, other, PROJECT]


async def _until(condition: Any) -> None:
    while not condition():
        await asyncio.sleep(0)


async def test_loop_starts_and_stops_cleanly() -> None:
    host = FakeHost()
    passes = AuditorPasses(host, tick_s=0.01)
    passes.start()
    await asyncio.wait_for(_until(lambda: PROJECT in host.last), timeout=2)
    await passes.stop()
    assert PROJECT in host.last


# --- routes -------------------------------------------------------------------------


class HeaderAuth(AuthProvider):
    def get_user_id(self, request: HTTPConnection) -> str | None:
        return request.headers.get("x-user")


LEVELS = {
    "manager": LEVEL_MANAGE,
    "editor": LEVEL_READ + 1,
    "viewer": LEVEL_READ,
    "alice": LEVEL_READ + 1,
    "bob": LEVEL_READ,
    "carol": LEVEL_MANAGE,
}


def _client(store: InMemoryAuditActionStore, layers: Layers) -> TestClient:
    def agent_level(_request: Request, agent_id: str, user_id: str | None) -> int | None:
        return LEVELS.get(user_id or "") if agent_id == AGENT else None

    app = FastAPI()
    app.include_router(
        create_omni_auditor_router(
            store,
            auth_provider=HeaderAuth(),
            agent_level=agent_level,
            revert_for=lambda _request, _agent: layers.revert,
        ),
        prefix="/v1",
    )

    @app.exception_handler(OmnigentError)
    async def _error(_request: Request, exc: OmnigentError) -> JSONResponse:
        return JSONResponse({"code": exc.code}, status_code=exc.http_status)

    return TestClient(app)


def test_routes_list_and_manager_undo() -> None:
    store, layers = InMemoryAuditActionStore(), Layers()
    record = _record(store)
    client = _client(store, layers)
    base = f"/v1/omni-agents/{AGENT}/audit-actions"

    viewer = client.get(base, headers={"x-user": "viewer"}).json()["actions"]
    assert [a["id"] for a in viewer] == [record.id]
    assert viewer[0]["undo_available"] is False
    manager = client.get(base, headers={"x-user": "manager"}).json()["actions"]
    assert manager[0]["undo_available"] is True and manager[0]["status"] == "applied"

    assert client.get(base, headers={"x-user": "stranger"}).status_code == 404
    assert client.get(base).status_code == 401
    undo = f"{base}/{record.id}/undo"
    assert client.post(undo, headers={"x-user": "editor"}).status_code == 403
    agent_call = client.post(undo, headers={"x-user": "manager", ORCHESTRATION_SOURCE_HEADER: "1"})
    assert agent_call.status_code == 403
    assert layers.reverts == []

    done = client.post(undo, headers={"x-user": "manager"})
    assert done.status_code == 200
    body = done.json()
    assert (body["status"], body["do_not_redo"], body["undone_by"]) == ("undone", True, "manager")
    assert body["undo_available"] is False
    assert layers.text["mandate"] == "before"
    missing = client.post(f"{base}/{'d' * 32}/undo", headers={"x-user": "manager"})
    assert missing.status_code == 404


def test_invalid_action_id_is_not_found() -> None:
    store, layers = InMemoryAuditActionStore(), Layers()
    client = _client(store, layers)
    base = f"/v1/omni-agents/{AGENT}/audit-actions"
    for bad in ("not-hex", "A" * 32, "a" * 33, "%2e%2e"):
        assert client.post(f"{base}/{bad}/undo", headers={"x-user": "manager"}).status_code == 404


def test_personal_preferences_edit_is_private_to_its_owner() -> None:
    store, layers = InMemoryAuditActionStore(), Layers()
    layers.text["prefs"] = "alice after"
    shared = _record(store)
    personal = store.record_action(
        AGENT,
        layer=LearningLayer.PERSONAL_PREFERENCES,
        target_id="prefs",
        summary="Keep Alice's updates to three bullets",
        before_snapshot="alice private before",
        after_snapshot="alice private after",
        owner="alice",
    )
    client = _client(store, layers)
    base = f"/v1/omni-agents/{AGENT}/audit-actions"

    def listed(user: str) -> dict[str, dict[str, Any]]:
        response = client.get(base, headers={"x-user": user})
        assert response.status_code == 200
        return {a["id"]: a for a in response.json()["actions"]}

    alice = listed("alice")
    assert set(alice) == {shared.id, personal.id}
    assert alice[personal.id]["after_snapshot"] == "alice private after"
    assert alice[personal.id]["undo_available"] is True
    assert alice[shared.id]["undo_available"] is False
    for other in ("bob", "carol"):
        seen = listed(other)
        assert set(seen) == {shared.id}
        assert "alice private" not in str(seen)
    assert listed("carol")[shared.id]["undo_available"] is True

    undo = f"{base}/{personal.id}/undo"
    for other in ("bob", "carol"):
        response = client.post(undo, headers={"x-user": other})
        assert response.status_code == 404
        assert "alice private" not in response.text
    agent_call = client.post(undo, headers={"x-user": "alice", ORCHESTRATION_SOURCE_HEADER: "1"})
    assert agent_call.status_code == 403
    assert layers.reverts == []
    assert store.get_action(AGENT, personal.id).status is AuditActionStatus.APPLIED

    done = client.post(undo, headers={"x-user": "alice"})
    assert done.status_code == 200
    assert (done.json()["status"], done.json()["undone_by"]) == ("undone", "alice")
    assert layers.text["prefs"] == "alice private before"
    # Shared layers stay the Managers' to undo, even for the owner of a personal edit.
    assert client.post(f"{base}/{shared.id}/undo", headers={"x-user": "alice"}).status_code == 403
    assert client.post(f"{base}/{shared.id}/undo", headers={"x-user": "carol"}).status_code == 200
