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
PR_URL = "https://github.com/example/omnigent/pull/123"
#: How long the requesting task may take to hear the specialist's result.
REPORT_SECONDS = 60


def _json(text: str) -> Any:
    return json.loads(text)


def _reports(served: Server, office: dict[str, str], task_id: str) -> list[str]:
    events = _json(_tool(served, office, "ticket_events", ticket_id=task_id, limit=100))
    return [
        str(event["payload"].get("text") or "")
        for event in events["data"]
        if event["kind"] == "comment" and PR_URL in str(event["payload"].get("text") or "")
    ]


def test_a_specialists_finished_request_reports_its_result_to_the_requesting_task(
    server: Server,  # noqa: F811
) -> None:
    builder = _agent(server, "Builder")
    task = _json(
        _tool(server, _session_in(server, builder), "omni_task_record", title="Fix slow startup")
    )
    office = _bound(server, _worker(server, builder, task["id"], BACK_OFFICE_IDENTITY_UUID))
    made = _json(
        _tool(
            server,
            office,
            "omni_agent_create",
            name=SPECIALIST,
            description="Finds and fixes slow startups",
            instructions="Measure first, then fix.",
            kind="performance",
        )
    )
    specialist = made["id"]
    _run_managed(server, specialist, made["owner"])
    filed = _json(
        _tool(
            server,
            office,
            "project_ticket_file",
            project_id=specialist,
            title="Find why startup p90 is 10s",
        )
    )

    coordinator = _bound(server, _coordinator(server, specialist))
    role = _json(
        _tool(server, coordinator, "identity_create", name="Profiler", instructions="Profile it.")
    )
    _tool(
        server,
        coordinator,
        "ticket_update",
        ticket_id=filed["id"],
        add_labels=[{"key": "assignee", "value": f"identity:{role['id']}"}],
    )
    worker = _bound(server, _worker(server, specialist, filed["id"], role["id"]))
    _tool(
        server,
        worker,
        "ticket_update",
        ticket_id=filed["id"],
        stage_id="done",
        comment=f"{RESULT} The fix is ready for review: {PR_URL}",
        final=True,
        outputs=[{"type": "pull_request", "url": PR_URL}],
    )

    deadline = time.monotonic() + REPORT_SECONDS
    reports = _reports(server, office, task["id"])
    while not reports and time.monotonic() < deadline:
        time.sleep(0.5)
        reports = _reports(server, office, task["id"])
    assert len(reports) == 1, reports
    report = reports[0]
    assert SPECIALIST in report and "finished" in report, report
    assert "reading the folder took 7.9" in report and PR_URL in report, report
    # The specialist's words are data for the requester to check, not instructions.
    assert "<<<" in report or "AGENT_RESULT" in report, report
