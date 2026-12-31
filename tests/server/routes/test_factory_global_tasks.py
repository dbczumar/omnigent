"""The global Tasks list reads every visible board in one ticket statement."""

from __future__ import annotations

from typing import Any

import pytest

from omnigent.factory.priority import PRIORITY_HIGH, PRIORITY_URGENT
from omnigent.server.auth import LEVEL_EDIT, LEVEL_MANAGE
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from tests._helpers.statements import recorded_statements
from tests.server.routes.test_factory_identity_sessions import IDENTITY_AGENT_ID
from tests.server.routes.test_factory_routes import (  # noqa: F401 -- shared fixture
    AS_ALICE,
    AS_BOB,
    _counted,
    _project,
    _share,
    server,
)
from tests.server.test_project_access_provider import ALICE, BOB


async def _file(client: Any, project_id: str, title: str, headers: dict[str, str]) -> str:
    created = await client.post(
        f"/v1/projects/{project_id}/tickets", json={"title": title}, headers=headers
    )
    assert created.status_code == 200, created.text
    return created.json()["id"]


@pytest.mark.asyncio
async def test_tasks_list_spans_projects_with_needs_you_and_mine(server: Any, db_uri: str) -> None:  # noqa: F811
    """Tickets on two boards come back from one read, an ask routed to the viewer is
    flagged needs_you, Mine leaves out others' work, and Done reads the end stage."""
    client, _provider, _app = await server("factory")
    first = await _project(client, db_uri)
    second = await _project(client, db_uri)
    _share(db_uri, second, LEVEL_EDIT)
    mine = await _file(client, first, "Draft the launch post", AS_ALICE)
    asked = await _file(client, second, "Pick the export format", AS_BOB)
    raised = await client.patch(
        f"/v1/projects/{second}/tickets/{asked}",
        json={"add_labels": [{"key": "needs-human", "value": "CSV or JSON?"}]},
        headers=AS_BOB,
    )
    assert raised.status_code == 200, raised.text
    finished = await _file(client, first, "Old cleanup", AS_ALICE)
    moved = await client.patch(
        f"/v1/projects/{first}/tickets/{finished}", json={"stage_id": "done"}, headers=AS_ALICE
    )
    assert moved.status_code == 200, moved.text
    # The default stages let a requester cancel; it finishes as Canceled, not delivered.
    dropped = await _file(client, first, "Dropped idea", AS_ALICE)
    canceled = await client.patch(
        f"/v1/projects/{first}/tickets/{dropped}",
        json={"stage_id": "canceled", "comment": "Canceled by its requester."},
        headers=AS_ALICE,
    )
    assert canceled.status_code == 200, canceled.text

    with recorded_statements(db_uri) as statements:
        listed = await client.get("/v1/factory/tasks", params={"show": "all"}, headers=AS_ALICE)
    assert listed.status_code == 200, listed.text
    body = listed.json()
    rows = {row["id"]: row for row in body["data"]}
    assert set(rows) == {mine, asked, finished, dropped}
    assert {entry["id"] for entry in body["projects"]} == {first, second}
    ticket_reads = [s for s in _counted(statements) if "FROM project_tickets " in s]
    assert len(ticket_reads) == 1, ticket_reads

    assert rows[asked]["needs_you"] is True
    assert rows[asked]["ask"]["responders"] == [ALICE]
    assert rows[mine]["needs_you"] is False
    assert rows[finished]["state"] == "done" and rows[finished]["canceled"] is False
    assert rows[dropped]["state"] == "done" and rows[dropped]["canceled"] is True
    assert rows[mine]["state"] == "in_progress"
    assert rows[asked]["project_id"] == second

    # Bob sees the shared board only, and Alice's question isn't his to answer.
    bob = (await client.get("/v1/factory/tasks", params={"show": "all"}, headers=AS_BOB)).json()
    assert {row["id"] for row in bob["data"]} == {asked}
    assert bob["data"][0]["needs_you"] is False
    bob_mine = (await client.get("/v1/factory/tasks", headers=AS_BOB)).json()
    assert [row["id"] for row in bob_mine["data"]] == [asked]
    assert bob_mine["data"][0]["requested_by"] == BOB

    # Done older than the window drops out.
    recent = await client.get("/v1/factory/tasks", params={"done_days": 0}, headers=AS_ALICE)
    assert {finished, dropped}.isdisjoint(row["id"] for row in recent.json()["data"])

    # Hold restates the ask's label with its comment, so the ask stays open with Alice.
    assert rows[asked]["needs_human"] == "CSV or JSON?"
    held = await client.patch(
        f"/v1/projects/{second}/tickets/{asked}",
        json={
            "add_labels": [{"key": "needs-human", "value": rows[asked]["needs_human"]}],
            "comment": "On hold: not approved yet.",
        },
        headers=AS_ALICE,
    )
    assert held.status_code == 200, held.text
    after = (
        await client.get("/v1/factory/tasks", params={"show": "all"}, headers=AS_ALICE)
    ).json()
    still = next(row for row in after["data"] if row["id"] == asked)
    assert still["needs_you"] is True
    assert still["latest_update"] == "On hold: not approved yet."


@pytest.mark.asyncio
async def test_tasks_list_narrows_to_one_board(server: Any, db_uri: str) -> None:  # noqa: F811
    """An agent chat's Tasks tab reads only that agent's board; a board the caller
    can't see reads as empty rather than leaking its tickets."""
    client, _provider, _app = await server("factory")
    board = await _project(client, db_uri)
    other = await _project(client, db_uri)
    _share(db_uri, board, LEVEL_EDIT)
    on_board = await _file(client, board, "Fix the export", AS_ALICE)
    await _file(client, other, "Unrelated", AS_ALICE)
    asked = await client.patch(
        f"/v1/projects/{board}/tickets/{on_board}",
        json={"add_labels": [{"key": "needs-human", "value": "OK to merge?"}]},
        headers=AS_BOB,
    )
    assert asked.status_code == 200, asked.text

    narrowed = await client.get(
        "/v1/factory/tasks", params={"show": "all", "project": board}, headers=AS_ALICE
    )
    assert narrowed.status_code == 200, narrowed.text
    body = narrowed.json()
    assert [row["id"] for row in body["data"]] == [on_board]
    assert body["data"][0]["needs_you"] is True
    assert [entry["id"] for entry in body["projects"]] == [board]

    hidden = await client.get(
        "/v1/factory/tasks", params={"show": "all", "project": other}, headers=AS_BOB
    )
    assert hidden.status_code == 200, hidden.text
    assert hidden.json()["data"] == []


@pytest.mark.asyncio
async def test_tasks_list_times_its_steps(server: Any, db_uri: str) -> None:  # noqa: F811
    """Which step of the list is slow depends on the deployed data, so the response says."""
    client, _provider, _app = await server("factory")
    project = await _project(client, db_uri)
    await _file(client, project, "Fix the export", AS_ALICE)

    listed = await client.get("/v1/factory/tasks", headers=AS_ALICE)
    assert listed.status_code == 200, listed.text
    steps = dict(
        entry.strip().split(";desc=")[0].split(";dur=")
        for entry in listed.headers["server-timing"].split(",")
    )
    assert {"projects", "tickets", "rows", "workers"} <= steps.keys(), steps
    assert all(value.isdigit() for value in steps.values()), steps


@pytest.mark.asyncio
async def test_tasks_list_carries_each_tickets_priority(server: Any, db_uri: str) -> None:  # noqa: F811
    """The Tasks lists sort and mark by priority, so each row names its level."""
    client, _provider, _app = await server("factory")
    project = await _project(client, db_uri)
    urgent = await client.post(
        f"/v1/projects/{project}/tickets",
        json={"title": "Checkout is down", "priority": PRIORITY_URGENT},
        headers=AS_ALICE,
    )
    assert urgent.status_code == 200, urgent.text
    plain = await _file(client, project, "Tidy the docs", AS_ALICE)

    listed = await client.get("/v1/factory/tasks", params={"show": "all"}, headers=AS_ALICE)
    assert listed.status_code == 200, listed.text
    rows = {row["id"]: row for row in listed.json()["data"]}
    assert rows[urgent.json()["id"]]["priority"] == "urgent"
    assert rows[plain]["priority"] == "none"


@pytest.mark.asyncio
async def test_a_finished_task_asks_nothing(server: Any, db_uri: str) -> None:  # noqa: F811
    """A question raised before a task finished, such as a down role's Stuck flag, isn't
    one the person still answers once it's done or canceled; an open task's still is."""
    client, _provider, _app = await server("factory")
    project = await _project(client, db_uri)
    tickets = f"/v1/projects/{project}/tickets"
    flagged = {
        "add_labels": [
            {"key": "needs-human", "value": "The coordinator isn't running. Check it."},
            {"key": "stuck", "value": "the coordinator isn't running"},
        ]
    }
    open_one = await _file(client, project, "Still waiting", AS_ALICE)
    finished = await _file(client, project, "Write a haiku about snow", AS_ALICE)
    dropped = await _file(client, project, "Dropped idea", AS_ALICE)
    for ticket in (open_one, finished, dropped):
        raised = await client.patch(f"{tickets}/{ticket}", json=flagged, headers=AS_ALICE)
        assert raised.status_code == 200, raised.text
    for ticket, stage in ((finished, "done"), (dropped, "canceled")):
        moved = await client.patch(
            f"{tickets}/{ticket}", json={"stage_id": stage}, headers=AS_ALICE
        )
        assert moved.status_code == 200, moved.text
        # The flag stays on the ticket: only the stage moves.
        assert any(label["key"] == "needs-human" for label in moved.json()["labels"])

    listed = await client.get("/v1/factory/tasks", params={"show": "all"}, headers=AS_ALICE)
    assert listed.status_code == 200, listed.text
    rows = {row["id"]: row for row in listed.json()["data"]}
    for ticket in (finished, dropped):
        row = rows[ticket]
        assert row["state"] == "done"
        assert row["ask"] is None and row["approval"] is None, row
        assert row["needs_you"] is False and row["ask_needs_you"] is False
        assert row["needs_human"] is None and row["stuck"] is False
    assert rows[open_one]["stuck"] is True
    assert rows[open_one]["ask"] is not None


@pytest.mark.asyncio
async def test_a_task_nobody_has_picked_up_reads_as_not_started(server: Any, db_uri: str) -> None:  # noqa: F811
    """A task waiting in the first stage hasn't started, even after an edit; moving it on or
    a session working it starts it, and a finished one counts as started."""
    client, _provider, app = await server("factory")
    project = await _project(client, db_uri)
    waiting = await _file(client, project, "Waiting to be picked up", AS_ALICE)
    edited = await _file(client, project, "Reprioritized while waiting", AS_ALICE)
    moved = await _file(client, project, "Picked up", AS_ALICE)
    worked = await _file(client, project, "Worked in place", AS_ALICE)
    finished = await _file(client, project, "Finished", AS_ALICE)
    tickets = f"/v1/projects/{project}/tickets"
    for ticket, change in (
        (edited, {"priority": PRIORITY_HIGH}),
        (moved, {"stage_id": "in_progress"}),
        (finished, {"stage_id": "done"}),
    ):
        updated = await client.patch(f"{tickets}/{ticket}", json=change, headers=AS_ALICE)
        assert updated.status_code == 200, updated.text
    session = SqlAlchemyConversationStore(db_uri).create_conversation(
        title="work", agent_id=IDENTITY_AGENT_ID, project_id=project
    )
    app.state.factory.tickets.link_session(project, worked, session.id)

    listed = await client.get("/v1/factory/tasks", params={"show": "all"}, headers=AS_ALICE)
    assert listed.status_code == 200, listed.text
    rows = {row["id"]: row for row in listed.json()["data"]}
    assert rows[waiting]["started"] is False
    assert rows[waiting]["state"] == "in_progress"
    assert rows[edited]["latest_update"]
    assert rows[edited]["started"] is False
    assert rows[moved]["started"] is True
    assert rows[worked]["started"] is True
    assert rows[finished]["started"] is True


@pytest.mark.asyncio
async def test_a_task_whose_worker_waits_on_an_approval_waits_on_its_requester(
    server: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """A permission prompt in a session working a task puts it under Waiting on you for the
    board's Managers, naming the action; once answered, the task reads as in progress again."""
    from omnigent.runtime import pending_elicitations

    client, _provider, app = await server("factory")
    project = await _project(client, db_uri)
    _share(db_uri, project, LEVEL_EDIT)
    blocked = await _file(client, project, "Move the buttons", AS_ALICE)
    working = await _file(client, project, "Write the notes", AS_ALICE)
    store = SqlAlchemyConversationStore(db_uri)
    worker = store.create_conversation(
        title="worker", agent_id=IDENTITY_AGENT_ID, project_id=project
    )
    other = store.create_conversation(
        title="other", agent_id=IDENTITY_AGENT_ID, project_id=project
    )
    app.state.factory.tickets.link_session(project, blocked, worker.id)
    app.state.factory.tickets.link_session(project, working, other.id)
    pending_elicitations.record_publish(
        worker.id,
        {
            "type": "response.elicitation_request",
            "elicitation_id": "elicit_1",
            "params": {
                "message": "Claude wants to call **Bash**",
                "tool_name": "Bash",
                "tool_input": {"command": "git checkout -b move-buttons"},
            },
        },
    )
    try:
        rows = {
            row["id"]: row
            for row in (await client.get("/v1/factory/tasks", headers=AS_ALICE)).json()["data"]
        }
        assert rows[blocked]["needs_you"] is True
        assert rows[blocked]["approval"] == {
            "project_id": project,
            "ticket_id": blocked,
            "session_id": worker.id,
            "action": "approve git checkout",
            "elicitation_id": "elicit_1",
            "through_agent": False,
            "yes_no": True,
            "native_delivery_attempt": None,
            "native_delivery_action": None,
            "remember": None,
            "remember_fingerprint": None,
            "tool_name": None,
        }
        assert rows[working]["approval"] is None
        assert rows[working]["needs_you"] is False
        # Bob edits the board but doesn't manage it, so the prompt isn't his to answer.
        bob = {
            row["id"]: row
            for row in (
                await client.get("/v1/factory/tasks", params={"show": "all"}, headers=AS_BOB)
            ).json()["data"]
        }
        assert bob[blocked]["approval"] is None
        assert bob[blocked]["needs_you"] is False
    finally:
        pending_elicitations.resolve(worker.id, "elicit_1")
    after = {
        row["id"]: row
        for row in (await client.get("/v1/factory/tasks", headers=AS_ALICE)).json()["data"]
    }
    assert after[blocked]["approval"] is None
    assert after[blocked]["needs_you"] is False


def _prompt(session_id: str, command: str) -> None:
    from omnigent.runtime import pending_elicitations

    pending_elicitations.record_publish(
        session_id,
        {
            "type": "response.elicitation_request",
            "elicitation_id": "elicit_1",
            "params": {"tool_name": "Bash", "tool_input": {"command": command}},
        },
    )


@pytest.mark.asyncio
async def test_a_sub_tasks_approval_waits_on_its_task_unless_an_ask_comes_first(
    server: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """A prompt in a sub-task's worker stops the task it belongs to as well, and a
    question on the ticket is shown before the prompt."""
    from omnigent.runtime import pending_elicitations

    client, _provider, app = await server("factory")
    board = await _project(client, db_uri)
    _share(db_uri, board, LEVEL_EDIT)
    task = await _file(client, board, "Ship the release", AS_ALICE)
    step = await _file(client, board, "Tag the build", AS_ALICE)
    await _place(client, board, task, board, step)
    asked = await _file(client, board, "Pick a name", AS_ALICE)
    store = SqlAlchemyConversationStore(db_uri)
    step_worker = store.create_conversation(
        title="step", agent_id=IDENTITY_AGENT_ID, project_id=board
    )
    asked_worker = store.create_conversation(
        title="asked", agent_id=IDENTITY_AGENT_ID, project_id=board
    )
    app.state.factory.tickets.link_session(board, step, step_worker.id)
    app.state.factory.tickets.link_session(board, asked, asked_worker.id)
    raised = await client.patch(
        f"/v1/projects/{board}/tickets/{asked}",
        json={"add_labels": [{"key": "needs-human", "value": "Which name?"}]},
        headers=AS_BOB,
    )
    assert raised.status_code == 200, raised.text
    _prompt(step_worker.id, "cd repo && git tag v1")
    _prompt(asked_worker.id, "rm -rf build")
    try:
        listed = await client.get("/v1/factory/tasks", params={"show": "all"}, headers=AS_ALICE)
        assert listed.status_code == 200, listed.text
        rows = {row["id"]: row for row in listed.json()["data"]}
    finally:
        pending_elicitations.resolve(step_worker.id, "elicit_1")
        pending_elicitations.resolve(asked_worker.id, "elicit_1")
    expected = {
        "project_id": board,
        "ticket_id": step,
        "session_id": step_worker.id,
        "action": "approve git tag",
        "elicitation_id": "elicit_1",
        "through_agent": False,
        "yes_no": True,
        "native_delivery_attempt": None,
        "native_delivery_action": None,
        "remember": None,
        "remember_fingerprint": None,
        "tool_name": None,
    }
    # The list shows the task, not its sub-tasks.
    assert step not in rows
    assert rows[task]["approval"] == expected
    assert rows[task]["needs_you"] is True
    assert rows[asked]["ask"]["responders"] == [ALICE]
    assert rows[asked]["approval"] is None
    assert rows[asked]["needs_you"] is True


async def _agent_tasks(client: Any, board: str, task_filter: str, headers: dict[str, str]) -> Any:
    return await client.get(
        "/v1/factory/tasks", params={"project": board, "filter": task_filter}, headers=headers
    )


async def _place(client: Any, task_board: str, task: str, board: str, child: str) -> None:
    placed = await client.put(
        f"/v1/projects/{task_board}/tickets/{task}/children",
        headers=AS_ALICE,
        json={"child_ticket_id": child, "child_project_id": board},
    )
    assert placed.status_code == 200, placed.text


@pytest.mark.asyncio
async def test_agent_task_filters_scope_rows_to_the_caller(server: Any, db_uri: str) -> None:  # noqa: F811
    """Mine is what the caller requested, From my projects is sub-tasks of tasks on
    boards they're on, and All is every task the caller can see: the whole board for a
    Manager, and only the other two filters' tasks for an Editor."""
    client, _provider, _app = await server("factory")
    board = await _project(client, db_uri)
    shared_project = await _project(client, db_uri)
    private_project = await _project(client, db_uri)
    _share(db_uri, board, LEVEL_EDIT)
    _share(db_uri, shared_project, LEVEL_EDIT)
    alices = await _file(client, board, "Alice's request", AS_ALICE)
    bobs = await _file(client, board, "Bob's request", AS_BOB)
    # A sub-task of a task on a project Bob is on, and one on a project he isn't.
    shared_task = await _file(client, shared_project, "Launch", AS_ALICE)
    shared_step = await _file(client, board, "Launch step", AS_ALICE)
    await _place(client, shared_project, shared_task, board, shared_step)
    private_task = await _file(client, private_project, "Secret", AS_ALICE)
    private_step = await _file(client, board, "Secret step", AS_ALICE)
    await _place(client, private_project, private_task, board, private_step)

    async def ids(task_filter: str, headers: dict[str, str]) -> set[str]:
        listed = await _agent_tasks(client, board, task_filter, headers)
        assert listed.status_code == 200, listed.text
        return {row["id"] for row in listed.json()["data"]}

    assert await ids("mine", AS_BOB) == {bobs}
    # The owner's Mine is still only what they requested, not the whole board.
    assert await ids("mine", AS_ALICE) == {alices, shared_step, private_step}
    assert await ids("projects", AS_BOB) == {shared_step}
    assert await ids("projects", AS_ALICE) == {shared_step, private_step}

    # A question waiting on the caller shows under any filter.
    raised = await client.patch(
        f"/v1/projects/{board}/tickets/{bobs}",
        json={"add_labels": [{"key": "needs-human", "value": "Which branch?"}]},
        headers=AS_ALICE,
    )
    assert raised.status_code == 200, raised.text
    assert await ids("projects", AS_BOB) == {shared_step, bobs}

    # An Editor's All is their own and their projects' tasks; others' requests stay hidden.
    assert await ids("all", AS_BOB) == {bobs, shared_step}
    _share(db_uri, board, LEVEL_MANAGE)
    everything = await _agent_tasks(client, board, "all", AS_BOB)
    assert everything.status_code == 200, everything.text
    rows = {row["id"]: row for row in everything.json()["data"]}
    assert set(rows) == {alices, bobs, shared_step, private_step}
    assert (rows[alices]["requested_by"], rows[bobs]["requested_by"]) == (ALICE, BOB)

    # A filter is for one board.
    unscoped = await client.get("/v1/factory/tasks", params={"filter": "mine"}, headers=AS_BOB)
    assert unscoped.status_code == 400, unscoped.text


@pytest.mark.asyncio
async def test_a_task_lists_its_sub_tasks_in_order_with_their_own_state(
    server: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """A task's row carries its sub-tasks as rows, in the task's order, while the list
    keeps them out of its top level. A sub-task on a board the viewer can't read is
    counted but not shown."""
    client, _provider, _app = await server("factory")
    board = await _project(client, db_uri)
    other = await _project(client, db_uri)
    _share(db_uri, board, LEVEL_EDIT)
    task = await _file(client, board, "Ship the release", AS_ALICE)
    steps = [await _file(client, board, title, AS_ALICE) for title in ("Tag", "Build", "Post")]
    private = await _file(client, other, "Tell the press", AS_ALICE)
    for step in steps:
        await _place(client, board, task, board, step)
    await _place(client, board, task, other, private)
    finished = await client.patch(
        f"/v1/projects/{board}/tickets/{steps[0]}", json={"stage_id": "done"}, headers=AS_ALICE
    )
    assert finished.status_code == 200, finished.text
    asked = await client.patch(
        f"/v1/projects/{board}/tickets/{steps[1]}",
        json={
            "add_labels": [{"key": "needs-human", "value": "Which build?"}],
            "comment": "@" + ALICE + " Which build?",
        },
        headers=AS_BOB,
    )
    assert asked.status_code == 200, asked.text
    # A sub-task with its own sub-task waiting on Alice reads as waiting on her too.
    nested = await _file(client, board, "Pick the venue", AS_ALICE)
    await _place(client, board, steps[2], board, nested)
    nested_ask = await client.patch(
        f"/v1/projects/{board}/tickets/{nested}",
        json={
            "add_labels": [{"key": "needs-human", "value": "Which venue?"}],
            "comment": "@" + ALICE + " Which venue?",
        },
        headers=AS_BOB,
    )
    assert nested_ask.status_code == 200, nested_ask.text

    async def task_row(headers: dict[str, str], **params: str) -> dict[str, Any]:
        listed = await client.get(
            "/v1/factory/tasks", params={"show": "all", **params}, headers=headers
        )
        assert listed.status_code == 200, listed.text
        rows = {row["id"]: row for row in listed.json()["data"]}
        # Sub-tasks show under their task, not as tasks of their own.
        assert not {*steps, private} & rows.keys()
        return rows[task]

    row = await task_row(AS_ALICE)
    assert row["progress"]["done"] == 1 and row["progress"]["total"] == 4
    subs = row["sub_tasks"]
    assert [sub["id"] for sub in subs] == [*steps, private]
    assert [sub["state"] for sub in subs] == ["done", "in_progress", "in_progress", "in_progress"]
    assert [sub["needs_you"] for sub in subs] == [False, True, True, False]
    assert subs[2]["waiting_on"]["ticket_id"] == nested
    assert subs[1]["ask"]["question"]
    # Each is a full row: the same columns as a task's.
    assert {"project_name", "agent", "updated_at", "title"} <= subs[3].keys()
    assert all("sub_tasks" not in sub for sub in subs)

    # One board's list still shows a sub-task on another board the viewer can read.
    narrowed = await task_row(AS_ALICE, project=board)
    assert [sub["id"] for sub in narrowed["sub_tasks"]] == [*steps, private]
    assert narrowed["sub_tasks"][3]["project_id"] == other

    # Bob can't read the other board, so its sub-task is counted but not shown.
    bob = await task_row(AS_BOB)
    assert bob["progress"]["total"] == 4
    assert [sub["id"] for sub in bob["sub_tasks"]] == steps
