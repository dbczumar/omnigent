"""Load a host reports so the server can place new sessions on the least-busy host."""

from __future__ import annotations

import logging
import math
import os
from dataclasses import dataclass
from typing import Any

_logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class HostLoad:
    """A host's load at one sample. Every field is optional: ``None`` means unknown.

    :param load1: One-minute load average, e.g. ``0.42``.
    :param cpu_count: Logical CPUs, e.g. ``8``.
    :param mem_total_bytes: Physical memory, e.g. ``17179869184``.
    :param mem_available_bytes: Memory available without swapping, e.g. ``8589934592``.
    :param runner_count: Live runners the host is running, e.g. ``3``.
    """

    load1: float | None = None
    cpu_count: int | None = None
    mem_total_bytes: int | None = None
    mem_available_bytes: int | None = None
    runner_count: int | None = None


def sample_host_load(runner_count: int) -> HostLoad:
    """Read this host's load now. Never raises: a failed read leaves that field unknown.

    :param runner_count: Live runners on this host, counted by the caller.
    :returns: The sample.
    """
    load1: float | None = None
    try:
        load1 = float(os.getloadavg()[0])
    except (OSError, AttributeError):
        # Not available on every platform (no getloadavg on Windows).
        load1 = None
    mem_total: int | None = None
    mem_available: int | None = None
    try:
        import psutil

        memory = psutil.virtual_memory()
        mem_total = int(memory.total)
        mem_available = int(memory.available)
    except Exception:
        _logger.debug("host load: memory sample unavailable", exc_info=True)
    return HostLoad(
        load1=load1,
        cpu_count=os.cpu_count(),
        mem_total_bytes=mem_total,
        mem_available_bytes=mem_available,
        runner_count=runner_count,
    )


def host_load_to_wire(load: HostLoad) -> dict[str, Any]:
    """Encode a sample for the wire, leaving out fields that are unknown.

    :param load: The sample to encode.
    :returns: A JSON object, e.g. ``{"load1": 0.42, "cpu_count": 8}``.
    """
    return {
        key: value
        for key, value in (
            ("load1", load.load1),
            ("cpu_count", load.cpu_count),
            ("mem_total_bytes", load.mem_total_bytes),
            ("mem_available_bytes", load.mem_available_bytes),
            ("runner_count", load.runner_count),
        )
        if value is not None
    }


def parse_host_load(raw: object) -> HostLoad | None:
    """Decode a host's load from the wire, dropping any field that isn't a sane value.

    Older hosts send nothing, so a missing or non-object value is ``None`` (unknown)
    rather than an error: a host's load must never refuse its connection.

    :param raw: The ``host_load`` object from a hello or pong, or anything else.
    :returns: The decoded sample, or ``None`` when the host reported no load.
    """
    if not isinstance(raw, dict):
        return None
    load1 = _non_negative_number(raw.get("load1"))
    # A host reports at least one CPU; zero would make load per CPU meaningless.
    cpu_count = _non_negative_int(raw.get("cpu_count")) or None
    mem_total = _non_negative_int(raw.get("mem_total_bytes"))
    mem_available = _non_negative_int(raw.get("mem_available_bytes"))
    if mem_total is not None and mem_available is not None and mem_available > mem_total:
        mem_available = None
    return HostLoad(
        load1=load1,
        cpu_count=cpu_count,
        mem_total_bytes=mem_total,
        mem_available_bytes=mem_available,
        runner_count=_non_negative_int(raw.get("runner_count")),
    )


def _non_negative_number(value: object) -> float | None:
    # bool is an int subclass; a JSON true is not a load.
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    number = float(value)
    return number if math.isfinite(number) and number >= 0 else None


def _non_negative_int(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value
