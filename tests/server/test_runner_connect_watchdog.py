"""The runner connect watchdog fails a launch whose runner never connects, on a fake clock."""

import asyncio
from contextlib import suppress

from omnigent.server.runner_connect_watchdog import RunnerConnectWatchdog


class FakeClock:
    """Monotonic time that moves only when the fake sleep advances it."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


async def test_a_runner_that_never_connects_expires_at_the_bound() -> None:
    clock = FakeClock()
    expired: list[str] = []

    async def on_expired(runner_id: str) -> None:
        expired.append(runner_id)

    async def sleep(seconds: float) -> None:
        clock.now += seconds

    watchdog = RunnerConnectWatchdog(bound_s=120, clock=clock, sleep=sleep)
    watchdog.configure(on_expired)
    task = watchdog.arm("runner_token_a")
    assert task is not None
    await task

    assert expired == ["runner_token_a"]
    assert clock.now == 120


async def test_a_runner_that_connects_in_time_is_not_failed() -> None:
    clock = FakeClock()
    expired: list[str] = []

    async def on_expired(runner_id: str) -> None:
        expired.append(runner_id)

    async def sleep_until_it_connects(seconds: float) -> None:
        # The runner's tunnel registers at 60s, before the 120s bound.
        clock.now = 60.0
        watchdog.disarm("runner_token_b")

    watchdog = RunnerConnectWatchdog(bound_s=120, clock=clock, sleep=sleep_until_it_connects)
    watchdog.configure(on_expired)
    task = watchdog.arm("runner_token_b")
    assert task is not None
    with suppress(asyncio.CancelledError):
        await task

    assert expired == []


async def test_arming_does_nothing_without_a_handler_or_twice() -> None:
    clock = FakeClock()
    watchdog = RunnerConnectWatchdog(bound_s=120, clock=clock)
    assert watchdog.arm("runner_token_c") is None

    async def on_expired(runner_id: str) -> None:
        return None

    watchdog.configure(on_expired)
    first = watchdog.arm("runner_token_c")
    assert first is not None
    assert watchdog.arm("runner_token_c") is None
    watchdog.disarm("runner_token_c")
    with suppress(asyncio.CancelledError):
        await first


async def test_a_relaunch_armed_from_the_expiry_gets_its_own_full_bound() -> None:
    clock = FakeClock()
    expired: list[tuple[str, float]] = []
    rearmed: list[asyncio.Task[None] | None] = []

    async def sleep(seconds: float) -> None:
        clock.now += seconds

    watchdog = RunnerConnectWatchdog(bound_s=120, clock=clock, sleep=sleep)

    async def on_expired(runner_id: str) -> None:
        expired.append((runner_id, clock.now))
        # The first expiry relaunches the runner, which arms its bound again under the same id.
        if len(expired) == 1:
            rearmed.append(watchdog.arm(runner_id))

    watchdog.configure(on_expired)
    first = watchdog.arm("runner_token_d")
    assert first is not None
    await first

    assert rearmed[0] is not None
    await rearmed[0]
    assert expired == [("runner_token_d", 120.0), ("runner_token_d", 240.0)]
