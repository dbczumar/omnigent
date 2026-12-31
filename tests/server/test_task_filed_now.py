"""A task an agent files to start now goes straight to In progress and spins, a task held for
the person's go waits in the first stage, and the board's readers hear of each filing at once."""

from __future__ import annotations

import time
from types import SimpleNamespace
from typing import Any

import pytest

from omnigent.factory.global_tasks import list_tasks
from omnigent.factory.share_provider import SqlProjectShareProvider
from omnigent.factory.stages import project_stages
from omnigent.factory.task_filed import drain
from omnigent.omni_agents import working
from omnigent.omni_agents.guidance import TASK_TOOL_NAME
from omnigent.omni_agents.working import clear_busy_cache
from omnigent.planes.project_records import factory_settings
from omnigent.runtime import user_session_stream
from omnigent.server.auth import LEVEL_READ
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
DAVE = "dave@example.com"

#: Filing to a reader's busy answer must land well inside a second; the target is 1 s.
LATENCY_BUDGET_SECONDS = 1.5


@pytest.fixture(autouse=True)
def _fresh_busy_answers(monkeypatch: pytest.MonkeyPatch) -> None:
    # A forget rescans on the next read here; the production grace has its own test.
    monkeypatch.setattr(working, "FORGET_GRACE_SECONDS", 0.0)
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
    shares = SqlProjectShareProvider(db_uri)
    shares.grant(project, BOB, LEVEL_READ, actor=ALICE)
    shares.grant(project, DAVE, LEVEL_READ, actor=ALICE)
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

        # Once its share is removed, a person gets no notice, even though they had one before.
        shares.revoke(project, DAVE, actor=ALICE)
        failed, later = await _call(
            client, _agent_in(db_uri, project_id), TASK_TOOL_NAME, title="Tidy the logs"
        )
        assert not failed, later
        drain()
        after = {
            key
            for key, event in published
            if event
            == {"type": "tasks_changed", "project_id": project_id, "ticket_id": later["id"]}
        }
        assert BOB in after
        assert DAVE not in after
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


def test_a_scan_that_straddles_a_forget_does_not_cache_its_stale_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A board read that began before a filing must not write its idle answer back after the
    filing cleared the cache; the next read scans again and sees the task."""
    from omnigent.omni_agents import working

    clear_busy_cache()
    scans: list[int] = []

    def list_tasks(*_args: object, **_kwargs: object) -> dict[str, list[dict[str, object]]]:
        scans.append(len(scans))
        if len(scans) == 1:
            # The filing lands while this read is still running.
            working.forget_board_busy("board", filed=True)
            return {"data": []}
        return {"data": [{"project_id": "board", "spinning": True, "mine": True, "id": "t"}]}

    monkeypatch.setattr(working, "list_tasks", list_tasks)
    agent = SimpleNamespace(id="agent", project=SimpleNamespace(id="board"), access="owner")
    factory = object()  # Only passed through to the stubbed read.

    assert working._board_read(factory, agent, ALICE).busy is False
    assert working._board_read(factory, agent, ALICE).busy is True
    assert len(scans) == 2
    clear_busy_cache()


def test_a_stage_move_after_a_filing_in_one_scan_still_drops_the_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A stage move's grace must not let a scan that began before a filing cache the idle
    answer it read before the task existed."""
    from omnigent.omni_agents import working

    clear_busy_cache()
    scans: list[int] = []

    def list_tasks(*_args: object, **_kwargs: object) -> dict[str, list[dict[str, object]]]:
        scans.append(len(scans))
        if len(scans) == 1:
            working.forget_board_busy("board", filed=True)
            working.forget_board_busy("board")
            return {"data": []}
        return {"data": [{"project_id": "board", "spinning": True, "mine": True, "id": "t"}]}

    monkeypatch.setattr(working, "list_tasks", list_tasks)
    agent = SimpleNamespace(id="agent", project=SimpleNamespace(id="board"), access="owner")
    factory = object()  # Only passed through to the stubbed read.

    assert working._board_read(factory, agent, ALICE).busy is False
    assert working._board_read(factory, agent, ALICE).busy is True
    clear_busy_cache()


def test_a_failing_notice_does_not_stop_the_notices_after_it() -> None:
    """One notice's failure must not kill the delivery worker, or every later filing is lost."""
    from omnigent.factory import task_filed

    delivered: list[str] = []

    def boom() -> None:
        raise RuntimeError("reader lookup broke")

    task_filed._submit(boom)
    task_filed._submit(delivered.append, "after")
    drain()
    assert delivered == ["after"]


def test_a_factory_with_the_listener_installed_is_collected_once_dropped() -> None:
    """The listener's remover keeps the factory it stops, so the factory must sit on the
    factory itself; a module-level map would hold every test app's factory for the process."""
    import gc
    import weakref

    from omnigent.factory import task_filed

    class Factory:
        def __init__(self) -> None:
            self._listeners: list[object] = []

        def on_ticket_events(self, listener: object) -> object:
            self._listeners.append(listener)

            def remove() -> None:
                self._listeners.remove(listener)

            return remove

    factory = Factory()
    task_filed.install_task_filed(factory, announce=lambda *_: None, forget_busy=None)
    task_filed.install_task_filed(factory, announce=lambda *_: None, forget_busy=None)
    assert len(factory._listeners) == 1  # Installing again replaces the listener
    ref = weakref.ref(factory)
    del factory
    gc.collect()
    assert ref() is None


def test_a_filing_forgets_the_busy_answer_at_once_and_a_stage_move_keeps_the_grace() -> None:
    """A new task must spin on the next poll, while a burst of stage moves still shares one
    scan per grace window."""
    from omnigent.factory import task_filed
    from omnigent.factory.runtime import TicketActivityChange

    class Factory:
        def on_ticket_events(self, listener: Any) -> Any:
            self.listener = listener
            return lambda: None

    forgets: list[tuple[str, bool]] = []
    factory = Factory()
    task_filed.install_task_filed(
        factory, announce=None, forget_busy=lambda board, filed: forgets.append((board, filed))
    )

    def change(kind: str, payload: dict[str, Any]) -> TicketActivityChange:
        event = SimpleNamespace(kind=kind, payload=payload)
        return TicketActivityChange(1, "board", "t", 1, events=(event,))  # type: ignore[arg-type]

    factory.listener(change("created", {}))
    factory.listener(change("updated", {"stage": "done"}))
    factory.listener(change("updated", {"title": "renamed"}))
    assert forgets == [("board", True), ("board", False)]
