"""A scheduled run whose host drops during its workspace check waits for the host.

Hosts and the app restart for updates and are back within seconds. The check's stat
used to wait out its whole timeout for a reply the dropped tunnel couldn't bring, and
the run then failed with ``default_workspace_unresolved``.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

import pytest

import omnigent.server.scheduled.fire as fire_mod
from omnigent.server.host_registry import HostRegistry
from omnigent.server.routes._workspace_validation import WorkspaceValidationError, _ask_host_stat
from tests.server.scheduled.test_fire import FakeScheduledTaskStore, _deps
from tests.server.test_host_registry import FakeWebSocket, _make_hello

pytestmark = pytest.mark.asyncio

HOST = "host_drop"


def _register(registry: HostRegistry) -> Any:
    return registry.register(HOST, FakeWebSocket(), _make_hello(), owner="alice")


async def _answer_stat(conn: Any, canonical: str) -> None:
    while not conn.pending_stats:
        await asyncio.sleep(0.01)
    for future in list(conn.pending_stats.values()):
        future.set_result(
            {"status": "ok", "exists": True, "type": "directory", "canonical_path": canonical}
        )


async def test_a_stat_in_flight_fails_as_soon_as_its_host_drops() -> None:
    registry = HostRegistry()
    conn = _register(registry)
    stat = asyncio.create_task(_ask_host_stat(host_registry=registry, host_conn=conn, path="~"))
    while not conn.pending_stats:
        await asyncio.sleep(0.01)
    started = time.monotonic()
    registry.deregister(HOST)

    with pytest.raises(WorkspaceValidationError, match="connection lost"):
        await stat
    assert time.monotonic() - started < 1.0


async def test_a_runs_home_lookup_is_asked_again_once_its_dropped_host_is_back() -> None:
    registry = HostRegistry()
    conn = _register(registry)
    deps = _deps(FakeScheduledTaskStore(), host_registry=registry)
    lookup = asyncio.create_task(fire_mod._resolve_default_workspace(deps, HOST))
    while not conn.pending_stats:
        await asyncio.sleep(0.01)
    # The host restarts under the stat, and comes back.
    registry.deregister(HOST)
    await asyncio.sleep(0.2)  # custom-lint: disable=sleep-then-assert -- an outage window
    back = _register(registry)
    await asyncio.wait_for(_answer_stat(back, "/home/alice"), 8.0)

    assert await asyncio.wait_for(lookup, 5.0) == "/home/alice"


async def test_a_host_that_answers_the_stat_with_a_failure_is_not_asked_again() -> None:
    registry = HostRegistry()
    conn = _register(registry)
    deps = _deps(FakeScheduledTaskStore(), host_registry=registry)
    lookup = asyncio.create_task(fire_mod._resolve_default_workspace(deps, HOST))
    while not conn.pending_stats:
        await asyncio.sleep(0.01)
    for future in list(conn.pending_stats.values()):
        future.set_result({"status": "failed", "error": "permission denied"})

    with pytest.raises(fire_mod._CannotLaunchScheduledFire) as raised:
        await asyncio.wait_for(lookup, 5.0)
    assert raised.value.error_code == "default_workspace_unresolved"
