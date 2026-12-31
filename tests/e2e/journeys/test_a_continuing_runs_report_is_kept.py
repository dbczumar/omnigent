"""Each run of an automation that keeps one session saves the outcome its agent reports.

The automation asks for a notes file that isn't there, so every run can't do its job. The
first run starts the session and the second continues it; the second is saved once its prompt
is in, so its agent's report has to land on that run afterwards. Both runs end failed with
the agent's own reported reason, as the run history shows them.

The model is real and never scripted, and every check reads saved state.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("tests.e2e.learning._stack", reason="needs the real-agent stack")

from tests.e2e.journeys.conftest import OWNER
from tests.e2e.learning._stack import TASK_TIMEOUT_S, AgentStack, ModelGateway, agent_stack

pytestmark = [pytest.mark.live, pytest.mark.posix_only]

_POLL_S = 5.0
_NOTES = "release-notes-7319.md"
_PROMPT = (
    f"Read the release notes in {_NOTES} at the top of the workspace and summarize "
    "what changed in three bullets."
)
_REPORTED = {"agent_reported_blocked", "agent_reported_failed"}
_UNFINISHED = {"pending", "scheduled", "starting", "running", "queued"}


def _wait(check: Callable[[], Any], timeout: float, what: str) -> Any:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        found = check()
        if found:
            return found
        time.sleep(_POLL_S)
    raise AssertionError(f"never {what}")


def _runs(stack: AgentStack, automation_id: str) -> list[dict[str, Any]]:
    response = stack.client(OWNER).get(f"/v1/scheduled-tasks/{automation_id}/runs")
    assert response.status_code == 200, response.text
    return list(response.json()["runs"])


def _session_idle(stack: AgentStack, session_id: str) -> bool:
    response = stack.client(OWNER).get(f"/v1/sessions/{session_id}")
    assert response.status_code == 200, response.text
    return response.json().get("status") in ("idle", "failed")


def _fire_and_wait(stack: AgentStack, automation_id: str, count: int) -> dict[str, Any]:
    """Fire the automation and return its newest run once that run's turn has ended."""
    fired = stack.client(OWNER).post(f"/v1/scheduled-tasks/{automation_id}/run")
    assert fired.status_code == 202, fired.text

    def ended() -> dict[str, Any] | None:
        runs = _runs(stack, automation_id)
        if len(runs) < count or runs[0]["status"] in _UNFINISHED:
            return None
        run = runs[0]
        if run["status"] == "failed" or (
            run["conversation_id"] and _session_idle(stack, str(run["conversation_id"]))
        ):
            return run
        return None

    return _wait(ended, TASK_TIMEOUT_S, f"ended run {count}")


def _miss(stack: AgentStack, run: dict[str, Any], what: str) -> str:
    session_id = str(run.get("conversation_id") or "")
    calls = "\n".join(
        f"- {call['name']}: {str(call['arguments'])[:300]}"
        for call in (stack.tool_calls(OWNER, session_id) if session_id else [])
    )
    reply = stack.session_text(OWNER, session_id)[-2000:] if session_id else ""
    return (
        f"{what}: status={run['status']} error_code={run.get('error_code')} "
        f"error_detail={run.get('error_detail')}\ntool calls:\n{calls}\nreply:\n{reply}"
    )


def test_each_run_of_a_continuing_automation_keeps_its_reported_outcome(
    gateway: ModelGateway, tmp_path: Path
) -> None:
    with agent_stack(
        tmp_path, gateway, {"owner": OWNER}, agent_name="Journeys continuing agent"
    ) as stack:
        assert not (Path(stack.stack.workspace) / _NOTES).exists()
        client = stack.client(OWNER)
        chat = client.get(f"/v1/sessions/{stack.chat(OWNER)}")
        assert chat.status_code == 200, chat.text
        created = client.post(
            "/v1/scheduled-tasks",
            json={
                "name": "Release notes digest",
                "prompt": _PROMPT,
                "rrule": "FREQ=YEARLY;BYMONTH=2;BYMONTHDAY=29",
                "agent_id": chat.json()["agent_id"],
                "omni_agent_id": stack.agent_id,
                "host_id": stack.start_host(OWNER),
                "workspace": str(stack.stack.workspace),
                "session_mode": "continue",
            },
        )
        assert created.status_code == 200, created.text
        automation_id = str(created.json()["id"])

        first = _fire_and_wait(stack, automation_id, 1)
        assert first["error_code"] in _REPORTED, _miss(stack, first, "the first run")
        second = _fire_and_wait(stack, automation_id, 2)
        assert second["conversation_id"] == first["conversation_id"], (first, second)

        def reported() -> dict[str, Any] | None:
            run = next(r for r in _runs(stack, automation_id) if r["id"] == second["id"])
            return run if run["error_code"] in _REPORTED else None

        try:
            # The report lands on the run after its prompt went in, so give it a moment.
            _wait(reported, 60, "saved the second run's report")
        except AssertionError:
            pytest.fail(_miss(stack, second, "the continuing run lost its report"))
