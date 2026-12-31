"""A task on an agent's board is a ticket whose ordered children are its sub-tasks."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from omnigent.omni_agents import OMNI_AGENT_CONFIG_KEY
from omnigent.omni_agents.task_briefs import TaskBriefs
from omnigent.server.auth import LEVEL_EDIT, LEVEL_READ
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.server.routes.test_factory_routes import (  # noqa: F401 -- shared fixture
    AS_ALICE,
    AS_BOB,
    _from_agent,
    _project,
    _share,
    server,
)
from tests.server.test_project_access_provider import ALICE

pytestmark = pytest.mark.asyncio


def _agent_board(db_uri: str, project_id: str, *, created_by: str | None = None) -> None:
    store = SqlAlchemyProjectStore(db_uri)
    project = store.get(project_id, user_id=ALICE)
    assert project is not None
    block: dict[str, Any] = {"v": 1, "instructions": "", "builtin": None}
    if created_by is not None:
        block["created_by"] = created_by
    assert (
        store.update(
            project_id, user_id=ALICE, config={**project.config, OMNI_AGENT_CONFIG_KEY: block}
        )
        is not None
    )


async def _ticket(client: httpx.AsyncClient, project_id: str, title: str) -> str:
    created = await client.post(
        f"/v1/projects/{project_id}/tickets", headers=AS_ALICE, json={"title": title}
    )
    assert created.status_code == 200, created.text
    return created.json()["id"]


async def _patch(
    client: httpx.AsyncClient,
    project_id: str,
    ticket_id: str,
    body: dict[str, Any],
    headers: dict[str, str] = AS_ALICE,
) -> None:
    written = await client.patch(
        f"/v1/projects/{project_id}/tickets/{ticket_id}", headers=headers, json=body
    )
    assert written.status_code == 200, written.text


async def _row(client: httpx.AsyncClient, board: str, task: str) -> dict[str, Any]:
    listed = await client.get(
        "/v1/factory/tasks", params={"show": "all", "project": board}, headers=AS_ALICE
    )
    assert listed.status_code == 200, listed.text
    rows = {row["id"]: row for row in listed.json()["data"]}
    return rows[task] | {"listed": set(rows)}


async def _ticket_view(client: httpx.AsyncClient, project_id: str, ticket_id: str) -> Any:
    return (
        await client.get(f"/v1/projects/{project_id}/tickets/{ticket_id}", headers=AS_ALICE)
    ).json()


async def _briefs(client: httpx.AsyncClient, project_id: str, ticket_id: str) -> list[str]:
    events = (
        await client.get(f"/v1/projects/{project_id}/tickets/{ticket_id}/events", headers=AS_ALICE)
    ).json()["data"]
    return [
        event["payload"]["text"]
        for event in events
        if event["kind"] == "execution" and "task_progress" in event["payload"]
    ]


async def test_a_task_with_three_sub_tasks_on_two_boards_tracks_and_closes(
    server: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that a task reads 1/3, then waiting on you when a sub-task asks, and closes
    when its last sub-task is done, with one brief per change and none for quiet writes."""
    client, _provider, app = await server("factory")
    admin = await _project(client, db_uri)
    internal = await _project(client, db_uri)
    _agent_board(db_uri, admin)
    _agent_board(db_uri, internal, created_by=admin)
    _share(db_uri, internal, LEVEL_EDIT)
    briefs = TaskBriefs(app.state.factory)
    task = await _ticket(client, admin, "Launch the export")
    first = await _ticket(client, admin, "Fix merged")
    second = await _ticket(client, internal, "Released")
    last = await _ticket(client, admin, "Outcome confirmed")
    for project_id, child in ((admin, first), (internal, second), (admin, last)):
        placed = await client.put(
            f"/v1/projects/{admin}/tickets/{task}/children",
            headers=AS_ALICE,
            json={"child_ticket_id": child, "child_project_id": project_id},
        )
        assert placed.status_code == 200, placed.text

    await _patch(client, admin, first, {"stage_id": "done"})
    assert await briefs.reconcile(admin, task) == "brief"
    row = await _row(client, admin, task)
    assert row["progress"] == {"done": 1, "total": 3, "state": "in_progress"}
    # Sub-tasks show in their task, not as tasks of their own.
    assert row["listed"] == {task}
    assert row["latest_update"] == "1 of 3 sub-tasks done. Next: “Released”."
    # Nothing changed, so a second pass writes nothing.
    assert await briefs.reconcile(admin, task) is None
    # A label edit after the progress says nothing about the work; the progress stays.
    await _patch(client, admin, task, {"add_labels": [{"key": "area", "value": "export"}]})
    assert (await _row(client, admin, task))["latest_update"] == (
        "1 of 3 sub-tasks done. Next: “Released”."
    )
    # A person's comment is news, even one that reads like the board's own line.
    await _patch(client, admin, task, {"comment": "Priority: P0, a customer is waiting"})
    assert (await _row(client, admin, task))["latest_update"] == (
        "Priority: P0, a customer is waiting"
    )

    await _patch(
        client,
        internal,
        second,
        {"add_labels": [{"key": "needs-human", "value": "Ship on Friday?"}]},
        headers=AS_BOB,
    )
    await briefs.heard(internal, second)
    row = await _row(client, admin, task)
    assert row["progress"] == {"done": 1, "total": 3, "state": "waiting"}
    assert row["needs_you"] is True
    assert row["waiting_on"]["ticket_id"] == second
    assert row["waiting_on"]["ask"]["question"] == "Ship on Friday?"
    assert row["latest_update"] == "Question on “Released”: Ship on Friday?"
    read = await client.get(f"/v1/projects/{admin}/tickets/{task}/sub-tasks", headers=AS_ALICE)
    assert read.status_code == 200, read.text
    sub_tasks = read.json()["data"]
    assert [entry["status"] for entry in sub_tasks] == ["done", "waiting", "not_started"]
    assert sub_tasks[1]["needs_you"] is True and sub_tasks[1]["editable"] is True

    await _patch(client, internal, second, {"remove_labels": ["needs-human"], "stage_id": "done"})
    await briefs.heard(internal, second)
    assert (await _row(client, admin, task))["progress"]["done"] == 2
    await _patch(client, admin, last, {"stage_id": "done"})
    await briefs.heard(admin, last)
    closed = await _ticket_view(client, admin, task)
    assert closed["stage_id"] == "done"
    assert closed["latest_update"] == "Done: all 3 sub-tasks finished."
    # The close is a write too; hearing it adds nothing to a closed task.
    await briefs.heard(admin, task)
    assert await _briefs(client, admin, task) == [
        "1 of 3 sub-tasks done. Next: “Released”.",
        "Question on “Released”: Ship on Friday?",
        "2 of 3 sub-tasks done. Next: “Outcome confirmed”.",
    ]


async def test_people_edit_sub_tasks_from_the_task_without_board_access(
    server: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that an Editor of the task adds, renames, reorders and drops sub-tasks,
    including one on the agent's internal board they can't open, and that each change
    leaves one line on the task."""
    client, _provider, _app = await server("factory")
    admin = await _project(client, db_uri)
    internal = await _project(client, db_uri)
    elsewhere = await _project(client, db_uri)
    _agent_board(db_uri, admin)
    _agent_board(db_uri, internal, created_by=admin)
    task = await _ticket(client, admin, "Move the docs")
    working = await _ticket(client, internal, "Port the pages")
    foreign = await _ticket(client, elsewhere, "Someone else's step")
    for project_id, child in ((internal, working), (elsewhere, foreign)):
        placed = await client.put(
            f"/v1/projects/{admin}/tickets/{task}/children",
            headers=AS_ALICE,
            json={"child_ticket_id": child, "child_project_id": project_id},
        )
        assert placed.status_code == 200, placed.text
    await _patch(client, internal, working, {"stage_id": "in_progress"})
    path = f"/v1/projects/{admin}/tickets/{task}/sub-tasks"

    _share(db_uri, admin, LEVEL_READ)
    refused = await client.post(path, headers=AS_BOB, json={"title": "Nope"})
    assert refused.status_code == 403, refused.text
    _share(db_uri, admin, LEVEL_EDIT)

    added = await client.post(
        path,
        headers=AS_BOB,
        json={"title": "Outcome confirmed", "target_date": "2027-02-01"},
    )
    assert added.status_code == 200, added.text
    rows = added.json()["data"]
    # Another agent's board Bob can't read shows only its status.
    assert [row["title"] for row in rows] == ["Port the pages", None, "Outcome confirmed"]
    assert [row["hidden"] for row in rows] == [False, True, False]
    assert rows[1]["status"] == "not_started" and rows[1]["question"] is None
    assert rows[2]["target_date"] == "2027-02-01" and rows[2]["project_id"] == admin
    new = rows[2]["ticket_id"]
    assert task in (await _ticket_view(client, admin, new))["related_ids"]

    # Bob can't open the internal board, but renames its sub-task through the task, and
    # the in-progress sub-task hears about it.
    assert (
        await client.get(f"/v1/projects/{internal}/tickets/{working}", headers=AS_BOB)
    ).status_code == 404
    renamed = await client.patch(
        path,
        headers=AS_BOB,
        json={
            "child_ticket_id": working,
            "child_project_id": internal,
            "title": "Port every page",
        },
    )
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["data"][0]["title"] == "Port every page"
    events = (
        await client.get(f"/v1/projects/{internal}/tickets/{working}/events", headers=AS_ALICE)
    ).json()["data"]
    assert any(
        event["kind"] == "comment" and "renamed this sub-task" in event["payload"]["text"]
        for event in events
    )
    # A sub-task on a board that isn't the agent's own is changed by asking the agent.
    refused = await client.patch(
        path,
        headers=AS_BOB,
        json={"child_ticket_id": foreign, "child_project_id": elsewhere, "title": "Mine now"},
    )
    assert refused.status_code == 403, refused.text

    moved = await client.post(
        path + "/move",
        headers=AS_BOB,
        json={"child_ticket_id": new, "position": 0},
    )
    assert moved.status_code == 200, moved.text
    assert moved.json()["data"][0]["ticket_id"] == new

    missing_reason = await client.post(
        path + "/drop", headers=AS_BOB, json={"child_ticket_id": working, "reason": ""}
    )
    assert missing_reason.status_code == 422, missing_reason.text
    dropped = await client.post(
        path + "/drop",
        headers=AS_BOB,
        json={
            "child_ticket_id": working,
            "child_project_id": internal,
            "reason": "The old pages are going away.",
        },
    )
    assert dropped.status_code == 200, dropped.text
    body = dropped.json()
    status = {row["ticket_id"]: row for row in body["data"]}
    assert status[working]["status"] == "dropped"
    assert status[working]["dropped_by"] is not None
    # Dropped work is kept but no longer counts.
    assert body["progress"]["total"] == 2
    # The agent's board has no Dropped stage, and its tickets always keep an agent assignee.
    kept = await _ticket_view(client, internal, working)
    assignees = [label["value"] for label in kept["labels"] if label["key"] == "assignee"]
    assert assignees == ["Lead"]

    timeline = (
        await client.get(f"/v1/projects/{admin}/tickets/{task}/events", headers=AS_ALICE)
    ).json()["data"]
    sub_task_lines = [
        event["payload"]["changes"].get("sub_task", {}).get("action")
        or event["payload"]["changes"].get("children", {}).get("action")
        for event in timeline
        if event["kind"] == "updated" and isinstance(event["payload"].get("changes"), dict)
    ]
    assert [line for line in sub_task_lines if line] == [
        "added",
        "added",
        "added",
        "renamed",
        "moved",
        "dropped",
    ]

    # An agent session can't use the person-only edits.
    as_agent = await client.post(path, headers=_from_agent(db_uri, ALICE), json={"title": "x"})
    assert as_agent.status_code == 403, as_agent.text


async def test_a_task_closes_only_when_every_sub_task_is_done_and_stays_reopened(
    server: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that moving a done sub-task last doesn't close its task, that renaming a
    sub-task with an open question doesn't answer it, that a sub-task someone filed
    keeps its task in their own list, and that a task a person reopens stays open."""
    client, _provider, app = await server("factory")
    admin = await _project(client, db_uri)
    _agent_board(db_uri, admin)
    _share(db_uri, admin, LEVEL_EDIT)
    briefs = TaskBriefs(app.state.factory)
    task = await _ticket(client, admin, "Launch the export")
    first = await _ticket(client, admin, "Fix merged")
    filed = await client.post(
        f"/v1/projects/{admin}/tickets", headers=AS_BOB, json={"title": "Outcome confirmed"}
    )
    assert filed.status_code == 200, filed.text
    last = filed.json()["id"]
    for child in (first, last):
        placed = await client.put(
            f"/v1/projects/{admin}/tickets/{task}/children",
            headers=AS_ALICE,
            json={"child_ticket_id": child},
        )
        assert placed.status_code == 200, placed.text
    path = f"/v1/projects/{admin}/tickets/{task}/sub-tasks"

    # Bob filed a sub-task, not the task, and still sees the task in his own list.
    mine = await client.get(
        "/v1/factory/tasks", params={"show": "mine", "project": admin}, headers=AS_BOB
    )
    assert [row["id"] for row in mine.json()["data"]] == [task]

    await _patch(client, admin, first, {"stage_id": "done"})
    moved = await client.post(
        f"{path}/move", headers=AS_ALICE, json={"child_ticket_id": first, "position": 1}
    )
    assert moved.status_code == 200, moved.text
    assert moved.json()["progress"] == {"done": 1, "total": 2, "state": "in_progress"}
    await briefs.heard(admin, task)
    assert (await _ticket_view(client, admin, task))["stage_id"] != "done"

    await _patch(
        client,
        admin,
        last,
        {"add_labels": [{"key": "needs-human", "value": "Ship on Friday?"}]},
        headers=AS_BOB,
    )
    renamed = await client.patch(
        path, headers=AS_ALICE, json={"child_ticket_id": last, "title": "Outcome checked"}
    )
    assert renamed.status_code == 200, renamed.text
    assert [row["status"] for row in renamed.json()["data"]] == ["waiting", "done"]

    await _patch(client, admin, last, {"remove_labels": ["needs-human"], "stage_id": "done"})
    await briefs.heard(admin, last)
    assert (await _ticket_view(client, admin, task))["stage_id"] == "done"
    await _patch(client, admin, task, {"stage_id": "in_progress"})
    await briefs.heard(admin, task)
    assert (await _ticket_view(client, admin, task))["stage_id"] == "in_progress"


async def test_dropping_a_sub_task_on_an_ordinary_board_unassigns_it(
    server: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that a board outside the agent rules still unassigns a dropped sub-task
    when it has no Dropped stage, so no worker carries on."""
    client, _provider, _app = await server("factory")
    board = await _project(client, db_uri)
    # Only Done ends a ticket here; the default stages also have a Canceled end stage.
    only_done = await client.put(
        f"/v1/projects/{board}/factory/stages",
        headers=AS_ALICE,
        json={"stages": [{"id": "open", "name": "Open"}, {"id": "done", "name": "Done"}]},
    )
    assert only_done.status_code == 200, only_done.text
    kept = await _drop_a_step(client, board)
    assert kept["stage_id"] == "open"
    assert not any(label["key"] == "assignee" for label in kept["labels"])
    assert any(label["key"] == "dropped-by" for label in kept["labels"])


async def test_dropping_a_sub_task_on_a_default_board_cancels_it(
    server: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """The default stages end in Canceled too, so a dropped sub-task finishes there."""
    client, _provider, _app = await server("factory")
    board = await _project(client, db_uri)
    kept = await _drop_a_step(client, board)
    assert kept["stage_id"] == "canceled"
    assert any(label["key"] == "dropped-by" for label in kept["labels"])


async def _drop_a_step(client: Any, board: str) -> dict[str, Any]:
    task = await _ticket(client, board, "Tidy the wiki")
    step = await _ticket(client, board, "Archive old pages")
    await _patch(client, board, step, {"add_labels": [{"key": "assignee", "value": ALICE}]})
    placed = await client.put(
        f"/v1/projects/{board}/tickets/{task}/children",
        headers=AS_ALICE,
        json={"child_ticket_id": step, "child_project_id": board},
    )
    assert placed.status_code == 200, placed.text
    dropped = await client.post(
        f"/v1/projects/{board}/tickets/{task}/sub-tasks/drop",
        headers=AS_ALICE,
        json={"child_ticket_id": step, "reason": "Nobody reads them."},
    )
    assert dropped.status_code == 200, dropped.text
    return await _ticket_view(client, board, step)


async def _child(client: Any, board: str, task: str, title: str) -> str:
    child = await _ticket(client, board, title)
    placed = await client.put(
        f"/v1/projects/{board}/tickets/{task}/children",
        headers=AS_ALICE,
        json={"child_ticket_id": child, "child_project_id": board},
    )
    assert placed.status_code == 200, placed.text
    return child


async def test_cancelling_a_task_cancels_its_open_sub_tasks_with_it(
    server: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that a cancelled task leaves no open sub-tasks: unstarted and running ones
    end Canceled, labeled with the task, a done one stays done, and one line names them."""
    client, _provider, _app = await server("factory")
    board = await _project(client, db_uri)
    _agent_board(db_uri, board)
    task = await _ticket(client, board, "Pick a demo color")
    unstarted = await _child(client, board, task, "Step one")
    running = await _child(client, board, task, "Step two")
    finished = await _child(client, board, task, "Step zero")
    await _patch(client, board, running, {"stage_id": "in_progress"})
    await _patch(client, board, finished, {"stage_id": "done"})

    await _patch(client, board, task, {"stage_id": "canceled"})

    for child in (unstarted, running):
        view = await _ticket_view(client, board, child)
        assert view["stage_id"] == "canceled"
        assert {"key": "cancelled-with", "value": task} in [
            {"key": label["key"], "value": label["value"]} for label in view["labels"]
        ]
    assert (await _ticket_view(client, board, finished))["stage_id"] == "done"
    events = (
        await client.get(f"/v1/projects/{board}/tickets/{task}/events", headers=AS_ALICE)
    ).json()["data"]
    notes = [
        event["payload"]["changes"]["sub_task"]
        for event in events
        if event["kind"] == "updated" and "sub_task" in event["payload"].get("changes", {})
    ]
    numbers = [
        f"T-{(await _ticket_view(client, board, child))['number']}"
        for child in (unstarted, running)
    ]
    assert notes == [{"action": "cancelled", "references": numbers}]


async def _hand_off(client: Any, board: str, task: str, other: str, title: str) -> str:
    child = await _ticket(client, other, title)
    placed = await client.put(
        f"/v1/projects/{board}/tickets/{task}/children",
        headers=AS_ALICE,
        json={"child_ticket_id": child, "child_project_id": other},
    )
    assert placed.status_code == 200, placed.text
    return child


async def test_cancelling_a_task_cancels_what_it_handed_to_another_of_the_owners_agents(
    server: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """A hand-off on an agent the task's agent didn't make has nobody else to close it,
    so it ends with the task and comes back when the task is reopened."""
    client, _provider, _app = await server("factory")
    board = await _project(client, db_uri)
    helper = await _project(client, db_uri)
    _agent_board(db_uri, board)
    _agent_board(db_uri, helper)
    task = await _ticket(client, board, "Fix the flaky export test")
    handed = await _hand_off(client, board, task, helper, "Fix the export test (for T-1)")

    await _patch(client, board, task, {"stage_id": "canceled"})

    view = await _ticket_view(client, helper, handed)
    assert view["stage_id"] == "canceled"
    assert {"key": "cancelled-with", "value": task} in [
        {"key": label["key"], "value": label["value"]} for label in view["labels"]
    ]

    await _patch(client, board, task, {"stage_id": "in_progress"})

    restored = await _ticket_view(client, helper, handed)
    assert restored["stage_id"] == "open"
    assert "cancelled-with" not in [label["key"] for label in restored["labels"]]


async def test_a_hand_off_stays_open_when_the_canceller_cant_edit_its_board(
    server: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Someone with Editor on the task's agent only gets no write on the owner's other agents."""
    client, _provider, _app = await server("factory")
    board = await _project(client, db_uri)
    helper = await _project(client, db_uri)
    _agent_board(db_uri, board)
    _agent_board(db_uri, helper)
    _share(db_uri, board, LEVEL_EDIT)
    task = await _ticket(client, board, "Fix the flaky export test")
    handed = await _hand_off(client, board, task, helper, "Fix the export test (for T-1)")

    await _patch(client, board, task, {"stage_id": "canceled"}, headers=AS_BOB)

    assert (await _ticket_view(client, board, task))["stage_id"] == "canceled"
    assert (await _ticket_view(client, helper, handed))["stage_id"] == "open"


async def test_cancelling_a_ticket_on_an_ordinary_board_leaves_its_children(
    server: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Only an agent's tasks cascade; a team board's child tickets are its own to move."""
    client, _provider, _app = await server("factory")
    board = await _project(client, db_uri)
    task = await _ticket(client, board, "Tidy the wiki")
    child = await _child(client, board, task, "Archive old pages")

    await _patch(client, board, task, {"stage_id": "canceled"})

    assert (await _ticket_view(client, board, child))["stage_id"] != "canceled"


async def test_reopening_a_cancelled_task_brings_back_the_sub_tasks_cancelled_with_it(
    server: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """With only its done sub-task left open, a reopened task would read as finished."""
    client, _provider, _app = await server("factory")
    board = await _project(client, db_uri)
    _agent_board(db_uri, board)
    task = await _ticket(client, board, "Pick a demo color")
    unstarted = await _child(client, board, task, "Step one")
    finished = await _child(client, board, task, "Step zero")
    await _patch(client, board, finished, {"stage_id": "done"})
    await _patch(client, board, task, {"stage_id": "canceled"})

    await _patch(client, board, task, {"stage_id": "in_progress"})

    restored = await _ticket_view(client, board, unstarted)
    assert restored["stage_id"] == "open"
    assert "cancelled-with" not in [label["key"] for label in restored["labels"]]
    assert (await _ticket_view(client, board, finished))["stage_id"] == "done"
    assert (await _ticket_view(client, board, task))["stage_id"] == "in_progress"


async def test_a_task_is_cancelled_even_when_its_sub_tasks_cant_be(
    server: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnigent.factory import sub_tasks

    def fail(*_args: object) -> None:
        raise RuntimeError("board unavailable")

    monkeypatch.setattr(sub_tasks, "cancel_open_sub_tasks", fail)
    client, _provider, _app = await server("factory")
    board = await _project(client, db_uri)
    _agent_board(db_uri, board)
    task = await _ticket(client, board, "Pick a demo color")
    await _child(client, board, task, "Step one")

    await _patch(client, board, task, {"stage_id": "canceled"})

    assert (await _ticket_view(client, board, task))["stage_id"] == "canceled"


async def test_a_cancelled_task_moved_on_to_done_keeps_its_sub_tasks_closed(
    server: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Only reopening brings sub-tasks back: a finished task mustn't start them again."""
    client, _provider, _app = await server("factory")
    board = await _project(client, db_uri)
    _agent_board(db_uri, board)
    task = await _ticket(client, board, "Pick a demo color")
    step = await _child(client, board, task, "Step one")
    await _patch(client, board, task, {"stage_id": "canceled"})

    await _patch(client, board, task, {"stage_id": "done"})

    assert (await _ticket_view(client, board, step))["stage_id"] == "canceled"


async def test_a_task_lists_every_waiting_sub_task_in_its_own_order(
    server: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that two open sub-task questions both reach the task row, in the task's
    order, so the list can show each in a stable place."""
    client, _provider, _app = await server("factory")
    board = await _project(client, db_uri)
    _agent_board(db_uri, board)
    _share(db_uri, board, LEVEL_EDIT)
    task = await _ticket(client, board, "Tidy the chat")
    first = await _ticket(client, board, "Pick the code colours")
    second = await _ticket(client, board, "Sign off the project")
    for child in (first, second):
        placed = await client.put(
            f"/v1/projects/{board}/tickets/{task}/children",
            headers=AS_ALICE,
            json={"child_ticket_id": child, "child_project_id": board},
        )
        assert placed.status_code == 200, placed.text
    # The later sub-task asks first; the order still follows the task's.
    await _patch(
        client,
        board,
        second,
        {"add_labels": [{"key": "needs-human", "value": "Approve the project?"}]},
        headers=AS_BOB,
    )
    await _patch(
        client,
        board,
        first,
        {"add_labels": [{"key": "needs-human", "value": "Which code colours?"}]},
        headers=AS_BOB,
    )
    for _ in range(3):
        row = await _row(client, board, task)
        assert row["needs_you"] is True
        assert [entry["ticket_id"] for entry in row["waiting_on_all"]] == [first, second]
        assert [entry["ask"]["question"] for entry in row["waiting_on_all"]] == [
            "Which code colours?",
            "Approve the project?",
        ]
        assert row["waiting_on"] == row["waiting_on_all"][0]


async def test_the_old_sub_task_path_still_answers_for_one_release(
    server: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that a tab loaded before the rename still reads and edits a task's
    sub-tasks through the old path, with the same answer the new path gives."""
    from omnigent.factory.ticket_routes import OLD_SUB_TASKS_PATH

    client, _provider, _app = await server("factory")
    admin = await _project(client, db_uri)
    _agent_board(db_uri, admin)
    task = await _ticket(client, admin, "Move the docs")
    base = f"/v1/projects/{admin}/tickets/{task}"
    old, new = base + OLD_SUB_TASKS_PATH, base + "/sub-tasks"

    for title in ("Draft", "Ship"):
        added = await client.post(old, headers=AS_ALICE, json={"title": title})
        assert added.status_code == 200, added.text
    read_old = await client.get(old, headers=AS_ALICE)
    read_new = await client.get(new, headers=AS_ALICE)
    assert read_old.status_code == read_new.status_code == 200, read_old.text
    assert read_old.json() == read_new.json()
    rows = read_new.json()["data"]
    assert [row["title"] for row in rows] == ["Draft", "Ship"]

    target = {"child_ticket_id": rows[1]["ticket_id"], "child_project_id": rows[1]["project_id"]}
    moved = await client.post(old + "/move", headers=AS_ALICE, json={**target, "position": 0})
    assert moved.status_code == 200, moved.text
    assert [row["title"] for row in moved.json()["data"]] == ["Ship", "Draft"]
    dropped = await client.post(
        old + "/drop", headers=AS_ALICE, json={**target, "reason": "Not needed"}
    )
    assert dropped.status_code == 200, dropped.text
    assert next(row for row in dropped.json()["data"] if row["title"] == "Ship")["status"] == (
        "dropped"
    )


async def test_a_task_row_says_whether_its_own_ask_is_the_viewers(
    server: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that a viewer waited on only through a sub-task isn't told the task's own
    question is theirs: the row carries that ask whoever answers it."""
    client, _provider, _app = await server("factory")
    board = await _project(client, db_uri)
    _agent_board(db_uri, board)
    _share(db_uri, board, LEVEL_EDIT)
    task = await _ticket(client, board, "Tidy the chat")
    created = await client.post(
        f"/v1/projects/{board}/tickets", headers=AS_BOB, json={"title": "Pick the code colours"}
    )
    assert created.status_code == 200, created.text
    step = created.json()["id"]
    placed = await client.put(
        f"/v1/projects/{board}/tickets/{task}/children",
        headers=AS_ALICE,
        json={"child_ticket_id": step, "child_project_id": board},
    )
    assert placed.status_code == 200, placed.text
    # Bob asks the task's requester (Alice); Alice asks the sub-task's requester (Bob).
    await _patch(
        client,
        board,
        task,
        {"add_labels": [{"key": "needs-human", "value": "Which repo?"}]},
        headers=AS_BOB,
    )
    await _patch(
        client,
        board,
        step,
        {"add_labels": [{"key": "needs-human", "value": "Which code colours?"}]},
        headers=AS_ALICE,
    )

    listed = await client.get(
        "/v1/factory/tasks", params={"show": "all", "project": board}, headers=AS_BOB
    )
    assert listed.status_code == 200, listed.text
    bobs = {row["id"]: row for row in listed.json()["data"]}[task]
    assert bobs["ask"]["question"] == "Which repo?"
    assert bobs["needs_you"] is True
    assert bobs["ask_needs_you"] is False
    assert [entry["ticket_id"] for entry in bobs["waiting_on_all"]] == [step]

    alices = await _row(client, board, task)
    assert alices["ask_needs_you"] is True


async def test_a_closed_task_no_longer_waits_on_its_finished_sub_task(
    server: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client, _provider, app = await server("factory")
    board = await _project(client, db_uri)
    _agent_board(db_uri, board)
    briefs = TaskBriefs(app.state.factory)
    task = await _ticket(client, board, "List three primary colors")
    child = await _ticket(client, board, "Find the colors")
    placed = await client.put(
        f"/v1/projects/{board}/tickets/{task}/children",
        headers=AS_ALICE,
        json={"child_ticket_id": child},
    )
    assert placed.status_code == 200, placed.text
    number = (await _ticket_view(client, board, child))["number"]
    await _patch(
        client, board, task, {"add_labels": [{"key": "waiting", "value": f"on T-{number}"}]}
    )

    # The sub-task's finish closes the task, and the task waits on nothing once closed.
    await _patch(client, board, child, {"stage_id": "done"})
    await briefs.heard(board, child)
    closed = await _ticket_view(client, board, task)
    assert closed["stage_id"] == "done"
    assert "waiting" not in [label["key"] for label in closed["labels"]], closed["labels"]

    # Moved to Done by hand while it waits, the wait goes with the move.
    other = await _ticket(client, board, "Report them")
    waiting_on = (await _ticket_view(client, board, other))["number"]
    held = await _ticket(client, board, "Ship the report")
    await _patch(
        client, board, held, {"add_labels": [{"key": "waiting", "value": f"on T-{waiting_on}"}]}
    )
    await _patch(client, board, held, {"stage_id": "done"})
    moved = await _ticket_view(client, board, held)
    assert "waiting" not in [label["key"] for label in moved["labels"]], moved["labels"]
