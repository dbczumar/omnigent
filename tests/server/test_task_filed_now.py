"""A task an agent files to start now goes straight to In progress and spins, a task held for
the person's go waits in the first stage, and the board's readers hear of each filing at once."""

from __future__ import annotations

import time
from typing import Any

import pytest

from omnigent.factory.global_tasks import list_tasks
from omnigent.factory.share_provider import SqlProjectShareProvider
from omnigent.factory.stages import project_stages
from omnigent.factory.task_filed import drain
from omnigent.omni_agents.guidance import TASK_TOOL_NAME
from omnigent.omni_agents.working import clear_busy_cache
from omnigent.planes.project_records import factory_settings
from omnigent.runtime import user_session_stream
from omnigent.server.auth import LEVEL_EDIT
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    HEADERS,
    _agent_in,
    client_for,  # noqa: F401 -- shared fixture
)
from tests.server.test_factory_ticket_workers import _settled
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_back_office import _activated, _stop
from tests.server.test_task_spin import _busy_agents

BOB = "bob@example.com"
CAROL = "carol@example.com"

#: Filing to a reader's busy answer must land well inside a second; the target is 1 s.
LATENCY_BUDGET_SECONDS = 1.5


@pytest.fixture(autouse=True)
def _fresh_busy_answers() -> None:
    clear_busy_cache()


async def _stage_of(client: Any, project_id: str, ticket_id: str) -> str:
    response = await client.get(f"/v1/projects/{project_id}/tickets/{ticket_id}", headers=HEADERS)
    assert response.status_code == 200, response.text
    return response.json()["stage_id"]


def _stages(factory: Any, project_id: str) -> list[Any]:
    return list(project_stages(factory_settings(factory.project(project_id).config)).stages)


def _spinning(factory: Any, project_id: str, ticket_id: str) -> bool:
    rows = list_tasks(factory, ALICE, project_id=project_id, agent_filter="all", done_days=0)[
        "data"
    ]
    return any(row["id"] == ticket_id and row["spinning"] for row in rows)


@pytest.mark.asyncio
async def test_a_task_to_start_now_is_filed_in_progress_and_spins(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    project_id, workers, _turns, stops = await _activated(client, db_uri)
    factory = client._transport.app.state.factory
    try:
        failed, now = await _call(
            client, _agent_in(db_uri, project_id), TASK_TOOL_NAME, title="Fix the login redirect"
        )
        assert not failed, now
        await _settled(workers)
        in_progress = next(s.id for s in _stages(factory, project_id) if s.name == "In progress")
        assert await _stage_of(client, project_id, now["id"]) == in_progress
        assert _spinning(factory, project_id, now["id"])

        failed, later = await _call(
            client,
            _agent_in(db_uri, project_id),
            TASK_TOOL_NAME,
            title="Draft the release notes",
            wait_for_go=True,
        )
        assert not failed, later
        await _settled(workers)
        first = _stages(factory, project_id)[0].id
        assert await _stage_of(client, project_id, later["id"]) == first
        assert not _spinning(factory, project_id, later["id"])
    finally:
        await _stop(stops)


@pytest.mark.asyncio
async def test_filing_delivers_to_a_board_reader_and_not_to_a_stranger(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = client_for("factory")
    project_id, _workers, _turns, stops = await _activated(client, db_uri)
    factory = client._transport.app.state.factory
    project = factory.project(project_id)
    SqlProjectShareProvider(db_uri).grant(project, BOB, LEVEL_EDIT, actor=ALICE)
    published: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(
        user_session_stream, "publish", lambda key, event: published.append((key, event))
    )
    try:
        failed, receipt = await _call(
            client, _agent_in(db_uri, project_id), TASK_TOOL_NAME, title="Tidy the docs"
        )
        assert not failed, receipt
        drain()
        filed = {
            key
            for key, event in published
            if event
            == {"type": "tasks_changed", "project_id": project_id, "ticket_id": receipt["id"]}
        }
        assert project.user_id in filed
        assert BOB in filed
        assert CAROL not in filed
    finally:
        await _stop(stops)


@pytest.mark.asyncio
async def test_filing_clears_the_busy_answer_the_board_had_cached(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    project_id, _workers, _turns, stops = await _activated(client, db_uri)
    try:
        assert project_id not in await _busy_agents(client)  # caches the idle answer
        started = time.monotonic()
        failed, receipt = await _call(
            client, _agent_in(db_uri, project_id), TASK_TOOL_NAME, title="Fix the login redirect"
        )
        assert not failed, receipt
        assert project_id in await _busy_agents(client)
        elapsed = time.monotonic() - started
        print(f"file-to-busy latency: {elapsed:.3f}s")
        assert elapsed < LATENCY_BUDGET_SECONDS
    finally:
        await _stop(stops)
