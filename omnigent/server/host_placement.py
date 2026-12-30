"""Choose the least-busy connected host for a session that nothing pins to a host.

An overloaded host ranks behind every host that isn't, so a host swamped by long-running
work doesn't win just by having fewer sessions. Within each group, ranking is by active
sessions first, so a host already running work yields to an idle one, then by load per CPU
and memory pressure, then by the most recent frame. Hosts that
haven't reported load rank behind every host that has, so a measured host is preferred.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from omnigent.harness_availability import (
    harness_launch_availability,
    reported_harness_availability,
)
from omnigent.host.host_load import HostLoad

if TYPE_CHECKING:
    from omnigent.server.host_registry import HostConnection

_logger = logging.getLogger(__name__)

#: A load sample older than this is treated as unknown; a host reports on every keepalive.
HOST_LOAD_STALE_S = 120.0
#: Available memory below this share of the total adds a placement penalty.
MEMORY_PRESSURE_FRACTION = 0.10
#: Added to a host's load per CPU when it is short of memory.
MEMORY_PRESSURE_PENALTY = 1.0
#: A load score at or above this marks a host overloaded: load alone reaches it at twice
#: its CPUs, and short memory adds MEMORY_PRESSURE_PENALTY on top.
OVERLOADED_LOAD_SCORE = 2.0


@dataclass(frozen=True)
class PlacementCandidate:
    """One connected host, as the ranking sees it.

    :param host_id: Host identifier, e.g. ``"host_a1b2c3d4"``.
    :param active_sessions: Sessions bound to the host that are running or waiting.
    :param load: The host's fresh load sample, or ``None`` when unknown or stale.
    :param last_frame_at: Epoch seconds of the host's most recent frame.
    """

    host_id: str
    active_sessions: int
    load: HostLoad | None
    last_frame_at: float


def load_score(load: HostLoad | None) -> float | None:
    """Load per CPU, plus a penalty when memory is short; ``None`` when load is unknown.

    :param load: A host's load sample, or ``None``.
    :returns: A score where lower is less busy, e.g. ``0.5``, or ``None``.
    """
    if load is None or load.load1 is None or not load.cpu_count:
        return None
    score = load.load1 / load.cpu_count
    if (
        load.mem_total_bytes
        and load.mem_available_bytes is not None
        and load.mem_available_bytes < MEMORY_PRESSURE_FRACTION * load.mem_total_bytes
    ):
        score += MEMORY_PRESSURE_PENALTY
    return score


def rank_placement_hosts(candidates: Iterable[PlacementCandidate]) -> list[str]:
    """Order candidates best first. Pure and deterministic.

    :param candidates: The hosts to rank, in any order.
    :returns: Host ids, the least busy first, e.g. ``["host_b", "host_a"]``.
    """

    def key(candidate: PlacementCandidate) -> tuple[Any, ...]:
        score = load_score(candidate.load)
        return (
            score is not None and score >= OVERLOADED_LOAD_SCORE,
            candidate.active_sessions,
            score is None,
            score if score is not None else 0.0,
            -candidate.last_frame_at,
            candidate.host_id,
        )

    return [candidate.host_id for candidate in sorted(candidates, key=key)]


def host_runs_harness(
    configured_harnesses: Mapping[str, object] | None,
    harness: str | None,
    *,
    unattended: bool = False,
) -> bool:
    """Whether a host can take a session on *harness*.

    Mirrors the launch check: a host that reports the harness unavailable is out, while
    an unreported harness, or one that only needs sign-in, stays eligible.

    :param configured_harnesses: The host's readiness map, or ``None`` when unreported.
    :param harness: The harness a session needs, e.g. ``"claude-native"``; ``None`` or
        ``"auto"`` means the start picks one the host can run.
    :param unattended: ``True`` for a session no person watches, e.g. a ticket worker: a
        host whose harness needs sign-in or has an unresponsive CLI is out too, and with no
        harness named, a host that reports none ready.
    :returns: ``True`` when the host can run the harness.
    """
    if not harness or harness == "auto":
        # The start then picks a default agent the host can run. Unattended, that needs at
        # least one harness ready; a host that hasn't reported any stays in.
        if not unattended or not configured_harnesses:
            return True
        return any(value is True for value in configured_harnesses.values())
    # Nobody is there to sign in for an unattended worker, so a host that needs it is out.
    availability = reported_harness_availability if unattended else harness_launch_availability
    available, _ = availability(harness, configured_harnesses)
    return available is not False


def candidate_for_connection(
    host_id: str,
    conn: HostConnection,
    active_sessions: int,
    *,
    now: float | None = None,
) -> PlacementCandidate:
    """Build a candidate from a live connection, treating a stale load sample as unknown.

    :param host_id: The host's id, the registry key for ``conn``.
    :param conn: The host's live connection on this replica.
    :param active_sessions: The host's running or waiting session count.
    :param now: Epoch seconds to age the load sample against; defaults to the clock.
    :returns: The candidate.
    """
    current = time.time() if now is None else now
    load = conn.host_load
    if load is not None and (
        conn.host_load_at is None or current - conn.host_load_at > HOST_LOAD_STALE_S
    ):
        load = None
    return PlacementCandidate(
        host_id=host_id,
        active_sessions=active_sessions,
        load=load,
        last_frame_at=conn.last_frame_at,
    )


def placement_candidates(
    connections: Iterable[tuple[str, HostConnection]],
    *,
    conversations: Any,
    harness: str | None = None,
    exclude: Collection[str] = (),
    pending: Mapping[str, int] | None = None,
    unattended: bool = False,
) -> list[PlacementCandidate]:
    """Filter live connections down to the hosts that can take the session, with counts.

    :param connections: ``(host_id, connection)`` pairs the caller already scoped to the owner.
    :param conversations: The conversation store that counts active sessions per host.
    :param harness: The harness the session needs, or ``None`` for any.
    :param exclude: Host ids that must not be chosen, e.g. the host a worker just died on.
    :param pending: Sessions just placed per host that the count doesn't show yet.
    :param unattended: Whether no person watches the session; see :func:`host_runs_harness`.
    :returns: One candidate per eligible host.
    """
    needs_harness = unattended or (bool(harness) and harness != "auto")
    eligible = [
        (host_id, conn)
        for host_id, conn in connections
        if host_id not in exclude
        and not conn.registered_with_managed_token
        and (
            not needs_harness
            or host_runs_harness(conn.hello.configured_harnesses, harness, unattended=unattended)
        )
    ]
    if not eligible:
        return []
    counts = _active_session_counts(conversations, [host_id for host_id, _ in eligible])
    extra = pending or {}
    return [
        candidate_for_connection(host_id, conn, counts.get(host_id, 0) + extra.get(host_id, 0))
        for host_id, conn in eligible
    ]


def _active_session_counts(conversations: Any, host_ids: list[str]) -> dict[str, int]:
    """Count running or waiting sessions per host; an unreadable count reads as zero.

    A failed count must not stop a session from starting, so placement falls back to load
    and recency, which are still a fair guess.
    """
    counter = getattr(conversations, "count_active_sessions_by_host", None)
    if counter is None:
        return {}
    try:
        return counter(host_ids)
    except Exception:
        _logger.warning("placement: active session count unavailable", exc_info=True)
        return {}


def pick_placement_host(
    *,
    registry: Any,
    conversations: Any,
    owner: str | None,
    account_generation: str | None = None,
    harness: str | None = None,
    exclude: Collection[str] = (),
    pending: Mapping[str, int] | None = None,
    unattended: bool = False,
) -> str | None:
    """The least-busy live host the owner can use for a session, or ``None``.

    :param registry: This replica's host registry.
    :param conversations: The conversation store that counts active sessions per host.
    :param owner: The owner whose hosts are eligible, e.g. ``"user@example.com"``.
    :param account_generation: When given, only hosts of this account generation count.
    :param harness: The harness the session needs, or ``None`` for any.
    :param exclude: Host ids that must not be chosen.
    :param pending: Sessions just placed per host that the count doesn't show yet.
    :param unattended: Whether no person watches the session; see :func:`host_runs_harness`.
    :returns: The chosen host id, or ``None`` when no host fits.
    """
    connections = [
        (host_id, conn)
        for host_id, conn in (
            (host_id, registry.get(host_id)) for host_id in registry.online_host_ids()
        )
        if conn is not None
        and conn.owner == owner
        and (account_generation is None or conn.account_generation == account_generation)
    ]
    ranked = rank_placement_hosts(
        placement_candidates(
            connections,
            conversations=conversations,
            harness=harness,
            exclude=exclude,
            pending=pending,
            unattended=unattended,
        )
    )
    return ranked[0] if ranked else None
