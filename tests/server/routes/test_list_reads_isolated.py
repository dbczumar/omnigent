"""The high-frequency list reads stay off the shared executor and share one read per caller.

Each working poll and Tasks list makes many database round trips. Run on the shared default
executor, a burst of them holds every worker, so an unrelated route waits behind them. And a
caller's windows poll the same answer at once, so they should cost one read, not one each.
"""

from __future__ import annotations

import asyncio
import os
import time
from typing import Any

import pytest
import sqlalchemy as sa

from omnigent.db.utils import get_or_create_engine
from tests.server.routes.test_factory_identity_sessions import (  # noqa: F401 -- shared fixture
    HEADERS,
    client_for,
)
from tests.server.routes.test_slow_task_list_routes import _agent_board, _file

#: Simulated database latency per statement, slept on the worker that runs it.
STATEMENT_LATENCY_S = float(os.environ.get("LIST_ISOLATION_LATENCY_S", "0.05"))
#: The polls and lists running while the unrelated route is timed.
CONCURRENT_POLLS = 12
CONCURRENT_LISTS = 6
#: The unrelated route stays this fast while the burst runs; unloaded it takes milliseconds.
UNRELATED_MAX_S = 1.0


@pytest.mark.asyncio
async def test_unrelated_route_stays_fast_while_list_polls_run(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """A burst of working polls and Tasks lists does not hold up an unrelated route."""
    client = client_for("factory")
    boards = [_agent_board(db_uri, f"Agent {i}") for i in range(10)]
    for board in boards:
        await _file(client, board, "Open work on this agent's board")

    async def unrelated() -> float:
        started = time.perf_counter()
        response = await client.get("/v1/hosts", headers=HEADERS)
        assert response.status_code == 200, response.text
        return time.perf_counter() - started

    async def poll() -> None:
        response = await client.get("/v1/omni-agents/working", headers=HEADERS)
        assert response.status_code == 200, response.text

    async def listed() -> None:
        response = await client.get(
            "/v1/factory/tasks", params={"show": "all", "done_days": "7"}, headers=HEADERS
        )
        assert response.status_code == 200, response.text

    engine = get_or_create_engine(db_uri)

    def slow_statement(*_args: Any, **_kwargs: Any) -> None:
        time.sleep(STATEMENT_LATENCY_S)

    sa.event.listen(engine, "before_cursor_execute", slow_statement)
    try:
        burst = [asyncio.create_task(poll()) for _ in range(CONCURRENT_POLLS)]
        burst += [asyncio.create_task(listed()) for _ in range(CONCURRENT_LISTS)]
        await asyncio.sleep(0.05)
        elapsed = await unrelated()
        await asyncio.gather(*burst)
    finally:
        sa.event.remove(engine, "before_cursor_execute", slow_statement)
    assert elapsed <= UNRELATED_MAX_S, f"unrelated route took {elapsed:.2f}s behind the burst"


@pytest.mark.asyncio
async def test_concurrent_working_polls_from_one_caller_share_one_read(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Windows that poll together cost one working read between them."""
    import omnigent.omni_agents.working as working_module

    client = client_for("factory")
    boards = [_agent_board(db_uri, f"Agent {i}") for i in range(10)]
    for board in boards:
        await _file(client, board, "Open work on this agent's board")

    reads: list[int] = []
    real_working = working_module.working

    def counted(*args: Any, **kwargs: Any) -> Any:
        reads.append(1)
        time.sleep(STATEMENT_LATENCY_S)  # Keep the read in flight while the other polls arrive.
        return real_working(*args, **kwargs)

    monkeypatch.setattr(working_module, "working", counted)
    responses = await asyncio.gather(
        *(client.get("/v1/omni-agents/working", headers=HEADERS) for _ in range(8))
    )
    assert all(r.status_code == 200 for r in responses)
    assert len(reads) <= 2, f"{len(reads)} reads for 8 concurrent polls"
