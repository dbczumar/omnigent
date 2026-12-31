"""The executor the Tasks list and the working poll read on, and the single-flight that lets
concurrent polls from one caller share one read.

Both routes run many database round trips per call, and the working poll repeats every few
seconds per open window. On the default executor they hold worker threads for the whole
read, so unrelated routes wait for a thread behind them. Their own pool keeps that wait off
the rest of the server.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Hashable
from typing import Any, ParamSpec, TypeVar

from omnigent.util.dedicated_executor import DedicatedExecutor

_P = ParamSpec("_P")
_T = TypeVar("_T")

LIST_READS = DedicatedExecutor(max_workers=8, thread_name_prefix="factory-list-reads")
#: The working polls of every caller, kept apart from the Tasks list so a burst of polls
#: from many callers cannot queue a Tasks list behind it.
WORKING_POLLS = DedicatedExecutor(max_workers=8, thread_name_prefix="factory-working-polls")

_in_flight: dict[tuple[asyncio.AbstractEventLoop, Hashable], asyncio.Future[Any]] = {}


async def single_flight(
    key: Hashable,
    executor: DedicatedExecutor,
    func: Callable[_P, _T],
    /,
    *args: _P.args,
    **kwargs: _P.kwargs,
) -> _T:
    """Run *func* on *executor*, or join the run already in flight for *key*.

    A caller that joins gets the result of a read that started before it arrived, so the
    answer can be as old as one read. That is what a poll that repeats every few seconds
    needs. A caller that is cancelled leaves the shared run going for the others.

    :param key: Identifies callers that may share one read, e.g. ``("working", user_id)``.
    :param func: Blocking callable, e.g. the working poll's read.
    """
    loop = asyncio.get_running_loop()
    flight_key = (loop, key)
    pending = _in_flight.get(flight_key)
    if pending is None:
        pending = asyncio.ensure_future(executor.run(func, *args, **kwargs))
        _in_flight[flight_key] = pending

        def finished(done: asyncio.Future[Any]) -> None:
            if _in_flight.get(flight_key) is done:
                del _in_flight[flight_key]

        pending.add_done_callback(finished)
    return await asyncio.shield(pending)
