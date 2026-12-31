"""Tests for moving a ticket's worker to a healthy host when its own host is gone."""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from typing import Any

import pytest

from omnigent.factory import ticket_workers
from omnigent.factory.ticket_workers import TicketWorkers
from omnigent.host.host_load import HostLoad
from omnigent.server.host_registry import HostRegistry
from omnigent.stores.host_store import Host
from tests.server.test_host_placement import _Counts, _register


class _HostStore:
    """The project owner's host rows, the way placement reads them from any replica."""

    def __init__(self, hosts: dict[str, str]) -> None:
        # Host id to status, e.g. {"host_old": "offline"}.
        self.hosts = hosts

    def _row(self, host_id: str, status: str) -> Host:
        now = int(time.time())
        return Host(
            host_id=host_id,
            name=host_id,
            user_id="alice",
            status=status,
            created_at=now,
            updated_at=now,
        )

    def get_host(self, host_id: str) -> Host | None:
        status = self.hosts.get(host_id)
        return None if status is None else self._row(host_id, status)

    def list_hosts(self, user_id: str) -> list[Host]:
        if user_id != "alice":
            return []
        return [self._row(host_id, status) for host_id, status in self.hosts.items()]


class _Log:
    """What the move did to the ticket's worker and its replacement."""

    def __init__(self) -> None:
        self.archived: list[tuple[str, str | None]] = []
        self.restored: list[str] = []
        self.started: list[str] = []


def _watcher(
    registry: HostRegistry,
    hosts: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    *,
    session_overrides: dict[str, Any] | None = None,
    start_error: Exception | None = None,
) -> tuple[TicketWorkers, _Log]:
    app = SimpleNamespace(
        state=SimpleNamespace(
            host_store=_HostStore(hosts),
            host_registry=registry,
            session_archive=object(),
            session_unarchive=object(),
        )
    )
    identity = SimpleNamespace(session_overrides=session_overrides or {})
    identities = SimpleNamespace(get_identity=lambda *_: identity)
    workers = TicketWorkers(app, SimpleNamespace(_sessions=_Counts(), identities=identities))
    # The server keeps the instance here too; ranking reads its fresh placements from it.
    app.state.ticket_workers = workers
    log = _Log()

    async def archive(project, ticket, worker, involvement, *, ended):
        log.archived.append((worker.id, ended))

    async def unarchive(project, ticket, worker, involvement):
        log.restored.append(worker.id)

    async def start(project, ticket, role_id, *, placement_override=None, **_):
        if start_error is not None:
            raise start_error
        log.started.append(placement_override[0])
        return f"new_session_{len(log.started)}"

    monkeypatch.setattr(workers, "_archive", archive)
    monkeypatch.setattr(workers, "_unarchive", unarchive)
    monkeypatch.setattr(workers, "_start", start)
    monkeypatch.setattr(ticket_workers, "_workers", lambda *_: [])
    return workers, log


def _project(**config: Any) -> SimpleNamespace:
    return SimpleNamespace(id="project_1", user_id="alice", config=config)


def _worker(host_id: str | None) -> SimpleNamespace:
    return SimpleNamespace(
        id="worker_1", host_id=host_id, harness_override=None, archived=False, git_branch=None
    )


def _registry_with(*hosts: tuple[str, HostLoad | None]) -> HostRegistry:
    registry = HostRegistry()
    for host_id, load in hosts:
        _register(registry, host_id, load=load, load_at=time.time())
    return registry


def _ticket() -> SimpleNamespace:
    return SimpleNamespace(id="t1")


@pytest.mark.asyncio
async def test_a_worker_on_a_dead_host_moves_to_the_lighter_live_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    registry = _registry_with(
        ("host_b", HostLoad(load1=0.2, cpu_count=4)),
        ("host_c", HostLoad(load1=2.0, cpu_count=4)),
    )
    # host_a is offline, so it isn't in the registry at all; its row says so.
    workers, log = _watcher(
        registry, {"host_a": "offline", "host_b": "online", "host_c": "online"}, monkeypatch
    )
    moved = await workers.replace_worker(_project(), _ticket(), "role", _worker("host_a"), False)
    assert moved == ("new_session_1", "host_a", "host_b")
    assert log.started == ["host_b"]
    assert log.archived == [("worker_1", ticket_workers._MOVED)]


@pytest.mark.asyncio
async def test_a_live_host_is_kept_until_a_restart_fails_there(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    registry = _registry_with(
        ("host_a", HostLoad(load1=3.0, cpu_count=4)),
        ("host_b", HostLoad(load1=0.1, cpu_count=4)),
    )
    workers, log = _watcher(registry, {"host_a": "online", "host_b": "online"}, monkeypatch)
    kept = await workers.replace_worker(_project(), _ticket(), "role", _worker("host_a"), False)
    assert kept is None and log.archived == [] and log.started == []

    moved = await workers.replace_worker(_project(), _ticket(), "role", _worker("host_a"), True)
    assert moved == ("new_session_1", "host_a", "host_b")
    assert log.started == ["host_b"]


@pytest.mark.asyncio
async def test_the_old_host_is_never_the_target_even_when_lightest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    registry = _registry_with(
        ("host_a", HostLoad(load1=0.0, cpu_count=4)),
        ("host_b", HostLoad(load1=3.0, cpu_count=4)),
    )
    workers, log = _watcher(registry, {"host_a": "online", "host_b": "online"}, monkeypatch)
    moved = await workers.replace_worker(_project(), _ticket(), "role", _worker("host_a"), True)
    assert moved is not None and moved[2] == "host_b"
    assert log.started == ["host_b"]


@pytest.mark.asyncio
async def test_no_other_host_keeps_the_worker_where_it_is(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    registry = _registry_with(("host_a", HostLoad(load1=0.0, cpu_count=4)))
    workers, log = _watcher(registry, {"host_a": "offline"}, monkeypatch)
    moved = await workers.replace_worker(_project(), _ticket(), "role", _worker("host_a"), True)
    assert moved is None
    assert log.archived == [] and log.started == []


@pytest.mark.asyncio
async def test_a_worker_with_no_recorded_host_is_not_moved(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    registry = _registry_with(("host_b", None))
    workers, log = _watcher(registry, {"host_b": "online"}, monkeypatch)
    moved = await workers.replace_worker(_project(), _ticket(), "role", _worker(None), True)
    assert moved is None and log.archived == [] and log.started == []


@pytest.mark.asyncio
async def test_a_failed_start_puts_the_worker_back_and_moves_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The worker was archived first; a refused start must not leave it archived and lost.
    registry = _registry_with(("host_b", None))
    workers, log = _watcher(
        registry,
        {"host_a": "offline", "host_b": "online"},
        monkeypatch,
        start_error=RuntimeError("budget refused"),
    )
    moved = await workers.replace_worker(_project(), _ticket(), "role", _worker("host_a"), True)
    assert moved is None
    assert log.archived == [("worker_1", ticket_workers._MOVED)]
    assert log.restored == ["worker_1"]
    assert log.started == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("session_overrides", "config"),
    [
        ({"host_id": "host_pinned"}, {}),
        ({}, {"host_id": "host_pinned"}),
        ({}, {"host_type": "managed"}),
    ],
)
async def test_a_pinned_role_keeps_its_placement_and_is_not_moved(
    monkeypatch: pytest.MonkeyPatch, session_overrides: dict[str, Any], config: dict[str, Any]
) -> None:
    registry = _registry_with(("host_b", None))
    workers, log = _watcher(
        registry,
        {"host_a": "offline", "host_b": "online"},
        monkeypatch,
        session_overrides=session_overrides,
    )
    moved = await workers.replace_worker(
        _project(**config), _ticket(), "role", _worker("host_a"), True
    )
    assert moved is None
    assert log.archived == [] and log.started == []


@pytest.mark.asyncio
async def test_a_held_ticket_lock_delays_the_move_until_it_is_released(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    registry = _registry_with(("host_b", None))
    workers, log = _watcher(registry, {"host_a": "offline", "host_b": "online"}, monkeypatch)
    lock = asyncio.Lock()
    workers._locks[("project_1", "t1")] = lock
    await lock.acquire()
    task = asyncio.create_task(
        workers.replace_worker(_project(), _ticket(), "role", _worker("host_a"), True)
    )
    # custom-lint: disable-next=sleep-then-assert -- window in which the held lock must block
    await asyncio.sleep(0.05)
    assert not task.done() and log.archived == []
    lock.release()
    assert await task == ("new_session_1", "host_a", "host_b")
    assert log.archived and log.started == ["host_b"]


@pytest.mark.asyncio
async def test_a_host_the_cycle_already_moved_off_is_not_chosen_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    registry = _registry_with(
        ("host_b", HostLoad(load1=0.0, cpu_count=4)),
        ("host_c", HostLoad(load1=2.0, cpu_count=4)),
    )
    workers, _ = _watcher(
        registry, {"host_a": "offline", "host_b": "online", "host_c": "online"}, monkeypatch
    )
    moved = await workers.replace_worker(
        _project(), _ticket(), "role", _worker("host_a"), True, ("host_b",)
    )
    assert moved is not None and moved[2] == "host_c"


@pytest.mark.asyncio
async def test_workers_moved_in_one_pass_spread_across_hosts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Both hosts look equally idle; the first move's placement counts against its host.
    registry = _registry_with(
        ("host_b", HostLoad(load1=0.5, cpu_count=4)),
        ("host_c", HostLoad(load1=0.5, cpu_count=4)),
    )
    workers, _ = _watcher(
        registry, {"host_a": "offline", "host_b": "online", "host_c": "online"}, monkeypatch
    )
    first = await workers.replace_worker(_project(), _ticket(), "role", _worker("host_a"), True)
    second = await workers.replace_worker(_project(), _ticket(), "role", _worker("host_a"), True)
    assert first is not None and second is not None
    assert {first[2], second[2]} == {"host_b", "host_c"}
