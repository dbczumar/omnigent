"""Scripted-session E2E: a specialist's finished request reports back to the task it came from.

Not the real-model check: a real server, no LLM, each session calling the Factory tool
gateway the way its tool bridge does (as the reusable-specialist e2e runs). A builder's
back office files a request on a performance specialist. The specialist's worker finishes
it with a final update and a PR. Without anyone asking, the builder's task then carries the
specialist's outcome, its result and the PR link, fenced as the specialist's words.

Run::

    .venv/bin/python -m pytest tests/e2e/test_omni_filed_request_result_e2e.py -v
"""

from __future__ import annotations

import json
import time
from typing import Any

from omnigent.factory.identity_store import BACK_OFFICE_IDENTITY_UUID
from omnigent.omni_agents.filed_reports import FILED_REPORT_ACTOR_NAME
from omnigent.omni_agents.task_outcomes import TASK_OUTCOME_EVENT_TYPE
from tests.e2e.test_omni_agent_back_office_e2e import _bound, _coordinator, _worker
from tests.e2e.test_omni_agent_mandate_history_e2e import (
    Server,
    _session_in,
    server,  # noqa: F401
)
from tests.e2e.test_omni_agent_roles_e2e import _tool
from tests.e2e.test_omni_reusable_specialist_e2e import _agent, _run_managed

SPECIALIST = "Startup performance"
RESULT = (
    "Startup was slow because it read the whole folder before showing the first prompt. "
    "Of the 10 seconds, reading the folder took 7.9, warming up the model 1.4 and drawing "
    "the page 0.7. With the fix, nine in ten startups should take under 2.6 seconds."
)
#: Longer than a sub-task's clipped brief, so only the whole result carries its end.
LONG_RESULT = (
    f"{RESULT} The folder is now read in the background after the first prompt shows, "
    "and the model warms up while the page draws instead of before it. Measured over "
    "forty cold starts on a slow disk, the median dropped from 9.8 to 2.1 seconds and "
    "the slowest from 14.2 to 3.4. The one remaining cost is the settings file, which "
    "is still read first; it averages 0.3 seconds and is left for now."
)
PR_URL = "https://github.com/example/omnigent/pull/123"
PROGRESS = "I'm working on the startup explanation now."
#: The requesting agent's own final update, written after the server's copy of the result.
REWRITE = (
    "Startup is slow because it reads the whole folder before the first prompt: 7.9 of "
    "its 10 seconds. The startup specialist's fix should bring nine in ten startups under "
    "2.6 seconds, and it's ready for review."
)
#: How long the requesting task may take to hear the specialist's result.
REPORT_SECONDS = 60


def _json(text: str) -> Any:
    return json.loads(text)


def _events(served: Server, board_id: str, task_id: str) -> list[dict[str, Any]]:
    """The task's activity, read as its owner: a closed task's worker can't read it."""
    response = served.http.get(
        f"/v1/projects/{board_id}/tickets/{task_id}/events", params={"limit": 100}
    )
    assert response.status_code == 200, response.text
    return list(response.json()["data"])


def _outcome_lines(served: Server, chat: dict[str, str], task_id: str) -> list[dict[str, Any]]:
    """The task's outcome lines in *chat*, oldest first."""
    session_id = chat["X-Omnigent-Session-Id"]
    response = served.http.get(f"/v1/sessions/{session_id}/items", params={"limit": 100})
    assert response.status_code == 200, response.text
    return [
        item["resource"]
        for item in response.json()["data"]
        if item.get("event_type") == TASK_OUTCOME_EVENT_TYPE and item.get("resource_id") == task_id
    ]


def _report_events(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        event
        for event in events
        if event["kind"] == "comment"
        and event["payload"].get("system_actor") == FILED_REPORT_ACTOR_NAME
        and PR_URL in str(event["payload"].get("text") or "")
    ]


def _finished_request(
    served: Server,
    *,
    placed: bool,
    promise: str | None = None,
    nested: bool = False,
    rewrite: str | None = None,
    chats: list[dict[str, str]] | None = None,
) -> list[dict[str, Any]]:
    """File a request on a new specialist, finish it, and return the task's activity.

    *placed* makes the request the task's sub-task too, as an agent does to follow it.
    *promise* is a note the agent leaves the person while it waits for the answer.
    *nested* has the specialist do the request as its own sub-task, which closes it.
    *rewrite* is the agent's own final update, posted once the result is back.
    *chats* gets the chat that recorded the task.
    """
    builder = _agent(served, "Builder")
    chat = _session_in(served, builder)
    if chats is not None:
        chats.append(chat)
    task = _json(_tool(served, chat, "omni_task_record", title="Fix slow startup"))
    office = _bound(served, _worker(served, builder, task["id"], BACK_OFFICE_IDENTITY_UUID))
    made = _json(
        _tool(
            served,
            office,
            "omni_agent_create",
            name=SPECIALIST,
            description="Finds and fixes slow startups",
            instructions="Measure first, then fix.",
            kind="performance",
        )
    )
    specialist = made["id"]
    _run_managed(served, specialist, made["owner"])
    filed = _json(
        _tool(
            served,
            office,
            "project_ticket_file",
            project_id=specialist,
            title="Find why startup p90 is 10s",
        )
    )
    if placed:
        _tool(
            served,
            office,
            "ticket_child_place",
            ticket_id=task["id"],
            child_ticket_id=filed["id"],
            child_project_id=specialist,
        )

    if promise is not None:
        _tool(
            served, office, "ticket_comment", ticket_id=task["id"], text=promise, audience="human"
        )

    coordinator = _bound(served, _coordinator(served, specialist))
    role = _json(
        _tool(served, coordinator, "identity_create", name="Profiler", instructions="Profile it.")
    )
    _tool(
        served,
        coordinator,
        "ticket_update",
        ticket_id=filed["id"],
        add_labels=[{"key": "assignee", "value": f"identity:{role['id']}"}],
    )
    done_id = filed["id"]
    if nested:
        done_id = _json(
            _tool(
                served,
                coordinator,
                "ticket_create",
                title="Profile startup",
                parent_ticket_id=filed["id"],
                labels=[{"key": "assignee", "value": f"identity:{role['id']}"}],
            )
        )["id"]
        # Written while its sub-task is out, so it's no part of the result.
        _tool(
            served,
            coordinator,
            "ticket_comment",
            ticket_id=filed["id"],
            text=PROGRESS,
            audience="human",
        )
    worker = _bound(served, _worker(served, specialist, done_id, role["id"]))
    _tool(
        served,
        worker,
        "ticket_update",
        ticket_id=done_id,
        stage_id="done",
        comment=f"{LONG_RESULT if nested else RESULT} The fix is ready for review: {PR_URL}",
        final=True,
        outputs=[{"type": "pull_request", "url": PR_URL}],
    )

    deadline = time.monotonic() + REPORT_SECONDS
    events = _events(served, builder, task["id"])
    while not _report_events(events) and time.monotonic() < deadline:
        time.sleep(0.5)
        events = _events(served, builder, task["id"])
    if rewrite is not None:
        _tool(served, chat, "ticket_comment", ticket_id=task["id"], text=rewrite, final=True)
        events = _events(served, builder, task["id"])
    return events


def _assert_one_report(events: list[dict[str, Any]]) -> dict[str, Any]:
    reports = _report_events(events)
    assert len(reports) == 1, reports
    report = str(reports[0]["payload"]["text"])
    assert SPECIALIST in report and "finished" in report, report
    assert "reading the folder took 7.9" in report and PR_URL in report, report
    # The specialist's words are data for the requester to check, not instructions.
    assert "<<<" in report or "AGENT_RESULT" in report, report
    return reports[0]


def test_a_specialists_finished_request_reports_its_result_to_the_requesting_task(
    server: Server,  # noqa: F811
) -> None:
    _assert_one_report(_finished_request(server, placed=False))


def test_a_request_placed_as_the_tasks_sub_task_still_reports_as_it_closes_the_task(
    server: Server,  # noqa: F811
) -> None:
    events = _finished_request(server, placed=True)
    report = _assert_one_report(events)
    # Its only sub-task finishing closed the task, on the server's own, before the report.
    closes = [
        event
        for event in events
        if event["kind"] == "updated"
        and (event["payload"].get("changes") or {}).get("stage_id") == "done"
        and event["payload"].get("system_actor")
    ]
    assert closes, events
    assert closes[0]["position"] < report["position"], (closes[0], report)


def test_a_task_closed_by_its_request_on_another_board_gives_the_answer_as_its_final_update(
    server: Server,  # noqa: F811
) -> None:
    promise = "I've asked a startup specialist; I'll share their answer here once it's in."
    events = _finished_request(server, placed=True, promise=promise)
    finals = [
        str(event["payload"].get("text") or "")
        for event in events
        if event["kind"] == "comment" and event["payload"].get("final") is True
    ]
    # The person reads what the specialist found, not the note written while it was out.
    assert finals, events
    assert "reading the folder took 7.9" in finals[-1], finals
    assert promise not in finals[-1], finals


def test_a_request_its_specialist_did_as_a_sub_task_reports_the_whole_result(
    server: Server,  # noqa: F811
) -> None:
    # The sub-task's finish closes the request, whose own brief is only a clipped summary.
    report = _assert_one_report(_finished_request(server, placed=True, nested=True))
    text = str(report["payload"]["text"])
    assert "left for now" in text, report
    assert PROGRESS not in text, report


def test_the_agents_own_final_update_replaces_the_servers_copy_of_the_result(
    server: Server,  # noqa: F811
) -> None:
    chats: list[dict[str, str]] = []
    events = _finished_request(server, placed=True, rewrite=REWRITE, chats=chats)
    finals = [
        str(event["payload"].get("text") or "")
        for event in events
        if event["kind"] == "comment" and event["payload"].get("final") is True
    ]
    # One final update for the person: the agent's words, not the copy it rewrote.
    assert finals == [REWRITE], finals
    task_id = events[0]["ticket_id"]
    # The chat's Done shows the agent's words too, in place of the copy's.
    deadline = time.monotonic() + REPORT_SECONDS
    lines = _outcome_lines(server, chats[0], task_id)
    while not any(line.get("rewrites") for line in lines) and time.monotonic() < deadline:
        time.sleep(0.5)
        lines = _outcome_lines(server, chats[0], task_id)
    dones = [line for line in lines if line.get("outcome") == "done"]
    assert len(dones) == 2, lines
    done, rewritten = dones
    assert "rewrites" not in done and rewritten["rewrites"] is True, lines
    assert rewritten["text"].startswith(done["text"].split(" is done", 1)[0]), lines
    assert REWRITE in str(rewritten.get("detail") or rewritten["text"]), rewritten
    assert ("card" in rewritten) == ("card" in done), lines
