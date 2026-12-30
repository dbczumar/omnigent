"""E2E: a budget refusal moves a host-run Claude session to its other model and posts nothing.

A real server and a real host daemon run end to end. The host launches the session's
Claude pane in tmux through a STAND-IN ``claude`` executable (a test double for Claude
Code; no model or provider calls). The stand-in also answers Claude's model-picker probe,
so the host lists two configured models. The session runs on the first, the stand-in
renders the retry row of a refused request, and the runner's forwarder fails the turn as
``budget_exhausted``. The server then moves the session to the second model and reports
it in the failed status. It must not post a continuation as the person: the chat's
person decides whether to retry.
"""

from __future__ import annotations

import contextlib
import json
import os
import queue
import shlex
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

import httpx
import pytest

from tests._helpers.native_session import create_native_session
from tests._helpers.server_runner import server_runner
from tests._helpers.session import send_user_text
from tests.e2e._native_resume_helpers import wait_for_terminal_ready
from tests.e2e.test_claude_native_narrow_budget_retry_e2e import (
    _STANDIN_TUI,
    _claude_standin,
    _watch_for_failure,
)

pytestmark = [
    pytest.mark.posix_only,
    pytest.mark.min_runner_version("0.26.0"),
    pytest.mark.skipif(shutil.which("tmux") is None, reason="requires tmux"),
]

_RETRY_ERROR = "403 Budge…"
_FAILED_MODEL = "sonnet"
_FALLBACK_MODEL = "opus"
_PICKER_MODELS = [
    {
        "value": _FAILED_MODEL,
        "displayName": "Sonnet",
        "resolvedModel": "claude-sonnet-4-6[1m]",
    },
    {
        "value": _FALLBACK_MODEL,
        "displayName": "Opus",
        "resolvedModel": "claude-opus-4-8[1m]",
    },
]

# The stand-in treats every submitted line as a prompt. Claude Code runs a slash command
# such as ``/model`` locally, which the runner types when it switches the pane's model;
# no turn starts, so the stand-in must not refuse it.
_SLASH_COMMANDS_RUN_LOCALLY = '            elif token == "\\r" and draft:\n'
_SLASH_BRANCH = (
    '            elif token == "\\r" and draft and "".join(draft).startswith("/"):\n'
    "                draft = []\n"
    '                render([RULE, "❯ ", RULE])\n'
    "                continue\n"
)

# Claude's model-picker probe runs ``claude -p --input-format stream-json`` and reads a
# ``model-catalog`` control response from stdout. Answer it before the TUI branch runs.
_PROBE_SCRIPT = r"""
import json, sys

MODELS = %(models)s
for line in sys.stdin:
    try:
        event = json.loads(line)
    except ValueError:
        continue
    request = event.get("request") or {}
    if event.get("type") == "control_request" and request.get("subtype") == "initialize":
        reply = {
            "type": "control_response",
            "response": {
                "subtype": "success",
                "request_id": event["request_id"],
                "response": {"models": MODELS},
            },
        }
        print(json.dumps(reply), flush=True)
"""


def _standin_tui_with_local_commands() -> str:
    assert _STANDIN_TUI.count(_SLASH_COMMANDS_RUN_LOCALLY) == 1, "stand-in TUI changed"
    return _STANDIN_TUI.replace(
        _SLASH_COMMANDS_RUN_LOCALLY, _SLASH_BRANCH + _SLASH_COMMANDS_RUN_LOCALLY, 1
    )


def _claude_with_picker(tui: Path, probe: Path) -> str:
    """The stand-in, answering the model-picker probe before the TUI branch."""
    probe_branch = (
        'for arg in "$@"; do case "$arg" in --input-format) '
        f"exec {shlex.quote(sys.executable)} {shlex.quote(str(probe))} ;; esac; done\n"
    )
    header, body = _claude_standin(tui).split("\n", 1)
    return f"{header}\n{probe_branch}{body}"


def _session_items(client: httpx.Client, session_id: str) -> list[dict[str, Any]]:
    """The session's items, minus resource bookkeeping such as the terminal's creation."""
    response = client.get(
        f"/v1/sessions/{session_id}/items", params={"limit": 100, "order": "asc"}
    )
    response.raise_for_status()
    return [
        item for item in response.json().get("data", []) if item.get("type") != "resource_event"
    ]


def _wait_for_model(client: httpx.Client, session_id: str, model: str) -> None:
    deadline = time.monotonic() + 15
    seen = None
    while time.monotonic() < deadline:
        response = client.get(f"/v1/sessions/{session_id}")
        response.raise_for_status()
        seen = response.json().get("model_override")
        if seen == model:
            return
        time.sleep(0.5)
    raise AssertionError(f"session model_override stayed {seen!r}, expected {model!r}")


@pytest.mark.timeout(300)
def test_budget_refusal_moves_session_without_auto_sent_continuation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tui = tmp_path / "claude-standin.py"
    tui.write_text(_standin_tui_with_local_commands() % {"retry_error": _RETRY_ERROR})
    probe = tmp_path / "claude-picker-probe.py"
    probe.write_text(_PROBE_SCRIPT % {"models": json.dumps(_PICKER_MODELS)})
    stub_bin = tmp_path / "bin"
    stub_bin.mkdir()
    (stub_bin / "claude").write_text(_claude_with_picker(tui, probe))
    (stub_bin / "claude").chmod(0o755)
    providers = {
        "pinned-claude": {
            "kind": "key",
            "default": ["anthropic"],
            "anthropic": {
                "base_url": "http://127.0.0.1:9/v1",
                "api_key": "mock-key",
                "models": {
                    "default": _PICKER_MODELS[0]["resolvedModel"],
                    _FAILED_MODEL: _PICKER_MODELS[0]["resolvedModel"],
                    _FALLBACK_MODEL: _PICKER_MODELS[1]["resolvedModel"],
                },
            },
        }
    }
    with (
        tempfile.TemporaryDirectory(prefix="omni-bud-", dir="/tmp") as native_tmp,
        contextlib.ExitStack() as resources,
    ):
        # Unix socket paths must stay under the kernel limit, so this sits directly under /tmp.
        monkeypatch.setenv("TMPDIR", native_tmp)
        stack = resources.enter_context(server_runner(tmp_path / "stack", poll_interval=0.1))
        client = resources.enter_context(
            httpx.Client(base_url=stack.base_url, timeout=30, trust_env=False)
        )
        config_home = stack.runner_home / ".omnigent"
        config_home.mkdir(parents=True, exist_ok=True)
        # JSON is valid YAML, so the host reads this config without a YAML dependency here.
        (config_home / "config.yaml").write_text(json.dumps({"providers": providers}))
        stack.start_host(
            env={
                "PATH": f"{stub_bin}{os.pathsep}{os.environ.get('PATH', '')}",
                "CLAUDE_CONFIG_DIR": str(tmp_path / "claude-config"),
                "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
            },
            cwd=stack.workspace,
        )
        session_id = create_native_session(
            client,
            stack.base_url,
            harness="claude",
            metadata={"host_id": stack.host_id, "workspace": str(stack.workspace)},
        )["session_id"]
        try:
            wait_for_terminal_ready(
                client, conversation_id=session_id, harness="claude", timeout=90
            )
            # Pin the session to the model that will run out, so the other one is the fallback.
            client.patch(
                f"/v1/sessions/{session_id}", json={"model_override": _FAILED_MODEL}
            ).raise_for_status()
            _wait_for_model(client, session_id, _FAILED_MODEL)
            connected = threading.Event()
            failures: queue.Queue[dict[str, Any]] = queue.Queue()
            threading.Thread(
                target=_watch_for_failure,
                args=(stack.base_url, session_id, connected, failures),
                daemon=True,
            ).start()
            assert connected.wait(30), "the session's event stream never connected"
            send_user_text(client, session_id=session_id, text="say hi")
            try:
                failure = failures.get(timeout=90)
            except queue.Empty:
                raise AssertionError("the turn never failed") from None
            error = failure.get("error") or {}
            message = str(error.get("message") or "")
            assert error.get("code") == "budget_exhausted", failure
            assert message.startswith("sonnet's budget is used up"), message
            assert message.endswith("Retry to keep going on it."), message

            _wait_for_model(client, session_id, _FALLBACK_MODEL)

            # A continuation, if the server sent one, lands within a moment of the move. It may
            # be stored as a user message or as an error when delivery fails, so nothing but
            # the person's own message may appear.
            # custom-lint: disable-next=sleep-then-assert -- proves nothing is posted meanwhile
            time.sleep(5)
            items = _session_items(client, session_id)
            assert [(item.get("type"), item.get("role")) for item in items] == [
                ("message", "user")
            ], items
            assert items[0].get("content") == [{"type": "input_text", "text": "say hi"}], items
        finally:
            with contextlib.suppress(httpx.HTTPError):
                client.delete(f"/v1/sessions/{session_id}")
