"""When an Omni Agent's auditor gets its review passes, and what each pass says.

The loop runs against a stand-in Factory that keeps project configs in memory, so a fresh
loop over the same stand-in is a server restart. The stand-in's settings write is the real
compare-and-set rule.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from omnigent.factory.project_settings import (
    AUDIT_LAST_PASS_SETTING,
    factory_enabled,
    factory_settings,
)
from omnigent.omni_agents import OMNI_AGENT_CONFIG_KEY
from omnigent.omni_agents import auditor_passes as passes_module
from omnigent.omni_agents.auditor import AUDITOR_IDENTITY_UUID
from omnigent.omni_agents.auditor_passes import (
    PASS_INTERVAL_S,
    AuditorPasses,
    install,
    pass_interval_seconds,
    passes_enabled,
    request_audit_pass,
)
from omnigent.planes.project_records import retired_identities
from omnigent.stores.project_store import FACTORY_CONFIG_KEY

pytestmark = pytest.mark.asyncio

PROJECT = uuid.uuid4().hex
OTHER = uuid.uuid4().hex
OWNER = "alice@example.com"
SESSION = uuid.uuid4().hex
TICK = 30.0
START = 1_700_000_000.0


@dataclass
class Store:
    """The stand-in's rows: project configs, auditors, and the auditor's live session."""

    configs: dict[str, dict[str, Any]] = field(default_factory=dict)
    auditors: set[str] = field(default_factory=set)
    active: dict[str, str] = field(default_factory=dict)
    live: dict[str, SimpleNamespace] = field(default_factory=dict)
    # When quiet, only the recorded updates below count as activity on a project.
    quiet: bool = False
    # (project_id, updated_at, the session's project-identity label value or None)
    session_updates: list[tuple[str, int, str | None]] = field(default_factory=list)
    # (project_id, updated_at) of each ticket change.
    ticket_updates: list[tuple[str, int]] = field(default_factory=list)


class _Identities:
    def __init__(self, store: Store) -> None:
        self._store = store

    def projects_with_identity_page(
        self, identity_id: str, *, after: tuple[int, str] | None, limit: int
    ) -> list[tuple[int, str]]:
        assert identity_id == AUDITOR_IDENTITY_UUID
        pairs = [(0, project_id) for project_id in sorted(self._store.auditors)]
        return [pair for pair in pairs if after is None or pair > after][:limit]

    def get_identity(self, project_id: str, identity_id: str) -> Any:
        if project_id not in self._store.auditors:
            return None
        return SimpleNamespace(
            id=identity_id,
            active_session_id=self._store.active.get(project_id),
            created_at=int(START),
        )


class _Settings:
    def __init__(self, store: Store) -> None:
        self._store = store

    def projects_turned_on(self, projects: dict[str, dict[str, Any]]) -> set[str]:
        return {project_id for project_id, config in projects.items() if factory_enabled(config)}

    def record_audit_pass(self, project_id: str, *, expected: int | None, at: int) -> bool:
        settings = self._store.configs[project_id].setdefault(FACTORY_CONFIG_KEY, {})
        if settings.get(AUDIT_LAST_PASS_SETTING) != expected:
            return False
        settings[AUDIT_LAST_PASS_SETTING] = at
        return True


class _Tickets:
    def __init__(self, store: Store) -> None:
        self._store = store

    def notification_owner_generation(self, owner: str | None) -> None:
        return None

    def project_changed_since(self, project_id: str, since: int) -> bool:
        if not self._store.quiet:
            return True
        return any(
            project == project_id and updated >= since
            for project, updated in self._store.ticket_updates
        )


class _Conversations:
    def __init__(self, store: Store) -> None:
        self._store = store

    def get_item(self, session_id: str, item_id: str) -> None:
        return None

    def factory_delivery_saved(self, session_id: str, input_id: str) -> bool:
        return False

    def project_sessions_updated_since(
        self, project_id: str, since: int, *, exclude: tuple[str, str]
    ) -> bool:
        if not self._store.quiet:
            return True
        return any(
            project == project_id and updated >= since and identity != exclude[1]
            for project, updated, identity in self._store.session_updates
        )


class _Factory:
    def __init__(self, store: Store) -> None:
        self._store = store
        self.identities = _Identities(store)
        self.settings = _Settings(store)
        self.tickets = _Tickets(store)
        self.conversation_store = _Conversations(store)

    def background_enabled(self) -> bool:
        return True

    def enabled_for(self, owner: str | None) -> bool:
        return True

    def projects(self, project_ids: Any) -> dict[str, SimpleNamespace]:
        return {
            project_id: SimpleNamespace(
                id=project_id, user_id=OWNER, config=self._store.configs[project_id]
            )
            for project_id in project_ids
            if project_id in self._store.configs
        }

    def live_identity_session(self, project: Any, identity: Any) -> Any:
        session = self._store.live.get(project.id)
        return (
            session if session is not None and session.id == identity.active_session_id else None
        )


class _Delivery:
    def __init__(self) -> None:
        self.sent: list[tuple[str, Any]] = []
        self.reply: bool | None = True

    async def deliver(self, session_id: str, request: Any) -> bool | None:
        self.sent.append((session_id, request))
        return self.reply


class _Clock:
    def __init__(self, now: float) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def _omni_config(*, enabled: bool = True, retired: bool = False) -> dict[str, Any]:
    settings: dict[str, Any] = {"enabled": enabled}
    if retired:
        settings["retired_roles"] = {AUDITOR_IDENTITY_UUID: {"retired_at": 1, "reason": "x"}}
    return {OMNI_AGENT_CONFIG_KEY: {"v": 1, "instructions": "Help."}, FACTORY_CONFIG_KEY: settings}


def _store(*, projects: tuple[str, ...] = (PROJECT,)) -> Store:
    store = Store()
    for project_id in projects:
        store.configs[project_id] = _omni_config()
        store.auditors.add(project_id)
    return store


def _loop(
    store: Store,
    clock: _Clock,
    delivery: _Delivery,
    *,
    starts: list[str] | None = None,
    owned: Any = None,
) -> AuditorPasses:
    async def start_role(project: Any, identity_id: str) -> str | None:
        if starts is not None:
            starts.append(project.id)
        store.active[project.id] = SESSION
        store.live[project.id] = SimpleNamespace(id=SESSION, live_status="idle")
        return SESSION

    async def owned_projects(ids: list[str]) -> list[str]:
        return owned(ids) if owned is not None else list(ids)

    return AuditorPasses(
        _Factory(store),  # type: ignore[arg-type]
        delivery,  # type: ignore[arg-type]
        start_role,
        owned_projects=owned_projects,
        interval_s=PASS_INTERVAL_S,
        tick_s=TICK,
        clock=clock,
    )


def _text(request: Any) -> str:
    return request.text


def _recorded(store: Store, project_id: str = PROJECT) -> Any:
    return factory_settings(store.configs[project_id]).get(AUDIT_LAST_PASS_SETTING)


async def test_the_first_look_starts_the_interval_without_a_pass() -> None:
    store, clock, delivery = _store(), _Clock(START), _Delivery()
    loops = _loop(store, clock, delivery)
    await loops.check_once()
    assert delivery.sent == []
    assert _recorded(store) == int(START)


async def test_a_pass_is_due_once_fifteen_minutes_have_passed() -> None:
    store, clock, delivery = _store(), _Clock(START), _Delivery()
    loops = _loop(store, clock, delivery)
    await loops.check_once()
    clock.now = START + PASS_INTERVAL_S - TICK
    await loops.check_once()
    assert delivery.sent == []
    clock.now = START + PASS_INTERVAL_S
    await loops.check_once()
    assert len(delivery.sent) == 1
    session_id, request = delivery.sent[0]
    assert session_id == SESSION
    assert request.project_id == PROJECT
    assert request.automatic == passes_module.PASS_ORIGIN
    assert _text(request).startswith("Audit pass (scheduled): review what's new since ")
    since = datetime.fromtimestamp(int(START), UTC).isoformat(timespec="seconds")
    assert since in _text(request)
    assert _recorded(store) == int(clock.now)


async def test_a_session_is_started_only_when_a_pass_is_due() -> None:
    store, clock, delivery = _store(), _Clock(START), _Delivery()
    starts: list[str] = []
    loops = _loop(store, clock, delivery, starts=starts)
    await loops.check_once()
    assert starts == []
    clock.now = START + PASS_INTERVAL_S
    await loops.check_once()
    assert starts == [PROJECT]
    # Its session is live now, so the next pass starts nothing.
    clock.now += PASS_INTERVAL_S
    await loops.check_once()
    assert starts == [PROJECT]
    assert len(delivery.sent) == 2


async def test_an_on_demand_request_is_due_once_the_tick_is_quiet() -> None:
    store, clock, delivery = _store(), _Clock(START), _Delivery()
    loops = _loop(store, clock, delivery)
    await loops.check_once()
    loops.request(PROJECT, "a task went quiet", ["https://example.invalid/ticket/1"])
    await loops.check_once()
    assert delivery.sent == []
    clock.now = START + TICK
    await loops.check_once()
    assert len(delivery.sent) == 1
    text = _text(delivery.sent[0][1])
    assert text.startswith("Audit pass (requested): review what's new since ")
    assert "a task went quiet" in text
    assert "https://example.invalid/ticket/1" in text
    assert "Audit pass (scheduled)" not in text


async def test_a_burst_of_requests_makes_one_pass() -> None:
    store, clock, delivery = _store(), _Clock(START), _Delivery()
    loops = _loop(store, clock, delivery)
    await loops.check_once()
    for index in range(5):
        clock.now = START + index
        loops.request(PROJECT, f"sign {index}")
    clock.now = START + 4 + TICK
    await loops.check_once()
    await loops.check_once()
    assert len(delivery.sent) == 1
    assert _text(delivery.sent[0][1]).startswith("Audit pass (requested):")
    assert "sign 4" in _text(delivery.sent[0][1])


async def test_a_request_that_keeps_arriving_still_passes_within_the_max_wait() -> None:
    store, clock, delivery = _store(), _Clock(START), _Delivery()
    loops = _loop(store, clock, delivery)
    await loops.check_once()
    for step in range(0, 100, 5):
        clock.now = START + step
        loops.request(PROJECT, "busy")
        await loops.check_once()
    assert len(delivery.sent) == 1


async def test_no_pass_is_delivered_while_the_session_is_mid_turn() -> None:
    store, clock, delivery = _store(), _Clock(START), _Delivery()
    loops = _loop(store, clock, delivery)
    await loops.check_once()
    clock.now = START + PASS_INTERVAL_S
    store.active[PROJECT] = SESSION
    store.live[PROJECT] = SimpleNamespace(id=SESSION, live_status="running")
    await loops.check_once()
    assert delivery.sent == []
    assert _recorded(store) == int(START)
    store.live[PROJECT] = SimpleNamespace(id=SESSION, live_status="idle")
    await loops.check_once()
    assert len(delivery.sent) == 1


async def test_the_last_pass_time_survives_a_restart() -> None:
    store, clock, delivery = _store(), _Clock(START), _Delivery()
    await _loop(store, clock, delivery).check_once()
    clock.now = START + PASS_INTERVAL_S
    await _loop(store, clock, delivery).check_once()
    assert len(delivery.sent) == 1
    # A new loop, as after a restart, doesn't pass again before the interval has passed...
    clock.now = START + PASS_INTERVAL_S + 60
    await _loop(store, clock, delivery).check_once()
    assert len(delivery.sent) == 1
    # ...and doesn't skip the next one either.
    clock.now = START + 2 * PASS_INTERVAL_S
    await _loop(store, clock, delivery).check_once()
    assert len(delivery.sent) == 2


async def test_a_pass_runs_on_schedule_even_when_the_last_turn_set_nothing() -> None:
    store, clock, delivery = _store(), _Clock(START), _Delivery()
    loops = _loop(store, clock, delivery)
    await loops.check_once()
    clock.now = START + PASS_INTERVAL_S
    await loops.check_once()
    # Nothing the auditor did in that turn is read: the next pass is due from the time
    # the last one started, not from anything it recorded.
    clock.now = START + 2 * PASS_INTERVAL_S
    await loops.check_once()
    assert len(delivery.sent) == 2
    assert delivery.sent[0][1].stable_id != delivery.sent[1][1].stable_id


async def test_a_deferred_pass_is_sent_again_with_the_same_id() -> None:
    store, clock, delivery = _store(), _Clock(START), _Delivery()
    delivery.reply = None
    loops = _loop(store, clock, delivery)
    await loops.check_once()
    clock.now = START + PASS_INTERVAL_S
    await loops.check_once()
    delivery.reply = True
    clock.now += TICK
    await loops.check_once()
    assert len(delivery.sent) == 2
    assert delivery.sent[0][1].stable_id == delivery.sent[1][1].stable_id
    assert _recorded(store) == int(clock.now)


async def test_a_refused_pass_is_recorded_so_it_is_not_retried_every_tick() -> None:
    store, clock, delivery = _store(), _Clock(START), _Delivery()
    delivery.reply = False
    loops = _loop(store, clock, delivery)
    await loops.check_once()
    clock.now = START + PASS_INTERVAL_S
    await loops.check_once()
    clock.now += TICK
    await loops.check_once()
    assert len(delivery.sent) == 1


async def test_a_retired_auditor_and_a_project_with_factory_off_get_no_passes() -> None:
    store = _store(projects=(PROJECT, OTHER))
    store.configs[PROJECT] = _omni_config(retired=True)
    store.configs[OTHER] = _omni_config(enabled=False)
    clock, delivery = _Clock(START), _Delivery()
    loops = _loop(store, clock, delivery)
    await loops.check_once()
    clock.now = START + 2 * PASS_INTERVAL_S
    await loops.check_once()
    assert delivery.sent == []
    assert AUDITOR_IDENTITY_UUID in retired_identities(factory_settings(store.configs[PROJECT]))


async def test_only_the_projects_this_replica_owns_get_passes() -> None:
    store = _store(projects=(PROJECT, OTHER))
    clock, delivery = _Clock(START), _Delivery()
    loops = _loop(store, clock, delivery, owned=lambda ids: [i for i in ids if i == OTHER])
    await loops.check_once()
    clock.now = START + PASS_INTERVAL_S
    await loops.check_once()
    assert [request.project_id for _, request in delivery.sent] == [OTHER]


async def test_request_audit_pass_reaches_the_installed_loop_only() -> None:
    store, clock, delivery = _store(), _Clock(START), _Delivery()
    loops = _loop(store, clock, delivery)
    request_audit_pass(PROJECT, "nothing installed")  # a no-op, not an error
    install(loops)
    try:
        request_audit_pass(PROJECT, "installed", ["link"])
        assert loops._requests[PROJECT].reason == "installed"
        assert loops._requests[PROJECT].links == ("link",)
    finally:
        install(None)


async def test_the_interval_and_the_switch_come_from_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(passes_module.PASS_INTERVAL_ENV, raising=False)
    monkeypatch.delenv(passes_module.PASSES_ENV, raising=False)
    assert pass_interval_seconds() == PASS_INTERVAL_S
    assert passes_enabled()
    monkeypatch.setenv(passes_module.PASS_INTERVAL_ENV, "5")
    assert pass_interval_seconds() == 5.0
    monkeypatch.setenv(passes_module.PASS_INTERVAL_ENV, "not a number")
    assert pass_interval_seconds() == PASS_INTERVAL_S
    monkeypatch.setenv(passes_module.PASSES_ENV, "0")
    assert not passes_enabled()


async def test_a_quiet_agent_gets_no_turn_and_its_last_pass_advances() -> None:
    store, clock, delivery = _store(), _Clock(START), _Delivery()
    store.quiet = True
    loops = _loop(store, clock, delivery)
    await loops.check_once()
    clock.now = START + PASS_INTERVAL_S
    await loops.check_once()
    assert delivery.sent == []
    assert _recorded(store) == int(clock.now)


async def test_a_session_updated_since_the_last_pass_makes_the_pass_due() -> None:
    store, clock, delivery = _store(), _Clock(START), _Delivery()
    store.quiet = True
    loops = _loop(store, clock, delivery)
    await loops.check_once()
    store.session_updates.append((PROJECT, int(START) + 100, None))
    clock.now = START + PASS_INTERVAL_S
    await loops.check_once()
    assert len(delivery.sent) == 1
    assert _text(delivery.sent[0][1]).startswith("Audit pass (scheduled):")


async def test_a_ticket_update_since_the_last_pass_makes_the_pass_due() -> None:
    store, clock, delivery = _store(), _Clock(START), _Delivery()
    store.quiet = True
    loops = _loop(store, clock, delivery)
    await loops.check_once()
    store.ticket_updates.append((PROJECT, int(START) + 100))
    clock.now = START + PASS_INTERVAL_S
    await loops.check_once()
    assert len(delivery.sent) == 1


async def test_the_auditors_own_session_updating_does_not_count_as_activity() -> None:
    store, clock, delivery = _store(), _Clock(START), _Delivery()
    store.quiet = True
    loops = _loop(store, clock, delivery)
    await loops.check_once()
    store.session_updates.append((PROJECT, int(START) + 100, AUDITOR_IDENTITY_UUID))
    clock.now = START + PASS_INTERVAL_S
    await loops.check_once()
    assert delivery.sent == []
    assert _recorded(store) == int(clock.now)


async def test_an_on_demand_request_delivers_even_when_the_agent_is_quiet() -> None:
    store, clock, delivery = _store(), _Clock(START), _Delivery()
    store.quiet = True
    loops = _loop(store, clock, delivery)
    await loops.check_once()
    loops.request(PROJECT, "a person corrected the mandate")
    clock.now = START + 1 + TICK
    await loops.check_once()
    assert len(delivery.sent) == 1
    assert _text(delivery.sent[0][1]).startswith("Audit pass (requested):")
