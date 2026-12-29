"""A done task's state follows its milestones: placing an open one under it reopens it."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from omnigent.omni_agents import OMNI_AGENT_CONFIG_KEY
from omnigent.omni_agents.task_briefs import TaskBriefs
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.server.routes.test_factory_routes import (  # noqa: F401 -- shared fixture
    AS_ALICE,
    _project,
    server,
)
from tests.server.test_project_access_provider import ALICE

pytestmark = pytest.mark.asyncio


def _agent_board(db_uri: str, project_id: str) -> None:
    store = SqlAlchemyProjectStore(db_uri)
    project = store.get(project_id, user_id=ALICE)
    assert project is not None
    block = {"v": 1, "instructions": "", "builtin": None}
    assert store.update(
        project_id, user_id=ALICE, config={**project.config, OMNI_AGENT_CONFIG_KEY: block}
    )


async def _ticket(
    client: httpx.AsyncClient, project_id: str, title: str, stage_id: str | None = None
) -> str:
    body: dict[str, Any] = {"title": title}
    created = await client.post(f"/v1/projects/{project_id}/tickets", headers=AS_ALICE, json=body)
    assert created.status_code == 200, created.text
    ticket_id = created.json()["id"]
    if stage_id is not None:
        moved = await client.patch(
            f"/v1/projects/{project_id}/tickets/{ticket_id}",
            headers=AS_ALICE,
            json={"stage_id": stage_id},
        )
        assert moved.status_code == 200, moved.text
    return ticket_id


async def _place(client: httpx.AsyncClient, project_id: str, task: str, child: str) -> None:
    placed = await client.put(
        f"/v1/projects/{project_id}/tickets/{task}/children",
        headers=AS_ALICE,
        json={"child_ticket_id": child},
    )
    assert placed.status_code == 200, placed.text


async def _task_row(client: httpx.AsyncClient, project_id: str, task: str) -> dict[str, Any]:
    listed = await client.get(
        "/v1/factory/tasks", params={"show": "all", "project": project_id}, headers=AS_ALICE
    )
    assert listed.status_code == 200, listed.text
    return next(row for row in listed.json()["data"] if row["id"] == task)


async def _stage(client: httpx.AsyncClient, project_id: str, ticket_id: str) -> str:
    read = await client.get(f"/v1/projects/{project_id}/tickets/{ticket_id}", headers=AS_ALICE)
    assert read.status_code == 200, read.text
    return read.json()["stage_id"]


async def test_placing_open_milestones_under_a_task_its_done_first_one_closed_reopens_it(
    server: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards the reported case: a parent whose first child is already Done closes, and the
    three open children placed after it reopen it, so it reads 1 of 4, not Done."""
    client, _provider, app = await server("factory")
    board = await _project(client, db_uri)
    _agent_board(db_uri, board)
    briefs = TaskBriefs(app.state.factory)
    task = await _ticket(client, board, "Launch the export", stage_id="in_progress")

    await _place(client, board, task, await _ticket(client, board, "Spec", stage_id="done"))
    await briefs.heard(board, task)
    assert await _stage(client, board, task) == "done"

    for title in ("Fix merged", "Released", "Outcome confirmed"):
        await _place(client, board, task, await _ticket(client, board, title))
        await briefs.heard(board, task)

    # Back where it closed from, reading its milestones again.
    assert await _stage(client, board, task) == "in_progress"
    row = await _task_row(client, board, task)
    assert row["progress"] == {"done": 1, "total": 4, "state": "in_progress"}
    assert row["latest_update"] == "1 of 4 sub-tasks done. Next: “Fix merged”."


async def test_a_task_someone_closed_by_hand_reopens_only_when_a_milestone_is_added(
    server: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that a person's close stands through progress on its milestones, and that a
    task reopened by a new milestone closes again once every milestone is done."""
    client, _provider, app = await server("factory")
    board = await _project(client, db_uri)
    _agent_board(db_uri, board)
    briefs = TaskBriefs(app.state.factory)
    task = await _ticket(client, board, "Launch the export", stage_id="in_progress")
    first = await _ticket(client, board, "Fix merged")
    await _place(client, board, task, first)
    await briefs.heard(board, task)

    moved = await client.patch(
        f"/v1/projects/{board}/tickets/{task}", headers=AS_ALICE, json={"stage_id": "done"}
    )
    assert moved.status_code == 200, moved.text
    await briefs.heard(board, task)
    assert await _stage(client, board, task) == "done"

    third = await _ticket(client, board, "Docs")
    await _place(client, board, task, third)
    await briefs.heard(board, task)
    assert await _stage(client, board, task) == "in_progress"
    # Progress on the milestones it was closed over leaves the close standing.
    closed = await client.patch(
        f"/v1/projects/{board}/tickets/{task}", headers=AS_ALICE, json={"stage_id": "done"}
    )
    assert closed.status_code == 200, closed.text
    await briefs.heard(board, task)
    finished = await client.patch(
        f"/v1/projects/{board}/tickets/{third}", headers=AS_ALICE, json={"stage_id": "done"}
    )
    assert finished.status_code == 200, finished.text
    await briefs.heard(board, third)
    assert await _stage(client, board, task) == "done"

    second = await _ticket(client, board, "Released")
    await _place(client, board, task, second)
    await briefs.heard(board, task)
    assert await _stage(client, board, task) == "in_progress"

    for child in (first, second):
        done = await client.patch(
            f"/v1/projects/{board}/tickets/{child}", headers=AS_ALICE, json={"stage_id": "done"}
        )
        assert done.status_code == 200, done.text
        await briefs.heard(board, child)
    assert await _stage(client, board, task) == "done"


async def test_a_done_task_reopens_for_a_new_milestone_after_one_left_and_much_activity(
    server: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that a milestone swapped in at the same count, after more activity than one
    page of events, still reopens the task: it's a new milestone, not the one it closed over."""
    client, _provider, app = await server("factory")
    board = await _project(client, db_uri)
    _agent_board(db_uri, board)
    briefs = TaskBriefs(app.state.factory)
    task = await _ticket(client, board, "Launch the export", stage_id="in_progress")
    spec = await _ticket(client, board, "Spec", stage_id="done")
    await _place(client, board, task, spec)
    await briefs.heard(board, task)
    assert await _stage(client, board, task) == "done"

    for index in range(60):
        commented = await client.post(
            f"/v1/projects/{board}/tickets/{task}/comments",
            headers=AS_ALICE,
            json={"text": f"Note {index}"},
        )
        assert commented.status_code == 200, commented.text
    removed = await client.delete(
        f"/v1/projects/{board}/tickets/{task}/children/{spec}", headers=AS_ALICE
    )
    assert removed.status_code == 200, removed.text
    await briefs.heard(board, task)
    assert await _stage(client, board, task) == "done"

    await _place(client, board, task, await _ticket(client, board, "Fix merged"))
    await briefs.heard(board, task)
    assert await _stage(client, board, task) == "in_progress"


async def _move(client: httpx.AsyncClient, project_id: str, ticket_id: str, stage: str) -> None:
    moved = await client.patch(
        f"/v1/projects/{project_id}/tickets/{ticket_id}",
        headers=AS_ALICE,
        json={"stage_id": stage},
    )
    assert moved.status_code == 200, moved.text


async def test_a_done_task_with_milestones_open_says_so_and_keeps_counting(
    server: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that a Done task whose milestones aren't all finished never claims they are:
    its brief reads the same counts as its progress, and follows them while it stays done."""
    client, _provider, app = await server("factory")
    board = await _project(client, db_uri)
    _agent_board(db_uri, board)
    briefs = TaskBriefs(app.state.factory)
    task = await _ticket(client, board, "Launch the export", stage_id="in_progress")
    await _place(client, board, task, await _ticket(client, board, "Spec", stage_id="done"))
    await briefs.heard(board, task)
    assert await _stage(client, board, task) == "done"
    assert (await _task_row(client, board, task))["latest_update"] == "Done: 1 sub-task finished."

    opened = [await _ticket(client, board, title) for title in ("Fix merged", "Released", "Docs")]
    for child in opened:
        await _place(client, board, task, child)
        await briefs.heard(board, task)
    for child in opened:
        await _move(client, board, child, "done")
        await briefs.heard(board, child)
    assert await _stage(client, board, task) == "done"
    assert (await _task_row(client, board, task))["latest_update"] == (
        "Done: all 4 sub-tasks finished."
    )

    # A milestone it closed over opening again leaves the close standing, not its claim.
    await _move(client, board, opened[2], "in_progress")
    await briefs.heard(board, opened[2])
    assert await _stage(client, board, task) == "done"
    row = await _task_row(client, board, task)
    assert row["progress"] == {"done": 3, "total": 4, "state": "done"}
    assert row["latest_update"] == "Done with 3 of 4 sub-tasks finished."
    # Nothing changed since, so another pass writes nothing.
    assert await briefs.reconcile(board, task) is None

    # A final update someone writes on the task stands through its milestones' progress.
    final = await client.post(
        f"/v1/projects/{board}/tickets/{task}/comments",
        headers=AS_ALICE,
        json={
            "text": (
                "The export shipped to every workspace on Friday and the fix is merged. "
                "The docs are still open, so the help pages lag the release for now; "
                "they follow next week. The release notes and the dashboard show it live."
            ),
            "final": True,
        },
    )
    assert final.status_code == 200, final.text
    written = (await _task_row(client, board, task))["latest_update"]
    assert written != "Done with 3 of 4 sub-tasks finished."
    await _move(client, board, opened[1], "in_progress")
    await briefs.heard(board, opened[1])
    row = await _task_row(client, board, task)
    assert row["progress"]["done"] == 2
    assert row["latest_update"] == written


async def test_a_task_its_sub_tasks_closed_says_what_they_delivered(
    server: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that a task its sub-tasks closed reads what they delivered, in the list and its
    detail, not a count of them; a sub-task that only moved adds nothing."""
    from omnigent.planes.project_records import EventActor, TicketChange

    client, _provider, app = await server("factory")
    board = await _project(client, db_uri)
    _agent_board(db_uri, board)
    briefs = TaskBriefs(app.state.factory)
    task = await _ticket(client, board, "Write a poem", stage_id="in_progress")
    poem = await _ticket(client, board, "Draft it", stage_id="in_progress")
    moved = await _ticket(client, board, "Check it", stage_id="done")
    for child in (poem, moved):
        await _place(client, board, task, child)
    app.state.factory.tickets.edit_ticket(
        board,
        poem,
        actor=EventActor(user_id=ALICE),
        edit=lambda _p, _locked, _latest: TicketChange(
            stage_id="done",
            latest_update="Done: wrote the two-line poem.",
            payload={"changes": {"stage_id": "done"}},
        ),
    )
    await briefs.heard(board, task)

    assert await _stage(client, board, task) == "done"
    assert (await _task_row(client, board, task))["latest_update"] == "wrote the two-line poem"
    read = await client.get(f"/v1/projects/{board}/tickets/{task}", headers=AS_ALICE)
    assert read.json()["latest_update"] == "wrote the two-line poem"
    # Heard again, it stays as it is.
    await briefs.heard(board, task)
    assert (await _task_row(client, board, task))["latest_update"] == "wrote the two-line poem"
