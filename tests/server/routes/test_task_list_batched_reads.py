"""The Tasks list and the working-agents poll read each kind of linked record once for every
board, not once a row or a board, on a seed where each kind has real rows across many boards:
asks, sub-tasks, permission prompts, hand-offs with receivers, and questions down them."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest

from omnigent.factory import global_tasks
from omnigent.factory.stages import DONE
from omnigent.factory.stall import NEEDS_HUMAN_LABEL
from omnigent.factory.ticket_store import EventActor, SqlAlchemyProjectTicketStore
from omnigent.omni_agents import working
from omnigent.omni_agents.hand_offs import ASKED_BY_LABEL
from omnigent.runtime import pending_elicitations
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from tests._helpers.statements import recorded_statements
from tests.server.routes.test_factory_identity_sessions import (  # noqa: F401 -- shared fixture
    ALICE,
    HEADERS,
    IDENTITY_AGENT_ID,
    client_for,
)
from tests.server.routes.test_slow_task_list_routes import _agent_board, _file, _real
from tests.server.test_omni_hand_off_link import _hand_off, _watch

#: Agent boards besides the caller's Omni, each with every kind of linked record.
AGENT_BOARDS = 17
#: Every read the Tasks list makes over the seed; one read a row or board needs about 190.
TASKS_READS_MAX = 60
#: Every read the working poll makes over the seed; one read a board needs about 330.
WORKING_READS_MAX = 60
#: Most reads any one list phase makes; each kind of record is a batch or a page of batches.
PHASE_READS_MAX = 20
_TASKS = ("/v1/factory/tasks", {"show": "all", "done_days": "7"})
_WORKING = ("/v1/omni-agents/working", {})
_PROMPT = "elicit_1"


async def _place(client: Any, board: str, task: str, child: str) -> None:
    placed = await client.put(
        f"/v1/projects/{board}/tickets/{task}/children",
        headers=HEADERS,
        json={"child_ticket_id": child, "child_project_id": board},
    )
    assert placed.status_code == 200, placed.text


async def _ask(client: Any, board: str, ticket: str, question: str) -> None:
    raised = await client.patch(
        f"/v1/projects/{board}/tickets/{ticket}",
        json={"add_labels": [{"key": NEEDS_HUMAN_LABEL, "value": question}]},
        headers=HEADERS,
    )
    assert raised.status_code == 200, raised.text


async def _seed(client: Any, db_uri: str) -> list[str]:
    """Each agent board gets plain tasks, an asked one, a task with two sub-tasks (one asked),
    a worked one (prompted on every other board) and a hand-off from Omni whose receiver asks
    on every other board and has a sub-task on every third. Returns the prompted sessions."""
    factory = client._transport.app.state.factory
    conversations = SqlAlchemyConversationStore(db_uri)
    tickets = SqlAlchemyProjectTicketStore(db_uri)
    omni = _agent_board(db_uri, "Omni", builtin="omni")
    boards = [_agent_board(db_uri, f"Agent {i}") for i in range(AGENT_BOARDS)]
    hand_offs = []
    prompted = []
    for i, board in enumerate(boards):
        for n in range(3):
            await _file(client, board, f"Plain {i}.{n}")
        await _ask(client, board, await _file(client, board, f"Asked {i}"), "Which one?")
        task = await _file(client, board, f"Parent {i}")
        for n in range(2):
            child = await _file(client, board, f"Step {i}.{n}")
            await _place(client, board, task, child)
            if n == 0:
                await _ask(client, board, child, "Go ahead?")
        worked = await _file(client, board, f"Worked {i}")
        worker = conversations.create_conversation(
            title="worker", agent_id=IDENTITY_AGENT_ID, project_id=board
        )
        factory.tickets.link_session(board, worked, worker.id)
        if i % 2 == 0:
            prompted.append(worker.id)
        hand_offs.append(_hand_off(db_uri, omni, board))
    latest = max(hand_off.sender.created_at for hand_off in hand_offs)
    await _watch(factory, db_uri, latest + 60).check_once()
    actor = EventActor(user_id=ALICE)
    for i, hand_off in enumerate(hand_offs):
        receiver = hand_off.receiver
        if i % 2 == 0:
            tickets.update_ticket(
                receiver.project_id,
                receiver.id,
                actor=actor,
                labels=[
                    {"key": ASKED_BY_LABEL, "value": hand_off.chat.id},
                    {"key": NEEDS_HUMAN_LABEL, "value": "Ship it?"},
                ],
            )
        if i % 3 == 0:
            child = await _file(client, receiver.project_id, f"Receiver step {i}")
            await _place(client, receiver.project_id, receiver.id, child)
        if i % 4 == 3:
            # A finished hand-off still names the agent that did it.
            tickets.update_ticket(
                hand_off.sender.project_id, hand_off.sender.id, actor=actor, stage_id=DONE
            )
    for session_id in prompted:
        pending_elicitations.record_publish(
            session_id,
            {
                "type": "response.elicitation_request",
                "elicitation_id": _PROMPT,
                "params": {"tool_name": "Bash", "tool_input": {"command": "git push"}},
            },
        )
    return prompted


@pytest.fixture
async def seeded(client_for: Any, db_uri: str) -> AsyncIterator[Any]:  # noqa: F811
    client = client_for("factory")
    prompted = await _seed(client, db_uri)
    try:
        # The first list records the prompts' counts, a write the measured reads mustn't include.
        warmed = await client.get(_TASKS[0], params=_TASKS[1], headers=HEADERS)
        assert warmed.status_code == 200, warmed.text
        yield client
    finally:
        for session_id in prompted:
            pending_elicitations.resolve(session_id, _PROMPT)


async def _read(client: Any, route: tuple[str, dict[str, str]]) -> Any:
    working.clear_busy_cache()
    got = await client.get(route[0], params=route[1], headers=HEADERS)
    assert got.status_code == 200, got.text
    return got


def _counting_phases(statements: list[str], monkeypatch: pytest.MonkeyPatch) -> dict[str, int]:
    """Count the reads made in each list phase, as its Server-Timing entry times them."""
    counts: dict[str, int] = {}
    seen = [0]
    mark = global_tasks.ListPhases.mark

    def counted(self: global_tasks.ListPhases, name: str) -> None:
        total = len(_real(statements))
        counts[name] = counts.get(name, 0) + total - seen[0]
        seen[0] = total
        mark(self, name)

    monkeypatch.setattr(global_tasks.ListPhases, "mark", counted)
    return counts


def _unbatched(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each list reads its rows' records one row and one board at a time, as before."""
    monkeypatch.setattr(global_tasks, "_warm_reads", lambda *_args: None, raising=False)
    prefetch = working.prefetch_boards

    def per_board(*args: Any, **kwargs: Any) -> Any:
        found = prefetch(*args, **kwargs)
        found.reads = None
        found.approvals = None
        return found

    monkeypatch.setattr(working, "prefetch_boards", per_board)


@pytest.mark.asyncio
async def test_tasks_list_reads_each_kind_once_for_every_board(
    seeded: Any, db_uri: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    with recorded_statements(db_uri) as statements:
        counts = _counting_phases(statements, monkeypatch)
        body = (await _read(seeded, _TASKS)).json()

    rows = body["data"]
    # Every kind of record the reads batch is really there to read.
    assert sum(1 for row in rows if row["ask"]) == AGENT_BOARDS
    assert sum(1 for row in rows if row["approval"]) == (AGENT_BOARDS + 1) // 2
    hand_offs = [row["hand_off"] for row in rows if row["hand_off"]]
    assert len(hand_offs) == AGENT_BOARDS
    assert all(hand_off["agent_id"] for hand_off in hand_offs)
    assert sum(1 for row in rows if row["waiting_on"]) >= (AGENT_BOARDS + 1) // 2
    assert sum(len(row["sub_tasks"]) for row in rows) >= 2 * AGENT_BOARDS
    assert len(_real(statements)) <= TASKS_READS_MAX, counts
    assert max(counts.values()) <= PHASE_READS_MAX, counts


@pytest.mark.asyncio
async def test_working_poll_reads_each_kind_once_for_every_board(
    seeded: Any, db_uri: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    with recorded_statements(db_uri) as statements:
        counts = _counting_phases(statements, monkeypatch)
        got = await _read(seeded, _WORKING)

    # Every agent board's asked sub-task waits on the caller.
    assert len(got.json()["needs_you"]) > AGENT_BOARDS // 2
    assert len(_real(statements)) <= WORKING_READS_MAX, counts


@pytest.mark.asyncio
async def test_working_poll_times_its_steps(seeded: Any) -> None:
    timing = (await _read(seeded, _WORKING)).headers["Server-Timing"]
    steps = {entry.split(";")[0].strip() for entry in timing.split(",")}
    assert {"agents", "boards", "running", "approvals", "receivers", "scans"} <= steps


@pytest.mark.asyncio
@pytest.mark.parametrize("route", [_TASKS, _WORKING], ids=["tasks", "working"])
async def test_batched_reads_answer_as_reading_each_row(
    seeded: Any, monkeypatch: pytest.MonkeyPatch, route: tuple[str, dict[str, str]]
) -> None:
    batched = (await _read(seeded, route)).json()
    _unbatched(monkeypatch)
    assert (await _read(seeded, route)).json() == batched
