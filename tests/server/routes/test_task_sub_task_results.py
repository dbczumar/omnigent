"""A finished sub-task's result, from its final update, is what its task says next."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from omnigent.factory.system_actors import TASK_PROGRESS_AGENT_ID
from omnigent.omni_agents.task_briefs import MARKER_KEY, SYSTEM_ACTOR_NAME, TaskBriefs
from omnigent.planes.project_records import EventActor
from tests.server.routes.test_factory_routes import (  # noqa: F401 -- shared fixture
    AS_ALICE,
    _from_agent,
    _project,
    server,
)
from tests.server.routes.test_task_sub_tasks import (
    _agent_board,
    _briefs,
    _patch,
    _row,
    _ticket,
)
from tests.server.test_project_access_provider import ALICE

pytestmark = pytest.mark.asyncio


async def _task_with(client: httpx.AsyncClient, board: str, *titles: str) -> tuple[str, ...]:
    task = await _ticket(client, board, "Turn off the export ramp")
    children = [await _ticket(client, board, title) for title in titles]
    for child in children:
        placed = await client.put(
            f"/v1/projects/{board}/tickets/{task}/children",
            headers=AS_ALICE,
            json={"child_ticket_id": child},
        )
        assert placed.status_code == 200, placed.text
    return (task, *children)


#: A sub-task's final update; its first sentence is what the task reports.
_MERGED = (
    "Done: The export is at 0% (merged at 11:43 AM). New exports stop using the old queue "
    "over the next hour, and exports already running there finish as they are. The merged "
    "change and the export dashboard show it."
)


async def _final(client: httpx.AsyncClient, board: str, ticket: str, text: str = _MERGED) -> None:
    posted = await client.post(
        f"/v1/projects/{board}/tickets/{ticket}/comments",
        headers=AS_ALICE,
        json={"text": text, "final": True},
    )
    assert posted.status_code == 200, posted.text


def _long(result: str) -> str:
    """A final update that opens with *result*, long enough to be posted."""
    return (
        f"{result}. Nothing else changed for the people using it, and the next step can "
        "start right away without waiting on anyone. The merged change and its passing checks "
        "show it, and the dashboard shows the same."
    )


async def _marker(client: httpx.AsyncClient, board: str, task: str) -> dict[str, Any]:
    """The task's newest brief marker."""
    events = (
        await client.get(f"/v1/projects/{board}/tickets/{task}/events", headers=AS_ALICE)
    ).json()["data"]
    return next(
        event["payload"][MARKER_KEY]
        for event in reversed(events)
        if isinstance(event["payload"].get(MARKER_KEY), dict)
    )


async def test_a_finished_sub_tasks_result_replaces_the_wait_it_ended(
    server: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that once a sub-task that waited on the person finishes, its task says what
    it delivered and what's next, and no longer waits on the person."""
    client, _provider, app = await server("factory")
    board = await _project(client, db_uri)
    _agent_board(db_uri, board)
    briefs = TaskBriefs(app.state.factory)
    task, ramp, _check = await _task_with(
        client, board, "Merge the ramp to 0%", "Check new exports skip the old queue"
    )
    await _patch(
        client,
        board,
        ramp,
        {"add_labels": [{"key": "needs-human", "value": "Merge the export change?"}]},
        headers=_from_agent(db_uri, ALICE),
    )
    await briefs.heard(board, ramp)
    row = await _row(client, board, task)
    assert row["needs_you"] is True
    assert row["latest_update"] == "Question on “Merge the ramp to 0%”: Merge the export change?"

    # The person merges it; the sub-task finishes with what it delivered.
    await _patch(client, board, ramp, {"remove_labels": ["needs-human"], "stage_id": "done"})
    await _final(client, board, ramp)
    await briefs.heard(board, ramp)
    row = await _row(client, board, task)
    assert row["needs_you"] is False
    assert row["progress"] == {"done": 1, "total": 2, "state": "in_progress"}
    assert row["latest_update"] == (
        "The export is at 0% (merged at 11:43 AM). Next: “Check new exports skip the old queue”."
    )
    # Said once: hearing the sub-task again writes nothing.
    assert await briefs.reconcile(board, task) is None
    # Earlier updates stay in the task's activity.
    assert await _briefs(client, board, task) == [
        "Question on “Merge the ramp to 0%”: Merge the export change?",
        "The export is at 0% (merged at 11:43 AM). Next: “Check new exports skip the old queue”.",
    ]


async def test_a_result_written_after_the_finish_still_reaches_the_task(
    server: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that a sub-task moved to Done before its final update gets the count first,
    then its result once the update is written."""
    client, _provider, app = await server("factory")
    board = await _project(client, db_uri)
    _agent_board(db_uri, board)
    briefs = TaskBriefs(app.state.factory)
    task, ramp, _check = await _task_with(client, board, "Merge the ramp", "Check sessions")
    await _patch(client, board, ramp, {"stage_id": "done"})
    await briefs.heard(board, ramp)
    assert (await _row(client, board, task))["latest_update"] == (
        "1 of 2 sub-tasks done. Next: “Check sessions”."
    )
    await _final(client, board, ramp)
    await briefs.heard(board, ramp)
    assert (await _row(client, board, task))["latest_update"] == (
        "The export is at 0% (merged at 11:43 AM). Next: “Check sessions”."
    )
    assert await briefs.reconcile(board, task) is None


async def test_a_brief_from_before_results_reports_only_a_sub_task_finished_since(
    server: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that a brief written before briefs listed reported sub-tasks repeats no old
    result, and still gives the result of the one that finished after it."""
    client, _provider, app = await server("factory")
    board = await _project(client, db_uri)
    _agent_board(db_uri, board)
    briefs = TaskBriefs(app.state.factory)
    task, old, ramp, _check = await _task_with(
        client, board, "Write the change", "Merge the ramp", "Check sessions"
    )
    await _patch(client, board, old, {"stage_id": "done"})
    await _final(client, board, old, _long("The change is written and reviewed"))
    factory = app.state.factory
    project = factory.project(board)
    text = "1 of 3 sub-tasks done. Next: “Merge the ramp”."
    factory.tickets.append_event(
        board,
        task,
        kind="execution",
        payload={
            "text": text,
            "system_actor": SYSTEM_ACTOR_NAME,
            MARKER_KEY: {
                "state": "in_progress",
                "done": 1,
                "total": 3,
                "question": None,
                "counted": sorted((old, ramp, _check)),
            },
        },
        actor=EventActor(user_id=project.user_id, agent_id=TASK_PROGRESS_AGENT_ID),
        latest_update=text,
    )
    assert await briefs.reconcile(board, task) is None

    await _patch(client, board, ramp, {"stage_id": "done"})
    await _final(client, board, ramp)
    await briefs.heard(board, ramp)
    assert (await _row(client, board, task))["latest_update"] == (
        "The export is at 0% (merged at 11:43 AM). Next: “Check sessions”."
    )
    # The earlier sub-task counts as reported, so its result is never given late.
    assert (await _marker(client, board, task))["reported"] == sorted((old, ramp))


async def test_a_reopened_sub_task_reports_its_new_result_when_it_finishes_again(
    server: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that a sub-task reopened after its result was given reports its new final
    update when it finishes again, and never its old one."""
    client, _provider, app = await server("factory")
    board = await _project(client, db_uri)
    _agent_board(db_uri, board)
    briefs = TaskBriefs(app.state.factory)
    task, ramp, _check = await _task_with(client, board, "Merge the ramp", "Check sessions")
    await _patch(client, board, ramp, {"stage_id": "done"})
    await _final(client, board, ramp)
    await briefs.heard(board, ramp)
    assert (await _marker(client, board, task))["reported"] == [ramp]

    await _patch(client, board, ramp, {"stage_id": "in_progress"})
    await briefs.heard(board, ramp)
    assert (await _row(client, board, task))["latest_update"] == (
        "0 of 2 sub-tasks done. Next: “Merge the ramp”."
    )
    assert (await _marker(client, board, task))["reported"] == []

    # Done again before its new final update: the old one, from before the reopen, isn't
    # its result.
    await _patch(client, board, ramp, {"stage_id": "done"})
    await briefs.heard(board, ramp)
    assert (await _row(client, board, task))["latest_update"] == (
        "1 of 2 sub-tasks done. Next: “Check sessions”."
    )
    await _final(client, board, ramp, _long("The ramp is back at 0% after the rollback"))
    await briefs.heard(board, ramp)
    assert (await _row(client, board, task))["latest_update"] == (
        "The ramp is back at 0% after the rollback. Next: “Check sessions”."
    )
    assert await briefs.reconcile(board, task) is None


async def test_a_sub_task_reopened_with_no_brief_between_keeps_its_result_given(
    server: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that a task reopened by a new sub-task gives the new one's result and not
    again those its close gave."""
    client, _provider, app = await server("factory")
    board = await _project(client, db_uri)
    _agent_board(db_uri, board)
    briefs = TaskBriefs(app.state.factory)
    task, ramp = await _task_with(client, board, "Merge the ramp")
    await _patch(client, board, ramp, {"stage_id": "done"})
    await _final(client, board, ramp)
    assert await briefs.reconcile(board, task) == "closed"
    assert (await _marker(client, board, task))["reported"] == [ramp]

    check = await _ticket(client, board, "Check sessions")
    placed = await client.put(
        f"/v1/projects/{board}/tickets/{task}/children",
        headers=AS_ALICE,
        json={"child_ticket_id": check},
    )
    assert placed.status_code == 200, placed.text
    assert await briefs.reconcile(board, task) == "reopened"
    assert (await _marker(client, board, task))["reported"] == [ramp]
    # Nothing new finished: the brief counts, and no result repeats.
    assert await briefs.reconcile(board, task) == "brief"
    assert (await _row(client, board, task))["latest_update"] == (
        "1 of 2 sub-tasks done. Next: “Check sessions”."
    )
    assert await briefs.reconcile(board, task) is None


@pytest.mark.parametrize(
    ("final", "result"),
    [
        (_MERGED, "The export is at 0% (merged at 11:43 AM)"),
        (
            "## Summary\n\nThe flag is off for new exports, e.g. those from the API. More later.",
            "The flag is off for new exports, e.g. those from the API",
        ),
        ("**Result**\n- Merged the U.S. change. Checked it.\n- Ran it", "Merged the U.S. change"),
        ("x" * 400, "x" * 299 + "…"),
    ],
    ids=["plain", "heading", "list", "long"],
)
async def test_a_result_is_its_final_updates_first_sentence(final: str, result: str) -> None:
    """Guards that a result skips headings, keeps abbreviations whole and is clipped."""
    from omnigent.omni_agents.task_briefs import _first_sentence

    assert _first_sentence(final) == result
