"""The native send queue keeps a session's deliveries in send order."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

from omnigent.server.routes._sessions.orchestration import NativeSendQueue
from tests.budgets import budget


def _delivery(
    order: list[str], name: str, gate: asyncio.Event | None = None
) -> Callable[[Callable[[], Awaitable[None]]], Awaitable[None]]:
    async def run(wait_turn: Callable[[], Awaitable[None]]) -> None:
        try:
            await wait_turn()
            if gate is not None:
                await gate.wait()
            order.append(name)
        except asyncio.CancelledError:
            order.append(f"{name} failed")
            raise

    return run


async def test_a_cancelled_waiter_keeps_later_deliveries_behind_the_running_one() -> None:
    queue = NativeSendQueue()
    order: list[str] = []
    gate = asyncio.Event()
    first = queue.enqueue("s", _delivery(order, "first", gate))
    waiting = queue.enqueue("s", _delivery(order, "waiting"))
    await asyncio.sleep(0)
    waiting.cancel()
    await asyncio.gather(waiting, return_exceptions=True)

    assert queue.busy("s")
    later = queue.enqueue("s", _delivery(order, "later"))
    await asyncio.sleep(0.05)  # custom-lint: disable=sleep-then-assert -- held while busy
    assert order == ["waiting failed"]

    gate.set()
    await asyncio.wait_for(asyncio.gather(first, later), budget(5.0))
    assert order == ["waiting failed", "first", "later"]
    assert not queue.busy("s")


async def test_shutdown_records_queued_deliveries_in_send_order() -> None:
    queue = NativeSendQueue()
    order: list[str] = []
    gate = asyncio.Event()
    for name in ("one", "two", "three"):
        queue.enqueue("s", _delivery(order, name, gate))
    await asyncio.sleep(0)

    await asyncio.wait_for(queue.shutdown(), budget(5.0))
    assert order == ["one failed", "two failed", "three failed"]
    assert not queue.busy("s")
