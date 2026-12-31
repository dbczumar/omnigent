"""Scripted-session E2E: a filed review request is done only with findings and a review link.

Not the real-model check: a real server, no LLM, each session calling the Factory tool
gateway the way its tool bridge does (as the reusable-specialist e2e runs). A builder's
back office files a review of an open pull request on a named review specialist, as a
``review`` request. The specialist's worker first tries to close it with no findings and
no link: the move is held, the ticket stays where it was and is marked ``needs-findings``.
Closing it with what the review found and a link to the posted review goes through and
clears the mark.

Run::

    .venv/bin/python -m pytest tests/e2e/test_omni_review_request_findings_e2e.py -v
"""

from __future__ import annotations

import json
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

REVIEWER = "Code review"
PR_URL = "https://github.com/example/omnigent/pull/950"
REVIEW_URL = f"{PR_URL}#pullrequestreview-4242"
FINDINGS = (
    "Two problems: the retry loop never gives up when the server is down, and the new "
    "setting isn't read on restart. The rest looks right."
)


def _json(text: str) -> Any:
    return json.loads(text)


def _labels(ticket: dict[str, Any]) -> dict[str, str]:
    return {str(label["key"]): str(label.get("value", "")) for label in ticket["labels"]}


def _review_worker(server: Server, description: str) -> tuple[str, str, str]:  # noqa: F811
    """A review request filed by a builder's back office on a named reviewer, and the
    reviewer's worker on it: its worker session, its coordinator and the ticket's id."""
    builder = _agent(server, "Builder")
    task = _json(
        _tool(server, _session_in(server, builder), "omni_task_record", title="Review PR 950")
    )
    office = _bound(server, _worker(server, builder, task["id"], BACK_OFFICE_IDENTITY_UUID))
    made = _json(
        _tool(
            server,
            office,
            "omni_agent_create",
            name=REVIEWER,
            description="Reviews pull requests",
            instructions="Read the diff, post a review, report what you found.",
            kind="code-review",
        )
    )
    reviewer = made["id"]
    _run_managed(server, reviewer, made["owner"])
    filed = _json(
        _tool(
            server,
            office,
            "project_ticket_file",
            project_id=reviewer,
            title="Review the change",
            description=description,
            kind="review",
        )
    )

    coordinator = _bound(server, _coordinator(server, reviewer))
    role = _json(
        _tool(server, coordinator, "identity_create", name="Reviewer", instructions="Review it.")
    )
    _tool(
        server,
        coordinator,
        "ticket_update",
        ticket_id=filed["id"],
        stage_id="in_progress",
        add_labels=[{"key": "assignee", "value": f"identity:{role['id']}"}],
    )
    worker = _bound(server, _worker(server, reviewer, filed["id"], role["id"]))
    return worker, coordinator, str(filed["id"])


def test_a_review_request_is_held_until_it_reports_findings_and_a_review_link(
    server: Server,  # noqa: F811
) -> None:
    worker, coordinator, filed_id = _review_worker(
        server, f"Review {PR_URL} and post the review on it."
    )
    # Rewording the ticket doesn't take a pull request's review out of needing its link.
    _tool(
        server,
        worker,
        "ticket_update",
        ticket_id=filed_id,
        description="Reviewing the retry and settings changes.",
    )

    held = _json(
        _tool(
            server,
            worker,
            "ticket_update",
            ticket_id=filed_id,
            stage_id="done",
            comment="Reviewed the pull request; it's finished.",
            final=True,
        )
    )
    assert "review request" in held.get("held", ""), held
    ticket = _json(_tool(server, worker, "ticket_get", ticket_id=filed_id))
    assert ticket["stage_id"] == "in_progress", ticket
    assert "needs-findings" in _labels(ticket), ticket

    done = _json(
        _tool(
            server,
            worker,
            "ticket_update",
            ticket_id=filed_id,
            stage_id="done",
            comment=f"{FINDINGS} The review: {REVIEW_URL}",
            final=True,
        )
    )
    assert "held" not in done, done
    # The worker's session ends with its ticket, so its coordinator reads the result.
    ticket = _json(_tool(server, coordinator, "ticket_get", ticket_id=filed_id))
    assert ticket["stage_id"] == "done", ticket
    assert "needs-findings" not in _labels(ticket), ticket


def test_a_review_of_a_change_with_no_pull_request_is_done_with_its_findings(
    server: Server,  # noqa: F811
) -> None:
    worker, coordinator, filed_id = _review_worker(
        server, "Review the greet(name) helper just written in src/greet.py."
    )

    held = _json(
        _tool(
            server,
            worker,
            "ticket_update",
            ticket_id=filed_id,
            stage_id="done",
            comment="Reviewed it.",
        )
    )
    assert "review request" in held.get("held", ""), held
    ticket = _json(_tool(server, worker, "ticket_get", ticket_id=filed_id))
    assert _labels(ticket).get("needs-findings") == "the review's findings", ticket

    done = _json(
        _tool(
            server,
            worker,
            "ticket_update",
            ticket_id=filed_id,
            stage_id="done",
            comment=FINDINGS,
        )
    )
    assert "held" not in done, done
    ticket = _json(_tool(server, coordinator, "ticket_get", ticket_id=filed_id))
    assert ticket["stage_id"] == "done", ticket
    assert "needs-findings" not in _labels(ticket), ticket
