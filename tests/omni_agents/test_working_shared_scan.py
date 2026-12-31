"""Concurrent polls of one board share its scan instead of each holding a worker thread."""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from typing import Any

import pytest

from omnigent.omni_agents import working


@pytest.fixture(autouse=True)
def _fresh_cache() -> Any:
    working.clear_busy_cache()
    yield
    working.clear_busy_cache()


def _agent(project_id: str) -> Any:
    return SimpleNamespace(
        id=f"agent-{project_id}", access="owner", project=SimpleNamespace(id=project_id)
    )


# A scan that outlasts the cache's lifetime is when a second scan costs most.
@pytest.mark.parametrize("cache_seconds", [10.0, 0.1], ids=["scan-shorter", "scan-longer"])
def test_a_burst_of_polls_on_one_board_scans_it_once(
    monkeypatch: pytest.MonkeyPatch, cache_seconds: float
) -> None:
    monkeypatch.setattr(working, "BUSY_CACHE_SECONDS", cache_seconds)
    scans = 0
    entered = threading.Event()

    def slow_list_tasks(_factory: object, _user: str | None, **kwargs: Any) -> dict[str, Any]:
        nonlocal scans
        scans += 1
        entered.set()
        time.sleep(0.5)
        row = {
            "id": "t1",
            "project_id": kwargs["project_id"],
            "spinning": True,
            "mine": True,
            "number": 1,
            "created_at": 1,
            "state": "in_progress",
        }
        return {"data": [row]}

    monkeypatch.setattr(working, "list_tasks", slow_list_tasks)
    agent = _agent("p1")
    with ThreadPoolExecutor(max_workers=8) as pool:
        first = pool.submit(working._board_read, object(), agent, "alice")
        assert entered.wait(5)
        rest = [pool.submit(working._board_read, object(), agent, "alice") for _ in range(7)]
        answers = [first.result(5), *(future.result(5) for future in rest)]

    assert scans == 1
    assert all(answer.busy for answer in answers)


def test_another_caller_or_board_scans_on_its_own(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[str | None, str]] = []

    def list_tasks(_factory: object, user: str | None, **kwargs: Any) -> dict[str, Any]:
        seen.append((user, kwargs["project_id"]))
        return {"data": []}

    monkeypatch.setattr(working, "list_tasks", list_tasks)
    working._board_read(object(), _agent("p1"), "alice")
    working._board_read(object(), _agent("p1"), "bob")
    working._board_read(object(), _agent("p2"), "alice")
    working._board_read(object(), _agent("p1"), "alice")

    assert seen == [("alice", "p1"), ("bob", "p1"), ("alice", "p2")]


def _counting(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str | None, str]]:
    seen: list[tuple[str | None, str]] = []

    def list_tasks(_factory: object, user: str | None, **kwargs: Any) -> dict[str, Any]:
        seen.append((user, kwargs["project_id"]))
        return {"data": []}

    monkeypatch.setattr(working, "list_tasks", list_tasks)
    return seen


def test_a_change_on_one_board_keeps_the_others_cached(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _counting(monkeypatch)
    working._board_read(object(), _agent("p1"), "alice")
    working._board_read(object(), _agent("p2"), "alice")
    working.forget_board_busy("p2")
    monkeypatch.setattr(working, "FORGET_GRACE_SECONDS", 0.0)
    working.forget_board_busy("p2")
    working._board_read(object(), _agent("p1"), "alice")
    working._board_read(object(), _agent("p2"), "alice")

    assert seen == [("alice", "p1"), ("alice", "p2"), ("alice", "p2")]


def test_a_burst_of_changes_rescans_a_board_once_per_grace(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen = _counting(monkeypatch)
    now = [1000.0]
    monkeypatch.setattr(working, "time", SimpleNamespace(monotonic=lambda: now[0]))
    working._board_read(object(), _agent("p1"), "alice")
    for _ in range(5):
        now[0] += 0.1
        working.forget_board_busy("p1")
        working._board_read(object(), _agent("p1"), "alice")
    assert len(seen) == 1
    now[0] += working.FORGET_GRACE_SECONDS
    working._board_read(object(), _agent("p1"), "alice")
    assert len(seen) == 2


def test_a_poll_that_joined_a_scan_overlapping_a_filing_scans_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scans = 0
    entered = threading.Event()
    release = threading.Event()

    def list_tasks(_factory: object, _user: str | None, **kwargs: Any) -> dict[str, Any]:
        nonlocal scans
        scans += 1
        if scans == 1:
            entered.set()
            assert release.wait(5)
            return {"data": []}
        row = {
            "id": "t1",
            "project_id": kwargs["project_id"],
            "spinning": True,
            "mine": True,
            "number": 1,
            "created_at": 1,
            "state": "in_progress",
        }
        return {"data": [row]}

    monkeypatch.setattr(working, "list_tasks", list_tasks)
    agent = _agent("p1")
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(working._board_read, object(), agent, "alice")
        assert entered.wait(5)
        joined = pool.submit(working._board_read, object(), agent, "alice")
        time.sleep(0.2)
        working.forget_board_busy("p1", filed=True)
        release.set()
        assert not first.result(5).busy
        assert joined.result(5).busy

    assert scans == 2
