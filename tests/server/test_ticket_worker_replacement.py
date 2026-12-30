"""Tests for moving a ticket's worker to a healthy host when its own host is gone."""

from __future__ import annotations

import time
from types import SimpleNamespace
from typing import Any

import pytest

from omnigent.factory import ticket_workers
from omnigent.factory.ticket_workers import TicketWorkers
from omnigent.host.host_load import HostLoad
from omnigent.server.host_registry import HostRegistry
from tests.server.test_host_placement import _Counts, _register


class _HostStore:
    def __init__(self, hosts: dict[str, str]) -> None:
        # Host id to status, e.g. {"host_old": "offline"}.
        self.hosts = hosts

    def get_host(self, host_id: str) -> Any:
        status = self.hosts.get(host_id)
        if status is None:
            return None
        return SimpleNamespace(status=status, updated_at=int(time.time()))


def _watcher(
    registry: HostRegistry, hosts: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> tuple[TicketWorkers, list[tuple[Any, ...]], list[str]]:
    app = SimpleNamespace(
        state=SimpleNamespace(
            host_store=_HostStore(hosts),
            host_registry=registry,
            session_archive=object(),
        )
    )
    workers = TicketWorkers(app, SimpleNamespace(_sessions=_Counts()))
    archived: list[tuple[Any, ...]] = []
    started: list[str] = []

    async def archive(project, ticket, worker, involvement, *, ended):
        archived.append((worker.id, ended))

    async def start(project, ticket, role_id, *, placement_override=None, **_):
        started.append(placement_override[0])
        return "new_session"

    monkeypatch.setattr(workers, "_archive", archive)
    monkeypatch.setattr(workers, "_start", start)
    monkeypatch.setattr(ticket_workers, "_workers", lambda *_: [])
    return workers, archived, started


def _project() -> SimpleNamespace:
    return SimpleNamespace(id="project_1", user_id="alice")


def _worker(host_id: str | None) -> SimpleNamespace:
    return SimpleNamespace(id="worker_1", host_id=host_id, harness_override=None, archived=False)


def _registry_with(*hosts: tuple[str, HostLoad | None]) -> HostRegistry:
    registry = HostRegistry()
    for host_id, load in hosts:
        _register(registry, host_id, load=load, load_at=time.time())
    return registry


@pytest.mark.asyncio
async def test_a_worker_on_a_dead_host_moves_to_the_lighter_live_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    registry = _registry_with(
        ("host_b", HostLoad(load1=0.2, cpu_count=4)),
        ("host_c", HostLoad(load1=2.0, cpu_count=4)),
    )
    # host_a is offline, so it isn't in the registry at all; its row says so.
    workers, archived, started = _watcher(
        registry, {"host_a": "offline", "host_b": "online", "host_c": "online"}, monkeypatch
    )
    moved = await workers.replace_worker(
        _project(), SimpleNamespace(id="t1"), "role", _worker("host_a"), restarted=False
    )
    assert moved == ("new_session", "host_a", "host_b")
    assert started == ["host_b"]
    assert archived == [("worker_1", ticket_workers._MOVED)]


@pytest.mark.asyncio
async def test_a_live_host_is_kept_until_a_restart_fails_there(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    registry = _registry_with(
        ("host_a", HostLoad(load1=3.0, cpu_count=4)),
        ("host_b", HostLoad(load1=0.1, cpu_count=4)),
    )
    workers, archived, started = _watcher(
        registry, {"host_a": "online", "host_b": "online"}, monkeypatch
    )
    kept = await workers.replace_worker(
        _project(), SimpleNamespace(id="t1"), "role", _worker("host_a"), restarted=False
    )
    assert kept is None and archived == [] and started == []

    moved = await workers.replace_worker(
        _project(), SimpleNamespace(id="t1"), "role", _worker("host_a"), restarted=True
    )
    assert moved == ("new_session", "host_a", "host_b")
    assert started == ["host_b"]


@pytest.mark.asyncio
async def test_the_old_host_is_never_the_target_even_when_lightest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    registry = _registry_with(
        ("host_a", HostLoad(load1=0.0, cpu_count=4)),
        ("host_b", HostLoad(load1=3.0, cpu_count=4)),
    )
    workers, _, started = _watcher(registry, {"host_a": "online", "host_b": "online"}, monkeypatch)
    moved = await workers.replace_worker(
        _project(), SimpleNamespace(id="t1"), "role", _worker("host_a"), restarted=True
    )
    assert moved is not None and moved[2] == "host_b"
    assert started == ["host_b"]


@pytest.mark.asyncio
async def test_no_other_host_keeps_the_worker_where_it_is(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    registry = _registry_with(("host_a", HostLoad(load1=0.0, cpu_count=4)))
    workers, archived, started = _watcher(registry, {"host_a": "offline"}, monkeypatch)
    moved = await workers.replace_worker(
        _project(), SimpleNamespace(id="t1"), "role", _worker("host_a"), restarted=True
    )
    assert moved is None
    assert archived == [] and started == []


@pytest.mark.asyncio
async def test_a_worker_with_no_recorded_host_is_not_moved(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    registry = _registry_with(("host_b", None))
    workers, archived, started = _watcher(registry, {"host_b": "online"}, monkeypatch)
    moved = await workers.replace_worker(
        _project(), SimpleNamespace(id="t1"), "role", _worker(None), restarted=True
    )
    assert moved is None and archived == [] and started == []
