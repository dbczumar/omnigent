"""Tests for where a task's first worker starts when no chat or Lead saves a host."""

from __future__ import annotations

import asyncio
import itertools
import threading
import time
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

import pytest

import omnigent.stores.host_store as host_store_module
from omnigent.factory import ticket_workers
from omnigent.harness_plugins import CODEX_NATIVE_CODING_AGENT
from omnigent.host.frames import HostHelloFrame
from omnigent.host.host_load import HostLoad
from omnigent.server.host_registry import HostRegistry

OWNER = "owner-1"
CODEX = CODEX_NATIVE_CODING_AGENT.harness


@dataclass
class _Socket:
    sent: list[str] = field(default_factory=list)

    async def send_text(self, data: str) -> None:
        self.sent.append(data)

    async def receive_text(self) -> str:
        await asyncio.sleep(3600)
        return ""


class _Hosts:
    """The host store: the owner's hosts, most recently active first."""

    def __init__(self, hosts: list[SimpleNamespace]) -> None:
        self._hosts = hosts

    def list_hosts(self, user_id: str) -> list[SimpleNamespace]:
        return list(self._hosts)

    def is_online(self, host_id: str) -> bool:
        return any(host.host_id == host_id for host in self._hosts)


class _Counts:
    def __init__(self, counts: dict[str, int] | None = None) -> None:
        self.counts = counts or {}

    def count_active_sessions_by_host(self, host_ids: Any) -> dict[str, int]:
        return {host_id: self.counts.get(host_id, 0) for host_id in host_ids}


class _Placements:
    """Stands in for TicketWorkers' record of workers it just placed."""

    def __init__(self) -> None:
        self.placed: list[str] = []

    def pending_placements(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for host in self.placed:
            counts[host] = counts.get(host, 0) + 1
        return counts

    def record_placement(self, host_id: str) -> None:
        self.placed.append(host_id)


# Each row is more recently active than the one before it, like the store's list order.
_ROW_CLOCK = itertools.count()


def _row(
    host_id: str,
    harnesses: dict | None = None,
    *,
    sandbox: str | None = None,
    load: HostLoad | None = None,
    load_at: int | None = None,
) -> Any:
    return SimpleNamespace(
        host_id=host_id,
        name=host_id,
        sandbox_provider=sandbox,
        configured_harnesses=harnesses,
        updated_at=1_000_000 - next(_ROW_CLOCK),
        load_sample=load,
        load_sample_at=load_at,
    )


def _connect(
    registry: HostRegistry, host_id: str, *, load1: float, harnesses: dict | None = None
) -> None:
    hello = HostHelloFrame(
        version="0.1.0", frame_protocol_version=1, name=host_id, configured_harnesses=harnesses
    )
    conn = registry.register(host_id, _Socket(), hello, owner=OWNER)
    conn.host_load = HostLoad(load1=load1, cpu_count=8)
    conn.host_load_at = time.time()


def _app(
    rows: list[Any], registry: HostRegistry | None = None, placements: _Placements | None = None
) -> Any:
    state = SimpleNamespace(host_store=_Hosts(rows))
    if registry is not None:
        state.host_registry = registry
    if placements is not None:
        state.ticket_workers = placements
    return SimpleNamespace(state=state)


def _factory(counts: dict[str, int] | None = None) -> Any:
    return SimpleNamespace(
        identities=SimpleNamespace(
            list_identities=lambda project_id, limit=None: SimpleNamespace(items=[])
        ),
        _sessions=_Counts(counts),
    )


def _project() -> Any:
    return SimpleNamespace(id="project-1", user_id=OWNER, name="Agent", config={"omni_agent": {}})


@pytest.fixture(autouse=True)
def _every_host_live(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(host_store_module, "host_is_live", lambda host, *a, **k: True)


def test_the_least_busy_host_takes_the_task_not_the_most_recent() -> None:
    registry = HostRegistry()
    _connect(registry, "busy", load1=6.5)
    _connect(registry, "idle", load1=2.2)
    rows = [_row("busy"), _row("idle")]

    placement = ticket_workers._task_placement(
        _app(rows, registry), _factory({"busy": 9, "idle": 5}), _project(), None
    )

    assert placement is not None and placement[0] == "idle"


def test_a_lighter_host_that_needs_sign_in_loses_to_a_ready_one() -> None:
    """The store hasn't heard yet; only the live connection says sign-in is needed."""
    registry = HostRegistry()
    _connect(registry, "needs_auth", load1=0.5, harnesses={CODEX: "needs-auth"})
    _connect(registry, "ready", load1=5.0, harnesses={CODEX: True})
    rows = [_row("needs_auth"), _row("ready")]

    placement = ticket_workers._task_placement(
        _app(rows, registry), _factory({"ready": 3}), _project(), None, CODEX
    )

    assert placement is not None and placement[0] == "ready"


def test_with_no_harness_known_an_idle_host_with_nothing_ready_is_passed_over() -> None:
    """The default agent needs a ready harness; an idle host where all need sign-in has none."""
    registry = HostRegistry()
    _connect(registry, "all_auth", load1=0.1, harnesses={CODEX: "needs-auth"})
    _connect(registry, "ready", load1=5.0, harnesses={CODEX: True})
    rows = [_row("all_auth"), _row("ready")]

    placement = ticket_workers._task_placement(
        _app(rows, registry), _factory({"ready": 3}), _project(), None
    )

    assert placement is not None and placement[0] == "ready"


def test_a_sandbox_host_is_never_picked_even_when_idle() -> None:
    registry = HostRegistry()
    _connect(registry, "sandbox", load1=0.0)
    _connect(registry, "owned", load1=4.0)
    rows = [_row("sandbox", sandbox="islo"), _row("owned")]

    placement = ticket_workers._task_placement(_app(rows, registry), _factory(), _project(), None)

    assert placement is not None and placement[0] == "owned"


def test_a_burst_of_tasks_spreads_over_equally_idle_hosts() -> None:
    registry = HostRegistry()
    _connect(registry, "a", load1=1.0)
    _connect(registry, "b", load1=1.0)
    placements = _Placements()
    app = _app([_row("a"), _row("b")], registry, placements)

    first = ticket_workers._task_placement(app, _factory(), _project(), None)
    assert first is not None
    # A lookup alone counts nothing; the start records the host once the worker lands.
    assert placements.placed == []
    placements.record_placement(first[0])
    second = ticket_workers._task_placement(app, _factory(), _project(), None)

    assert second is not None
    assert {first[0], second[0]} == {"a", "b"}


def test_with_no_host_connected_here_the_most_recent_live_host_takes_it() -> None:
    """Another replica may hold the connections; the store's recency order still works."""
    placement = ticket_workers._task_placement(
        _app([_row("recent"), _row("older")], HostRegistry()), _factory(), _project(), None
    )

    assert placement is not None and placement[0] == "recent"


def test_without_a_registry_the_recency_pick_skips_a_host_needing_sign_in() -> None:
    rows = [_row("stale", {CODEX: "needs-auth"}), _row("ready", {CODEX: True})]

    placement = ticket_workers._task_placement(_app(rows), _factory(), _project(), None, CODEX)

    assert placement is not None and placement[0] == "ready"


def test_with_no_harness_known_the_recency_pick_skips_a_host_with_nothing_ready() -> None:
    rows = [_row("first", {CODEX: "needs-auth"}), _row("second")]

    placement = ticket_workers._task_placement(_app(rows), _factory(), _project(), None)

    assert placement is not None and placement[0] == "second"


def test_the_worker_harness_is_the_agents_saved_one_when_the_role_names_none() -> None:
    factory = SimpleNamespace(
        identities=SimpleNamespace(
            get_identity=lambda project_id, role_id: SimpleNamespace(agent_id=None)
        ),
        agent_store=None,
    )
    project = SimpleNamespace(id="project-1", config={"omni_agent": {"worker_harness": CODEX}})

    assert ticket_workers._worker_harness(factory, project, "role-1") == CODEX


def test_placements_count_for_a_minute_then_expire(monkeypatch: pytest.MonkeyPatch) -> None:
    workers = ticket_workers.TicketWorkers.__new__(ticket_workers.TicketWorkers)
    workers._placements = []
    workers._placements_lock = threading.Lock()
    clock = [1000.0]
    monkeypatch.setattr(ticket_workers.time, "monotonic", lambda: clock[0])

    workers.record_placement("a")
    workers.record_placement("a")
    assert workers.pending_placements() == {"a": 2}
    clock[0] += ticket_workers._PENDING_PLACEMENT_S + 1
    assert workers.pending_placements() == {}


def test_no_owned_host_that_can_run_the_harness_leaves_the_task_unplaced() -> None:
    rows = [_row("missing", {CODEX: False}), _row("auth", {CODEX: "needs-auth"})]

    assert ticket_workers._task_placement(_app(rows), _factory(), _project(), None, CODEX) is None


def test_a_hot_recent_host_loses_to_a_cool_host_held_by_another_replica() -> None:
    """The cool host's tunnel is on another replica, so only its stored sample shows its load."""
    registry = HostRegistry()
    _connect(registry, "hot", load1=60.0)
    rows = [
        _row("hot", load=None),
        _row("cool", load=HostLoad(load1=0.5, cpu_count=8), load_at=int(time.time())),
    ]

    placement = ticket_workers._task_placement(_app(rows, registry), _factory(), _project(), None)

    assert placement is not None and placement[0] == "cool"


def test_an_overloaded_host_here_loses_to_a_cool_stored_host_however_it_is_listed() -> None:
    registry = HostRegistry()
    _connect(registry, "hot", load1=60.0)
    rows = [
        _row("cool", load=HostLoad(load1=0.5, cpu_count=8), load_at=int(time.time())),
        _row("hot", load=None),
    ]

    placement = ticket_workers._task_placement(_app(rows, registry), _factory(), _project(), None)

    assert placement is not None and placement[0] == "cool"


def test_a_host_with_no_load_sample_does_not_beat_a_known_cool_host() -> None:
    rows = [
        _row("unmeasured"),
        _row("cool", load=HostLoad(load1=0.5, cpu_count=8), load_at=int(time.time())),
    ]

    placement = ticket_workers._task_placement(_app(rows), _factory(), _project(), None)

    assert placement is not None and placement[0] == "cool"


def test_a_stale_stored_sample_is_unknown_so_the_fresh_host_wins() -> None:
    rows = [
        _row("stale_cool", load=HostLoad(load1=0.1, cpu_count=8), load_at=int(time.time()) - 600),
        _row("fresh_warm", load=HostLoad(load1=4.0, cpu_count=8), load_at=int(time.time())),
    ]

    placement = ticket_workers._task_placement(_app(rows), _factory(), _project(), None)

    assert placement is not None and placement[0] == "fresh_warm"
