"""Give up on a launched runner that never connects.

A host that accepted a launch should have the runner's tunnel up within seconds. When it
doesn't, the session shows "Connecting" with nothing to act on, so the launch is armed here
and the session is failed with a plain reason once the bound passes. A runner that connects
first disarms it.
"""

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable

_logger = logging.getLogger(__name__)

#: How long a launched runner may take to connect before its session is failed.
RUNNER_CONNECT_BOUND_S = 120.0

#: Session label holding the runner id of the one automatic relaunch after a runner never
#: connected. The label lives on the session row, so a restart or another replica reads the
#: same guard: a runner whose id it names is the relaunch itself, and failing it is final.
RUNNER_AUTO_RELAUNCH_LABEL_KEY = "omnigent.runner_connect_relaunch"


class RunnerConnectWatchdog:
    """Per-runner deadlines for connects, expired by a task each.

    :param bound_s: Seconds a runner has to connect after it was armed.
    :param clock: Monotonic seconds; injected so tests can drive time.
    :param sleep: Suspends for a duration; injected so tests need not wait.
    """

    def __init__(
        self,
        *,
        bound_s: float = RUNNER_CONNECT_BOUND_S,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._bound_s = bound_s
        self._clock = clock
        self._sleep = sleep
        self._on_expired: Callable[[str], Awaitable[None]] | None = None
        self._armed: dict[str, tuple[object, asyncio.Task[None]]] = {}

    def configure(self, on_expired: Callable[[str], Awaitable[None]] | None) -> None:
        """Set what an expired runner does; ``None`` makes :meth:`arm` a no-op.

        :param on_expired: Called once with the runner id, e.g. ``"runner_token_abc"``.
        """
        self._on_expired = on_expired

    def arm(self, runner_id: str) -> asyncio.Task[None] | None:
        """Start the deadline for *runner_id*, unless one is already running.

        :param runner_id: The launched runner's id.
        :returns: The expiry task, or ``None`` when nothing was armed.
        """
        if self._on_expired is None or runner_id in self._armed:
            return None
        token = object()
        task = asyncio.ensure_future(self._expire(runner_id, token, self._clock() + self._bound_s))
        self._armed[runner_id] = (token, task)
        return task

    def disarm(self, runner_id: str) -> None:
        """Cancel the deadline for *runner_id* because its runner connected."""
        armed = self._armed.pop(runner_id, None)
        if armed is not None:
            armed[1].cancel()

    async def _expire(self, runner_id: str, token: object, deadline: float) -> None:
        try:
            # Re-check the deadline after each sleep: a sleep can end early or late.
            while self._armed.get(runner_id, (None,))[0] is token:
                remaining = deadline - self._clock()
                if remaining <= 0:
                    break
                await self._sleep(remaining)
            if self._armed.get(runner_id, (None,))[0] is not token:
                return
            del self._armed[runner_id]
            if self._on_expired is None:
                return
            await self._on_expired(runner_id)
        except asyncio.CancelledError:
            return
        except Exception:
            _logger.exception("Runner connect watchdog failed for %s", runner_id)


#: The server's watchdog. Armed by host launches and disarmed on runner connect.
runner_connect_watchdog = RunnerConnectWatchdog()
