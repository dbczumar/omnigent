"""Tests for choosing the least-busy host for a session nothing pins to a host."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

import pytest

from omnigent.host.frames import HostHelloFrame, decode_host_frame, encode_host_frame
from omnigent.host.host_load import HostLoad, host_load_to_wire, parse_host_load
from omnigent.runner.transports.ws_tunnel.frames import PongFrame, decode_frame, encode_frame
from omnigent.server.host_placement import (
    HOST_LOAD_STALE_S,
    PlacementCandidate,
    candidate_for_connection,
    candidate_for_stored_host,
    pick_placement_host,
    rank_owned_hosts,
    rank_placement_hosts,
)
from omnigent.server.host_registry import HostRegistry
from omnigent.server.scheduled import fire


@dataclass
class _Socket:
    sent: list[str] = field(default_factory=list)

    async def send_text(self, data: str) -> None:
        self.sent.append(data)

    async def receive_text(self) -> str:
        await asyncio.sleep(3600)
        return ""


class _Counts:
    """A conversation store that reports running or waiting sessions per host."""

    def __init__(self, counts: dict[str, int] | None = None, *, fail: bool = False) -> None:
        self.counts = counts or {}
        self.fail = fail

    def count_active_sessions_by_host(self, host_ids: Any) -> dict[str, int]:
        if self.fail:
            raise RuntimeError("database is down")
        return {host_id: self.counts.get(host_id, 0) for host_id in host_ids}


def _candidate(
    host_id: str,
    *,
    sessions: int = 0,
    load1: float | None = 0.0,
    cpus: int | None = 4,
    mem_total: int | None = None,
    mem_available: int | None = None,
    last_frame_at: float = 100.0,
) -> PlacementCandidate:
    load = None
    if load1 is not None or mem_total is not None:
        load = HostLoad(
            load1=load1,
            cpu_count=cpus,
            mem_total_bytes=mem_total,
            mem_available_bytes=mem_available,
        )
    return PlacementCandidate(
        host_id=host_id, active_sessions=sessions, load=load, last_frame_at=last_frame_at
    )


def _hello(configured: dict[str, object] | None = None) -> HostHelloFrame:
    return HostHelloFrame(
        version="0.1.0",
        frame_protocol_version=1,
        name="test-host",
        configured_harnesses=configured,
    )


def _register(
    registry: HostRegistry,
    host_id: str,
    *,
    owner: str | None = "alice",
    load: HostLoad | None = None,
    load_at: float | None = None,
    configured: dict[str, object] | None = None,
    managed: bool = False,
) -> None:
    conn = registry.register(
        host_id,
        _Socket(),
        _hello(configured),
        owner=owner,
        registered_with_managed_token=managed,
    )
    conn.host_load = load
    conn.host_load_at = load_at


def test_sessions_outrank_load() -> None:
    # A host already running work yields to an idle one, even a much busier idle one.
    ranked = rank_placement_hosts(
        [
            _candidate("busy_light", sessions=1, load1=0.0),
            _candidate("idle_heavy", sessions=0, load1=3.5),
        ]
    )
    assert ranked == ["idle_heavy", "busy_light"]


def test_an_overloaded_host_ranks_behind_a_busier_one_that_is_not() -> None:
    # A host swamped by long-running work doesn't win just by having fewer sessions.
    ranked = rank_placement_hosts(
        [
            _candidate("swamped", sessions=3, load1=68.9, cpus=8),
            _candidate("busy_ok", sessions=9, load1=11.8, cpus=8),
        ]
    )
    assert ranked == ["busy_ok", "swamped"]


def test_overloaded_hosts_still_rank_among_themselves_and_stay_eligible() -> None:
    # With every host overloaded, the usual order applies, so work still lands somewhere.
    ranked = rank_placement_hosts(
        [
            _candidate("worse", sessions=2, load1=40.0, cpus=8),
            _candidate("bad", sessions=1, load1=50.0, cpus=8),
        ]
    )
    assert ranked == ["bad", "worse"]


def test_short_memory_pushes_a_busy_host_over_the_overload_line() -> None:
    # Load 1.2 per CPU plus the memory penalty crosses the overload line.
    ranked = rank_placement_hosts(
        [
            _candidate("short", sessions=0, load1=4.8, cpus=4, mem_total=100, mem_available=5),
            _candidate("roomy", sessions=4, load1=4.8, cpus=4, mem_total=100, mem_available=50),
        ]
    )
    assert ranked == ["roomy", "short"]


def test_an_unmeasured_host_beats_an_overloaded_one() -> None:
    ranked = rank_placement_hosts(
        [
            _candidate("swamped", sessions=0, load1=30.0, cpus=8),
            _candidate("unknown", sessions=2, load1=None),
        ]
    )
    assert ranked == ["unknown", "swamped"]


def test_lower_load_per_cpu_wins_at_equal_sessions() -> None:
    ranked = rank_placement_hosts(
        [
            _candidate("hot", load1=3.0, cpus=4),
            _candidate("cool", load1=0.4, cpus=4),
            # Same raw load on twice the cores is the lighter host.
            _candidate("big", load1=1.0, cpus=16),
        ]
    )
    assert ranked == ["big", "cool", "hot"]


def test_memory_pressure_adds_a_penalty() -> None:
    # Low available memory outweighs a slightly lower CPU load.
    ranked = rank_placement_hosts(
        [
            _candidate("swapping", load1=0.2, cpus=4, mem_total=100, mem_available=5),
            _candidate("roomy", load1=0.8, cpus=4, mem_total=100, mem_available=50),
        ]
    )
    assert ranked == ["roomy", "swapping"]


def test_unknown_load_ranks_after_a_measured_host() -> None:
    ranked = rank_placement_hosts(
        [
            _candidate("unmeasured", load1=None, cpus=None),
            _candidate("measured_busy", load1=3.9, cpus=4),
        ]
    )
    assert ranked == ["measured_busy", "unmeasured"]


def test_recency_then_id_break_ties() -> None:
    ranked = rank_placement_hosts(
        [
            _candidate("old", last_frame_at=10.0),
            _candidate("fresh", last_frame_at=20.0),
            _candidate("also_fresh", last_frame_at=20.0),
        ]
    )
    assert ranked == ["also_fresh", "fresh", "old"]


def test_a_stale_load_sample_counts_as_unknown() -> None:
    conn = HostRegistry().register("host_stale", _Socket(), _hello(), owner="alice")
    conn.host_load = HostLoad(load1=0.1, cpu_count=4)
    conn.host_load_at = 1000.0
    fresh = candidate_for_connection("host_stale", conn, 0, now=1000.0 + 1)
    stale = candidate_for_connection("host_stale", conn, 0, now=1000.0 + HOST_LOAD_STALE_S + 1)
    assert fresh.load is not None
    assert stale.load is None


def test_pick_prefers_the_host_with_fewer_sessions_then_lighter_load() -> None:
    registry = HostRegistry()
    _register(registry, "host_a", load=HostLoad(load1=0.1, cpu_count=4), load_at=_now())
    _register(registry, "host_b", load=HostLoad(load1=2.0, cpu_count=4), load_at=_now())
    assert pick_placement_host(registry=registry, conversations=_Counts(), owner="alice") == (
        "host_a"
    )
    busy_a = _Counts({"host_a": 2})
    assert pick_placement_host(registry=registry, conversations=busy_a, owner="alice") == "host_b"


def test_harness_filter_skips_hosts_that_cannot_run_it() -> None:
    registry = HostRegistry()
    _register(registry, "host_missing", configured={"claude-native": "binary-missing"})
    _register(registry, "host_ready", configured={"claude-native": True})
    _register(registry, "host_unreported", configured=None)
    picked = pick_placement_host(
        registry=registry, conversations=_Counts(), owner="alice", harness="claude-native"
    )
    assert picked in {"host_ready", "host_unreported"}
    only_missing = pick_placement_host(
        registry=registry,
        conversations=_Counts(),
        owner="alice",
        harness="claude-native",
        exclude={"host_ready", "host_unreported"},
    )
    assert only_missing is None


def test_exclusion_never_picks_the_excluded_host() -> None:
    registry = HostRegistry()
    _register(registry, "host_light", load=HostLoad(load1=0.0, cpu_count=4), load_at=_now())
    _register(registry, "host_heavy", load=HostLoad(load1=3.0, cpu_count=4), load_at=_now())
    assert (
        pick_placement_host(
            registry=registry,
            conversations=_Counts(),
            owner="alice",
            exclude={"host_light"},
        )
        == "host_heavy"
    )


def test_none_when_no_host_fits() -> None:
    registry = HostRegistry()
    assert pick_placement_host(registry=registry, conversations=_Counts(), owner="alice") is None
    _register(registry, "host_other_owner", owner="bob")
    _register(registry, "host_sandbox", managed=True)
    assert pick_placement_host(registry=registry, conversations=_Counts(), owner="alice") is None
    _register(registry, "host_only", owner="alice")
    assert (
        pick_placement_host(
            registry=registry, conversations=_Counts(), owner="alice", exclude={"host_only"}
        )
        is None
    )


def test_an_unreadable_session_count_reads_as_zero() -> None:
    registry = HostRegistry()
    _register(registry, "host_a", load=HostLoad(load1=0.1, cpu_count=4), load_at=_now())
    picked = pick_placement_host(
        registry=registry, conversations=_Counts(fail=True), owner="alice"
    )
    assert picked == "host_a"


def test_fire_owner_hosts_use_the_same_ranking() -> None:
    # Both hosts read the same registry, so an unpinned fire takes the lighter one.
    registry = HostRegistry()
    _register(registry, "host_hot", load=HostLoad(load1=3.8, cpu_count=4), load_at=_now())
    _register(registry, "host_cool", load=HostLoad(load1=0.2, cpu_count=4), load_at=_now())
    deps = SimpleNamespace(host_registry=registry, conversation_store=_Counts({"host_hot": 1}))
    task = SimpleNamespace(user_id="alice", account_generation=None)
    assert fire._online_owner_hosts(deps, task) == ["host_cool", "host_hot"]


def test_host_load_round_trips_through_the_hello_frame() -> None:
    hello = _hello()
    hello.host_load = HostLoad(
        load1=0.5, cpu_count=8, mem_total_bytes=1024, mem_available_bytes=512
    )
    decoded = decode_host_frame(encode_host_frame(hello))
    assert isinstance(decoded, HostHelloFrame)
    assert decoded.host_load == hello.host_load


def test_keepalive_pong_carries_the_load_sample() -> None:
    sample = HostLoad(load1=1.5, cpu_count=2, runner_count=1)
    pong = decode_frame(encode_frame(PongFrame(ts=7, host_load=host_load_to_wire(sample))))
    assert isinstance(pong, PongFrame)
    assert pong.ts == 7
    assert parse_host_load(pong.host_load) == sample


def test_a_hello_without_load_still_decodes() -> None:
    # An older host sends no load; the server must keep it registered as unmeasured.
    decoded = decode_host_frame(encode_host_frame(_hello()))
    assert isinstance(decoded, HostHelloFrame)
    assert decoded.host_load is None


@pytest.mark.parametrize(
    ("raw", "load1", "cpu_count", "mem_available"),
    [
        ({"load1": True, "cpu_count": 4}, None, 4, None),
        ({"load1": -1.0, "cpu_count": 4}, None, 4, None),
        ({"load1": float("nan"), "cpu_count": 4}, None, 4, None),
        ({"load1": 1.0, "cpu_count": 0}, 1.0, None, None),
        ({"load1": 1.0, "mem_total_bytes": 100, "mem_available_bytes": 200}, 1.0, None, None),
    ],
)
def test_bad_load_fields_are_dropped_and_good_ones_kept(
    raw: dict[str, object], load1: float | None, cpu_count: int | None, mem_available: int | None
) -> None:
    parsed = parse_host_load(raw)
    assert parsed is not None
    assert (parsed.load1, parsed.cpu_count, parsed.mem_available_bytes) == (
        load1,
        cpu_count,
        mem_available,
    )


def test_a_non_object_load_report_is_unknown() -> None:
    assert parse_host_load(None) is None
    assert parse_host_load("load") is None


def _now() -> float:
    import time

    return time.time()


def test_an_unattended_session_skips_a_host_that_needs_sign_in() -> None:
    registry = HostRegistry()
    _register(registry, "host_auth", configured={"claude-native": "needs-auth"})
    _register(registry, "host_ready", configured={"claude-native": True})
    attended = pick_placement_host(
        registry=registry,
        conversations=_Counts({"host_ready": 3}),
        owner="alice",
        harness="claude-native",
    )
    unattended = pick_placement_host(
        registry=registry,
        conversations=_Counts({"host_ready": 3}),
        owner="alice",
        harness="claude-native",
        unattended=True,
    )
    # A signed-out Claude CLI fails every turn, so even an attended session skips it.
    assert attended == "host_ready"
    assert unattended == "host_ready"


def test_an_attended_session_still_takes_a_host_that_needs_sign_in_for_other_harnesses() -> None:
    registry = HostRegistry()
    _register(registry, "host_auth", configured={"codex-native": "needs-auth"})
    _register(registry, "host_ready", configured={"codex-native": True})
    # Other harnesses' sign-in state is only advisory: the person can sign in on that host.
    attended = pick_placement_host(
        registry=registry,
        conversations=_Counts({"host_ready": 3}),
        owner="alice",
        harness="codex-native",
    )
    assert attended == "host_auth"


def _stored(host_id: str, *, load1: float | None, updated_at: float, load_at: float | None) -> Any:
    """A host record as the store returns it, carrying the sample from its last heartbeat."""
    load = None if load1 is None else HostLoad(load1=load1, cpu_count=8)
    return SimpleNamespace(
        host_id=host_id,
        updated_at=int(updated_at),
        configured_harnesses=None,
        load_sample=load,
        load_sample_at=None if load_at is None else int(load_at),
    )


def test_a_stored_sample_older_than_the_staleness_window_is_unknown() -> None:
    now = 10_000.0
    fresh = candidate_for_stored_host(
        _stored("fresh", load1=2.0, updated_at=now, load_at=now - HOST_LOAD_STALE_S + 5),
        0,
        now=now,
    )
    stale = candidate_for_stored_host(
        _stored("stale", load1=2.0, updated_at=now, load_at=now - HOST_LOAD_STALE_S - 5),
        0,
        now=now,
    )
    untimed = candidate_for_stored_host(
        _stored("untimed", load1=2.0, updated_at=now, load_at=None), 0, now=now
    )
    assert fresh.load is not None and fresh.load.load1 == 2.0
    assert stale.load is None
    assert untimed.load is None


def test_owned_hosts_rank_by_stored_sample_when_no_replica_holds_them() -> None:
    now = 10_000.0
    owned = [
        _stored("hot", load1=60.0, updated_at=now, load_at=now),
        _stored("cool", load1=0.5, updated_at=now - 10, load_at=now),
    ]
    ranked = rank_owned_hosts(owned, registry=HostRegistry(), conversations=_Counts(), now=now)
    assert ranked == ["cool", "hot"]


def test_owned_hosts_rank_a_live_connection_here_by_its_own_sample() -> None:
    registry = HostRegistry()
    _register(registry, "held", load=HostLoad(load1=60.0, cpu_count=8), load_at=_now())
    owned = [_stored("held", load1=0.1, updated_at=_now(), load_at=_now())]
    # The live sample wins over what the store last saw.
    other = _stored("other", load1=3.0, updated_at=_now() - 5, load_at=_now())
    ranked = rank_owned_hosts([*owned, other], registry=registry, conversations=_Counts())
    assert ranked == ["other", "held"]


def test_a_quiet_live_connection_falls_back_to_the_fresher_stored_sample() -> None:
    registry = HostRegistry()
    stale_at = _now() - HOST_LOAD_STALE_S - 30
    _register(registry, "moved", load=HostLoad(load1=0.1, cpu_count=8), load_at=stale_at)
    owned = [
        _stored("moved", load1=60.0, updated_at=_now(), load_at=_now()),
        _stored("other", load1=3.0, updated_at=_now() - 5, load_at=_now()),
    ]
    ranked = rank_owned_hosts(owned, registry=registry, conversations=_Counts())
    assert ranked == ["other", "moved"]


def test_owned_hosts_skip_a_live_connection_that_cannot_run_the_harness() -> None:
    registry = HostRegistry()
    _register(registry, "auth", configured={"claude-native": "needs-auth"})
    owned = [_stored("auth", load1=None, updated_at=_now(), load_at=None)]
    ranked = rank_owned_hosts(
        owned,
        registry=registry,
        conversations=_Counts(),
        harness="claude-native",
        unattended=True,
    )
    assert ranked == []


def test_owned_hosts_without_a_registry_still_rank_from_the_store() -> None:
    now = _now()
    owned = [
        _stored("warm", load1=4.0, updated_at=now, load_at=now),
        _stored("idle", load1=0.2, updated_at=now - 10, load_at=now),
    ]
    assert rank_owned_hosts(owned, registry=None, conversations=_Counts()) == ["idle", "warm"]
