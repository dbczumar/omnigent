"""A request filed on a specialist's board brings its result back to the task, unasked.

The agent's task needs a specialist's answer, so the agent files a request on that
specialist's board. Once the specialist finishes the request, the requesting task gets a
comment with the specialist's result, without the person or the agent asking for it. The
person then sees one final update on the task, last, written as a finished sentence and
carrying what the specialist found.

The person made the specialist, so the agent has no link to it: the task asks its person
once before the agent reaches the specialist, and the person allows it.

It runs the real server, host and Claude Code on a real model, and asserts the comments
on the requesting task as a person reads them, never the model's wording beyond the
specialist's mark word.
"""

from __future__ import annotations

import re
import time
from typing import Any

from tests.e2e.journeys.conftest import OWNER
from tests.e2e.learning._stack import TASK_TIMEOUT_S, AgentStack, pin_app_model

_SPECIALIST = "Startup Timing Specialist"
#: A word the specialist puts in every result, so its result is found in the report.
_MARK = "MARIGOLD"
_POLL_S = 10.0
#: The report is posted as the specialist's ticket finishes.
_REPORT_S = 300.0
_REPORT_SHAPE = "finished the request filed for this task"
_AGENT_USE_ASK = "agent-use-ask"
_NEEDS_HUMAN = "needs-human"
#: Long enough for the agent's own rewrite of the result, and any note after it, to land.
_SETTLE_S = 120.0
#: What may close a finished sentence after its period.
_CLOSERS = "\"')*_`"


def _specialist(agent: AgentStack) -> dict[str, Any]:
    client = agent.client(OWNER)
    created = client.post(
        "/v1/omni-agents",
        json={
            "name": _SPECIALIST,
            "instructions": (
                "You answer questions about why a program starts slowly. Answer from what "
                "you're told; don't measure anything. End every result with the word "
                f"{_MARK}."
            ),
        },
    )
    assert created.status_code == 200, created.text
    activated = client.post(f"/v1/omni-agents/{created.json()['id']}/activate")
    assert activated.status_code == 200, activated.text
    pin_app_model(client, str(created.json()["id"]), agent.gateway)
    return dict(created.json())


def _listed(agent: AgentStack, path: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    after: str | None = None
    while True:
        response = agent.client(OWNER).get(path, params={"after": after} if after else {})
        assert response.status_code == 200, response.text
        body = response.json()
        rows.extend(body.get("data", []))
        after = body.get("next_cursor")
        if not after:
            return rows


def _allowed(agent: AgentStack, task: str, board: str) -> bool:
    """Answer Allow when *task* asks to reach *board*; whether it asked."""
    ticket = agent.client(OWNER).get(f"/v1/projects/{agent.project_id}/tickets/{task}")
    assert ticket.status_code == 200, ticket.text
    labels = {str(label["key"]): label.get("value") for label in ticket.json().get("labels", [])}
    if labels.get(_AGENT_USE_ASK) != board or _NEEDS_HUMAN not in labels:
        return False
    answered = agent.client(OWNER).post(
        f"/v1/projects/{agent.project_id}/tickets/{task}/comments", json={"text": "Allow"}
    )
    assert answered.status_code == 200, answered.text
    return True


def _wait(agent: AgentStack, check: Any, timeout: float, what: str) -> Any:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if found := check():
            return found
        time.sleep(_POLL_S)
    raise AssertionError(f"{what}\n{agent.stack.log_tail()}")


def test_a_specialists_finished_request_reports_back_to_the_requesting_task(
    agent: AgentStack,
) -> None:
    specialist = _specialist(agent)
    board = str(specialist["project_id"])
    task = agent.file_task(
        OWNER,
        "Find out why the export tool starts slowly",
        f"File a request on {_SPECIALIST}'s board (a ticket on its board, not a hand-off "
        "to its chat) asking why a tool that reads a 2 GB folder at startup takes 10 s to "
        "start. Then wait for its answer and finish this task with it; mention the word "
        f"{_MARK} from its answer somewhere in your final update.",
    )

    asked: list[bool] = []

    def filed_once_allowed() -> list[dict[str, Any]]:
        if not asked and _allowed(agent, task, board):
            asked.append(True)
        filed = _listed(agent, f"/v1/projects/{board}/tickets")
        assert not filed or asked, "the request was filed before the person allowed it"
        return filed

    filed = _wait(
        agent,
        filed_once_allowed,
        TASK_TIMEOUT_S,
        "no request was filed on the specialist's board",
    )
    # The request itself, the oldest ticket: the specialist may file its own after it.
    for ticket in filed[-1:]:
        _wait(
            agent,
            lambda ticket=ticket: (
                agent.client(OWNER)
                .get(f"/v1/projects/{board}/tickets/{ticket['id']}")
                .json()
                .get("completed_at")
            ),
            TASK_TIMEOUT_S,
            f"the specialist never finished {ticket['id']}",
        )

    reports = _wait(
        agent,
        lambda: [
            comment
            for comment in agent.comments(OWNER, task)
            if _REPORT_SHAPE in str(comment.get("text"))
        ],
        _REPORT_S,
        f"no report reached the requesting task\n{agent.task_text(OWNER, task)}",
    )
    agent.wait_done(OWNER, task)
    time.sleep(_SETTLE_S)
    # As the person reads the task: a server copy the agent's own final replaced is hidden.
    # Every miss is collected, so one run shows all of what the person would see wrong.
    comments = agent.comments(OWNER, task)
    finals = [comment for comment in comments if comment.get("final") is True]
    text = str(finals[-1].get("text") or "").strip() if finals else ""
    first = re.search(r"[A-Za-z]", text)  # The first letter, past any opening markdown.
    misses = [
        miss
        for failed, miss in (
            (len(finals) != 1, f"{len(finals)} final updates, not 1"),
            (bool(finals) and comments[-1] is not finals[-1], "a comment came after the final"),
            (first is None or not first.group().isupper(), "the final doesn't open capitalised"),
            (not text.rstrip(_CLOSERS).endswith("."), "the final doesn't end with a period"),
            # The specialist's substance, not a promise to share it.
            (_MARK not in text, f"the final doesn't carry the specialist's {_MARK}"),
            (len(reports) != 1, f"{len(reports)} filed-result reports, not 1"),
            (_SPECIALIST not in str(reports[0]["text"]), "the report doesn't name the specialist"),
            (_MARK not in str(reports[0]["text"]), f"the report doesn't carry {_MARK}"),
        )
        if failed
    ]
    assert not misses, (misses, [comment.get("text") for comment in finals], comments[-1:])
