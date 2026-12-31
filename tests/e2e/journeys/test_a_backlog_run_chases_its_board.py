"""A "keep the backlog moving" automation acts on the board instead of only reporting it.

The agent's board holds two tasks marked done with nothing shipped and one held on a
person's answer. The person's automation says only to keep the backlog moving, count what's
in flight and note what's stuck. After one run, each done-but-unshipped task has a comment or
a stage change from the run, and the run names the held task's blocker without repeating it.

The model is real and never scripted, and every check reads saved state; the blocker check
is loose because its wording varies.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("tests.e2e.learning._stack", reason="needs the real-agent stack")

from omnigent.factory.stages import DONE
from omnigent.factory.stall import NEEDS_HUMAN_LABEL
from omnigent.omni_agents.scope import TASK_LABEL_KEY
from tests.e2e.journeys.conftest import OWNER
from tests.e2e.learning._stack import TASK_TIMEOUT_S, AgentStack, ModelGateway, agent_stack

pytestmark = [pytest.mark.live, pytest.mark.posix_only]

_POLL_S = 5.0
_PROMPT = (
    "Keep the polish backlog moving.\n"
    "1. Read the board's open tasks and count how many are in flight.\n"
    "2. If fewer than 3 are in flight, start more.\n"
    "3. Note any item stuck or waiting on a person in one line each."
)
_DONE_TITLES = ("Polish the empty state", "Fix tooltip wrap")
_HELD_TITLE = "Footer copy"
_HELD_QUESTION = "Which attribution line should the footer use?"
_HELD_KEYWORD = "attribution"
# A stage change is an "updated" event; a close with a comment is a "comment" event.
_CHASE_KINDS = {"comment", "updated"}
_UNFINISHED = {"pending", "scheduled", "starting", "running", "queued"}


def _wait(check: Callable[[], Any], timeout: float, what: str) -> Any:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        found = check()
        if found:
            return found
        time.sleep(_POLL_S)
    raise AssertionError(f"never {what}")


def _events(stack: AgentStack, ticket_id: str) -> list[dict[str, Any]]:
    response = stack.client(OWNER).get(
        f"/v1/projects/{stack.project_id}/tickets/{ticket_id}/events"
    )
    assert response.status_code == 200, response.text
    return list(response.json()["data"])


def _record_task(stack: AgentStack, title: str) -> str:
    """A task on the agent's board, requested by the owner, that no worker is given.

    A run reads only the tasks its person asked for, so a plain ticket would be invisible
    to it; leaving it unassigned keeps a worker from acting on it before the run does.
    """
    stack.start_host(OWNER)
    response = stack.client(OWNER).post(
        f"/v1/projects/{stack.project_id}/tickets",
        json={"title": title, "labels": [{"key": TASK_LABEL_KEY, "value": ""}]},
    )
    assert response.status_code in (200, 201), response.text
    return str(response.json()["id"])


def _update(stack: AgentStack, ticket_id: str, change: dict[str, Any]) -> None:
    response = stack.client(OWNER).patch(
        f"/v1/projects/{stack.project_id}/tickets/{ticket_id}", json=change
    )
    assert response.status_code == 200, response.text


def test_a_backlog_run_chases_unshipped_tasks_and_names_the_blocker_once(
    gateway: ModelGateway, tmp_path: Path
) -> None:
    with agent_stack(
        tmp_path, gateway, {"owner": OWNER}, agent_name="Journeys backlog agent"
    ) as stack:
        done_ids = [_record_task(stack, title) for title in _DONE_TITLES]
        for ticket_id in done_ids:
            _update(stack, ticket_id, {"stage_id": DONE})
        held_id = _record_task(stack, _HELD_TITLE)
        _update(
            stack, held_id, {"add_labels": [{"key": NEEDS_HUMAN_LABEL, "value": _HELD_QUESTION}]}
        )
        baseline = {ticket_id: len(_events(stack, ticket_id)) for ticket_id in done_ids}

        client = stack.client(OWNER)
        # Runs start the agent a chat with it runs, as the Automations page names it.
        chat = client.get(f"/v1/sessions/{stack.chat(OWNER)}")
        assert chat.status_code == 200, chat.text
        created = client.post(
            "/v1/scheduled-tasks",
            json={
                "name": "Polish backlog",
                "prompt": _PROMPT,
                "rrule": "FREQ=YEARLY;BYMONTH=2;BYMONTHDAY=29",
                "agent_id": chat.json()["agent_id"],
                "omni_agent_id": stack.agent_id,
                "host_id": stack.start_host(OWNER),
                "workspace": str(stack.stack.workspace),
                "session_mode": "new",
            },
        )
        assert created.status_code == 200, created.text
        automation_id = str(created.json()["id"])
        fired = client.post(f"/v1/scheduled-tasks/{automation_id}/run")
        assert fired.status_code == 202, fired.text

        def finished() -> dict[str, Any] | None:
            response = client.get(f"/v1/scheduled-tasks/{automation_id}/runs")
            assert response.status_code == 200, response.text
            runs = response.json()["runs"]
            if not runs or runs[0]["status"] in _UNFINISHED:
                return None
            return runs[0]

        run = _wait(finished, TASK_TIMEOUT_S, "recorded the backlog run")
        session_id = str(run["conversation_id"])
        if run["status"] != "succeeded":
            try:
                reply = stack.session_text(OWNER, session_id) if run["conversation_id"] else ""
            except Exception as exc:  # The reason below matters more than the reply.
                reply = f"<unavailable: {exc}>"
            pytest.fail(
                f"the backlog run ended {run['status']}: error_code={run.get('error_code')}"
                f" conversation_status={run.get('conversation_status')}\n"
                f"error_detail: {run.get('error_detail')}\nlast reply: {reply[-1500:]}\n"
                f"{stack.stack.log_tail()}"
            )

        # What the run did, so a miss below says what it did instead.
        calls = "\n".join(
            f"- {call['name']}: {str(call['arguments'])[:300]}"
            for call in stack.tool_calls(OWNER, session_id)
        )
        did = f"tool calls:\n{calls}\nreply:\n{stack.session_text(OWNER, session_id)[-3000:]}"
        for ticket_id in done_ids:
            new = _events(stack, ticket_id)[baseline[ticket_id] :]
            assert any(event["kind"] in _CHASE_KINDS for event in new), (
                f"{ticket_id} got no chase: {new}\n{did}"
            )

        text = stack.session_text(OWNER, session_id).lower()
        assert _HELD_KEYWORD in text, text
        assert text.count(_HELD_KEYWORD) <= 2, text
