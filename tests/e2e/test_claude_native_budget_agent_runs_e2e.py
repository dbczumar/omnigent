"""E2E: an agent's standing job stops starting on a model whose budget its runs used up.

A real server with Factory on and a real host daemon run end to end. Each run's Claude
pane runs through a STAND-IN ``claude`` executable (a test double for Claude Code; no
model or provider calls) that refuses a turn for budget while the model it runs is
listed in a control file, and answers otherwise.

The agent names no model, so its runs start on the host's strongest one. That model's
budget is used up, and the gateway's refusal doesn't say which model it is about. The
first run is refused and fails naming the budget. The next run must start on a model
with budget left and answer, not be refused on the same model again.
"""

from __future__ import annotations

import contextlib
import json
import shutil
import tempfile
import time
from pathlib import Path
from typing import Any

import httpx
import pytest

from tests._helpers.native_session import create_native_session
from tests._helpers.server_runner import server_runner
from tests.e2e._native_resume_helpers import wait_for_terminal_ready
from tests.e2e.test_claude_native_budget_fallback_no_auto_send_e2e import (
    _PROBE_SCRIPT,
    _claude_with_picker,
)
from tests.e2e.test_claude_native_budget_second_refusal_pick_model_e2e import (
    _OPUS,
    _PICKER_MODELS,
    _REPLY,
    _RETRY_ERROR,
    _STANDIN_TUI,
    _start_picker_host,
)

pytestmark = [
    pytest.mark.posix_only,
    pytest.mark.min_runner_version("0.26.0"),
    pytest.mark.skipif(shutil.which("tmux") is None, reason="requires tmux"),
]

_RUN_TIMEOUT_S = 150.0
_PROMPT = "Check the queue for new requests."


def _ok(response: httpx.Response) -> Any:
    assert response.status_code in (200, 201, 202), (response.request.url, response.text)
    return response.json()


def _run_now(client: httpx.Client, task_id: str) -> dict[str, Any]:
    """Fire *task_id* and return its run once it has ended."""
    run_id = _ok(client.post(f"/v1/scheduled-tasks/{task_id}/run"))["run_id"]
    deadline = time.monotonic() + _RUN_TIMEOUT_S
    while True:
        runs = _ok(client.get(f"/v1/scheduled-tasks/{task_id}/runs"))["runs"]
        run = next((row for row in runs if row["id"] == run_id), None)
        if run is not None and run["status"] in ("succeeded", "failed"):
            return run
        assert time.monotonic() < deadline, f"run {run_id} never ended: {run}"
        time.sleep(1.0)


def _run_turns(turn_log: Path) -> list[dict[str, Any]]:
    """The stand-in's turns for the run's prompt, in order."""
    turns = [json.loads(line) for line in turn_log.read_text().splitlines()]
    return [turn for turn in turns if turn["prompt"] == _PROMPT]


@pytest.mark.timeout(480)
def test_an_agents_next_run_starts_on_a_model_with_budget_left(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    control = tmp_path / "refused-models.json"
    control.write_text(json.dumps({"refuse": [_OPUS]}))
    turn_log = tmp_path / "turns.jsonl"
    tui = tmp_path / "claude-standin.py"
    tui.write_text(
        _STANDIN_TUI
        % {
            "retry_error": _RETRY_ERROR,
            "control": str(control),
            "turn_log": str(turn_log),
            "reply": _REPLY,
        }
    )
    probe = tmp_path / "claude-picker-probe.py"
    probe.write_text(_PROBE_SCRIPT % {"models": json.dumps(_PICKER_MODELS)})
    stub_bin = tmp_path / "bin"
    stub_bin.mkdir()
    (stub_bin / "claude").write_text(_claude_with_picker(tui, probe))
    (stub_bin / "claude").chmod(0o755)
    with (
        tempfile.TemporaryDirectory(prefix="omni-bud-", dir="/tmp") as native_tmp,
        contextlib.ExitStack() as resources,
    ):
        # Unix socket paths must stay under the kernel limit, so this sits directly under /tmp.
        monkeypatch.setenv("TMPDIR", native_tmp)
        stack = resources.enter_context(
            server_runner(
                tmp_path / "stack", poll_interval=0.1, server_env={"OMNIGENT_FEATURES": "factory"}
            )
        )
        client = resources.enter_context(
            httpx.Client(base_url=stack.base_url, timeout=30, trust_env=False)
        )
        _start_picker_host(stack, stub_bin, tmp_path)
        # A Claude chat on the host, only to learn the server's Claude agent the job runs.
        probe_session = create_native_session(
            client,
            stack.base_url,
            harness="claude",
            metadata={"host_id": stack.host_id, "workspace": str(stack.workspace)},
        )["session_id"]
        wait_for_terminal_ready(
            client, conversation_id=probe_session, harness="claude", timeout=90
        )
        claude_agent = _ok(client.get(f"/v1/sessions/{probe_session}"))["agent_id"]
        agent = _ok(client.post("/v1/omni-agents", json={"name": "Queue keeper"}))
        _ok(client.post(f"/v1/omni-agents/{agent['id']}/activate"))
        assert agent.get("model") is None, agent
        task_id = _ok(
            client.post(
                "/v1/scheduled-tasks",
                json={
                    "omni_agent_id": agent["id"],
                    "name": "Queue sweep",
                    "prompt": _PROMPT,
                    "rrule": "FREQ=DAILY",
                    "timezone": "UTC",
                    "agent_id": claude_agent,
                    "session_mode": "new",
                    "host_id": stack.host_id,
                    "workspace": str(stack.workspace),
                },
            )
        )["id"]

        first = _run_now(client, task_id)
        assert (first["status"], first["error_code"]) == ("failed", "budget_exhausted"), first
        assert "budget" in str(first["error_detail"]), first
        assert [turn["outcome"] for turn in _run_turns(turn_log)] == ["refused"]

        second = _run_now(client, task_id)
        session = _ok(client.get(f"/v1/sessions/{second['conversation_id']}"))
        turns = _run_turns(turn_log)
        assert session.get("model_override") not in (None, _OPUS), session
        assert [turn["outcome"] for turn in turns] == ["refused", "answered"], turns
        assert "opus" not in turns[-1]["model"], turns
        assert second["error_code"] != "budget_exhausted", second
