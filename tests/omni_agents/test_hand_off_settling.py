"""A hand-off whose delivery is still running: repeats wait on it, and a late failure flags it."""

from __future__ import annotations

import asyncio
import json
import logging
from types import SimpleNamespace
from typing import Any

import pytest

from omnigent.factory.sub_tasks import STUCK_LABEL
from omnigent.omni_agents import tools as omni_tools
from omnigent.omni_agents.tools import OmniTaskTools, TaskRecord, _delivery_failure

HANDED = {"id": "agent-1", "name": "Deploys", "session_id": "s" * 32}
PROJECT = SimpleNamespace(id="proj_1", config={})
CHAT = SimpleNamespace(id="chat_1", project_id="proj_1", root_conversation_id=None, labels={})


class _Board:
    """Stands in for Factory's board tools: records each call, files tickets as "t1"."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def call(
        self, _conversation: Any, tool: str, arguments: dict[str, Any], *_: Any, **__: Any
    ):
        self.calls.append((tool, arguments))
        output = {"id": "t1", "number": 5, "title": arguments.get("title", "Ship")}
        return {"result": {"output": json.dumps(output)}, "isError": False}


class _Watch:
    def __init__(self) -> None:
        self.calls: list[tuple[Any, str, str, str]] = []

    async def flag_hand_off_failed(
        self, project: Any, ticket_id: str, agent: str, cause: str
    ) -> None:
        self.calls.append((project, ticket_id, agent, cause))


def _tools(
    monkeypatch: pytest.MonkeyPatch, *, twin_after_first: bool = False
) -> tuple[OmniTaskTools, _Board]:
    board = _Board()
    tools = OmniTaskTools(None, board_tools=board)  # type: ignore[arg-type]
    monkeypatch.setattr(tools, "_hand_off_refusal", _none)
    monkeypatch.setattr(tools, "_at_limit", _false)
    monkeypatch.setattr(tools, "_categories_in_use", lambda *_: [])
    monkeypatch.setattr(tools, "_paused_at_kickoff", _false)
    monkeypatch.setattr(omni_tools, "record_first_task_notice", lambda *_: None)
    filed: list[Any] = []

    def same_chat_duplicate(_factory: Any, _project: Any, **_: Any) -> Any:
        # The first record finds nothing; a repeat finds the task it filed.
        return filed[0] if filed else None

    monkeypatch.setattr(omni_tools, "same_chat_duplicate", same_chat_duplicate)
    if twin_after_first:
        original = board.call

        async def record_filed(*args: Any, **kwargs: Any) -> Any:
            result = await original(*args, **kwargs)
            if args[1] == "ticket_create":
                filed.append(SimpleNamespace(id="t1", number=5, title="Ship", labels=[]))
            return result

        board.call = record_filed  # type: ignore[method-assign]
    return tools, board


async def _none(*_: Any, **__: Any) -> None:
    return None


async def _false(*_: Any, **__: Any) -> bool:
    return False


def _record() -> TaskRecord:
    return TaskRecord(title="Ship 2.1", handed_to="agent-1")


def _slow_delivery(monkeypatch: pytest.MonkeyPatch, gate: asyncio.Event, failure: str | None):
    delivered: list[str] = []

    async def deliver(
        _self: Any, _conversation: Any, _project: Any, ticket: dict[str, Any], *_: Any
    ) -> str | None:
        delivered.append(ticket["id"])
        await gate.wait()
        return failure

    monkeypatch.setattr(OmniTaskTools, "_deliver_hand_off", deliver)
    return delivered


@pytest.mark.asyncio
async def test_a_repeat_record_while_its_delivery_is_pending_is_the_same_task(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(omni_tools, "HAND_OFF_REPLY_WAIT_S", 0.02)
    gate = asyncio.Event()
    delivered = _slow_delivery(monkeypatch, gate, failure=None)
    tools, board = _tools(monkeypatch, twin_after_first=True)

    first = await tools._file_task(
        CHAT, PROJECT, _record(), "Ship 2.1", "", [], HANDED, None, None
    )
    second = await tools._file_task(
        CHAT, PROJECT, _record(), "Ship 2.1", "", [], HANDED, None, None
    )

    created = [call for call in board.calls if call[0] == "ticket_create"]
    assert len(created) == 1
    assert json.loads(second["result"]["output"])["existing"] is True
    assert "delivered" not in json.loads(first["result"]["output"])
    # Let the one delivery finish; a repeat never sends it again.
    gate.set()
    for _ in range(50):
        if tools._in_flight == {}:
            break
        await asyncio.sleep(0.01)
    assert tools._in_flight == {}
    await asyncio.gather(*tools._settling)
    assert delivered == ["t1"]


@pytest.mark.asyncio
async def test_a_cancelled_record_still_flags_a_late_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(omni_tools, "HAND_OFF_REPLY_WAIT_S", 30)
    gate = asyncio.Event()
    _slow_delivery(monkeypatch, gate, failure="no thread")
    tools, board = _tools(monkeypatch)

    record = asyncio.ensure_future(
        tools._file_task(CHAT, PROJECT, _record(), "Ship 2.1", "", [], HANDED, None, None)
    )
    for _ in range(100):
        if tools._in_flight:
            break
        await asyncio.sleep(0.01)
    record.cancel()
    with pytest.raises(asyncio.CancelledError):
        await record
    assert len(tools._settling) == 1

    gate.set()
    await asyncio.gather(*tools._settling)
    flags = [args for tool, args in board.calls if tool == "ticket_update"]
    assert flags and flags[0]["add_labels"] == [{"key": STUCK_LABEL, "value": "no thread"}]


@pytest.mark.asyncio
async def test_a_late_failure_is_flagged_through_the_failure_watch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tools, board = _tools(monkeypatch)
    watch = _Watch()
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(failure_watch=watch)))
    delivery: asyncio.Future[str | None] = asyncio.get_running_loop().create_future()
    delivery.set_result("no thread")

    await tools._settle_hand_off(delivery, PROJECT, CHAT, "t1", HANDED, None, request)

    assert watch.calls == [(PROJECT, "t1", "Deploys", "no thread")]
    assert board.calls == []


@pytest.mark.asyncio
async def test_a_late_failure_without_a_watch_flags_the_task_stuck(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tools, board = _tools(monkeypatch)
    delivery: asyncio.Future[str | None] = asyncio.get_running_loop().create_future()
    delivery.set_result("no thread")

    await tools._settle_hand_off(delivery, PROJECT, CHAT, "t1", HANDED, None, None)

    ((tool, args),) = board.calls
    assert tool == "ticket_update"
    assert args["add_labels"] == [{"key": STUCK_LABEL, "value": "no thread"}]
    assert args["comment"] == "Flagged Stuck: Deploys didn't get it: no thread."


@pytest.mark.asyncio
async def test_a_delivered_hand_off_flags_nothing_late(monkeypatch: pytest.MonkeyPatch) -> None:
    tools, board = _tools(monkeypatch)
    watch = _Watch()
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(failure_watch=watch)))
    delivery: asyncio.Future[str | None] = asyncio.get_running_loop().create_future()
    delivery.set_result(None)

    await tools._settle_hand_off(delivery, PROJECT, CHAT, "t1", HANDED, None, request)

    assert watch.calls == [] and board.calls == []


def test_a_raised_delivery_logs_its_traceback(caplog: pytest.LogCaptureFixture) -> None:
    async def boom() -> None:
        raise RuntimeError("socket closed")

    async def run() -> asyncio.Future[str | None]:
        task = asyncio.ensure_future(boom())
        await asyncio.wait({task})
        return task

    task = asyncio.run(run())
    with caplog.at_level(logging.WARNING, logger=omni_tools._logger.name):
        assert _delivery_failure(task) == omni_tools.HAND_OFF_NO_DELIVERY
    (record,) = [r for r in caplog.records if r.name == omni_tools._logger.name]
    assert record.exc_info is not None and record.exc_info[0] is RuntimeError


def test_the_schema_does_not_promise_a_slow_failure_is_reported() -> None:
    description = omni_tools._SCHEMA["description"]
    assert "A slower one leaves `delivered` out" in description
