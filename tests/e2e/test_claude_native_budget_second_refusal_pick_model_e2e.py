"""E2E: a second budget refusal in a row does not move a chat again; picking a model sends.

A real server and a real host run end to end. The session's Claude pane runs through a
STAND-IN ``claude`` executable (a test double for Claude Code; no model or provider
calls). The stand-in refuses a turn for budget while the model it runs is listed in a
control file, and answers otherwise.

The first refusal moves the chat to the other model. A second refusal in a row must
leave the chat where it is and ask the person to pick a model. Picking a working model
then lets the next send complete on that model.
"""

from __future__ import annotations

import contextlib
import json
import os
import queue
import shutil
import tempfile
import threading
from pathlib import Path
from typing import Any

import httpx
import pytest

from tests._helpers.native_session import create_native_session
from tests._helpers.polling import poll_until
from tests._helpers.server_runner import server_runner
from tests._helpers.session import send_user_text
from tests.e2e._native_resume_helpers import wait_for_terminal_ready
from tests.e2e.test_claude_native_budget_fallback_no_auto_send_e2e import (
    _PROBE_SCRIPT,
    _claude_with_picker,
    _session_items,
    _wait_for_model,
)
from tests.e2e.test_claude_native_narrow_budget_retry_e2e import _watch_for_failure

pytestmark = [
    pytest.mark.posix_only,
    pytest.mark.min_runner_version("0.26.0"),
    pytest.mark.skipif(shutil.which("tmux") is None, reason="requires tmux"),
]

_RETRY_ERROR = "403 Budge…"
_REPLY = "stand-in reply on the picked model"
_SONNET = "sonnet"
_OPUS = "opus"
_HAIKU = "haiku"
_PICKER_MODELS = [
    {
        "value": _SONNET,
        "displayName": "Sonnet",
        "resolvedModel": "claude-sonnet-4-6[1m]",
    },
    {
        "value": _OPUS,
        "displayName": "Opus",
        "resolvedModel": "claude-opus-4-8[1m]",
    },
    {
        "value": _HAIKU,
        "displayName": "Haiku",
        "resolvedModel": "claude-haiku-4-5[1m]",
    },
]

# Unlike the narrow-budget stand-in, this one tracks the pane's model and refuses per model.
# The model comes from ``--model`` at launch and from ``/model`` typed into the pane later.
# The control file is re-read on every turn, so the test changes refusals between sends.
_STANDIN_TUI = r"""
import datetime, json, os, re, subprocess, sys, termios, tty, uuid

RETRY_ERROR = %(retry_error)r
CONTROL = %(control)r
TURN_LOG = %(turn_log)r
REPLY = %(reply)r
args = sys.argv[1:]

def now():
    return datetime.datetime.now(datetime.UTC)

def arg(name):
    if name not in args or args.index(name) + 1 >= len(args):
        return None
    return args[args.index(name) + 1]

def hooks(event):
    raw = arg("--settings")
    if raw is None:
        return []
    settings = json.loads(open(raw).read() if os.path.exists(raw) else raw)
    groups = settings.get("hooks", {}).get(event, [])
    return [h["command"] for g in groups for h in g.get("hooks", []) if h.get("type") == "command"]

claude_session = arg("--session-id") or arg("--resume") or str(uuid.uuid4())
transcript = os.path.join(os.getcwd(), ".standin-claude", claude_session + ".jsonl")
os.makedirs(os.path.dirname(transcript), exist_ok=True)
open(transcript, "a").close()
model = arg("--model")

def run_hooks(event, extra):
    payload = {"session_id": claude_session, "transcript_path": transcript, "cwd": os.getcwd(),
               "hook_event_name": event, **extra}
    for command in hooks(event):
        subprocess.run(["bash", "-c", command], input=json.dumps(payload), text=True,
                       capture_output=True, timeout=30)

def append(path, record):
    with open(path, "a") as fh:
        fh.write(json.dumps(record) + "\n")

def refused(current):
    # Matches by name, so "opus" also matches a resolved id such as "claude-opus-4-8[1m]".
    with open(CONTROL) as fh:
        names = json.load(fh)["refuse"]
    return any(name in current for name in names)

def turn_record(role, text):
    content = text if role == "user" else [{"type": "text", "text": text}]
    return {"type": role, "uuid": str(uuid.uuid4()), "parentUuid": None,
            "sessionId": claude_session, "cwd": os.getcwd(), "isSidechain": False,
            "timestamp": now().isoformat().replace("+00:00", "Z"),
            "message": {"role": role, "content": content}}

def render(lines):
    sys.stdout.write("\x1b[2J\x1b[H")
    for line in lines:
        sys.stdout.write(line + "\r\n")
    sys.stdout.flush()

RULE = "─" * 30
# The bridge clears the composer with Ctrl+K and Ctrl+U sent as CSI-u sequences.
KILL_KEYS = ("\x1b[107;5u", "\x1b[117;5u")
fd = sys.stdin.fileno()
old = termios.tcgetattr(fd)
tty.setraw(fd)
run_hooks("SessionStart", {"source": "startup"})
draft = []
retrying = None
render([RULE, "❯ ", RULE])
try:
    while True:
        data = os.read(fd, 256).decode(errors="replace")
        if not data or "\x03" in data:
            break
        for token in re.findall(r"\x1b\[[0-9;]*u|\x1b|[\s\S]", data):
            if token == "\x1b" and retrying is not None:
                # Claude Code abandons the retry on Escape and returns to its prompt.
                render(["❯ " + retrying, "  ⎿  Interrupted · What should Claude do instead?",
                        RULE, "❯ ", RULE])
                retrying = None
                continue
            if token in KILL_KEYS:
                draft = []
            elif token == "\r" and draft:
                prompt = "".join(draft)
                draft = []
                if prompt.startswith("/"):
                    # Slash commands run inside Claude Code and start no turn.
                    picked = re.match(r"/model\s+(\S+)", prompt)
                    if picked:
                        model = picked.group(1)
                    render([RULE, "❯ ", RULE])
                    continue
                append(transcript, turn_record("user", prompt))
                run_hooks("UserPromptSubmit", {"prompt": prompt})
                if model is not None and refused(model):
                    append(TURN_LOG, {"prompt": prompt, "model": model, "outcome": "refused"})
                    retrying = prompt
                    # Claude Code's spinner row for its third attempt at a rejected request.
                    render(["❯ " + prompt, "",
                            "✻ " + RETRY_ERROR + " · Retrying in 12s · attempt 3/10",
                            RULE, "❯ ", RULE])
                    continue
                append(TURN_LOG, {"prompt": prompt, "model": model, "outcome": "answered"})
                append(transcript, turn_record("assistant", REPLY))
                run_hooks("Stop", {})
                render([RULE, "❯ ", RULE])
                continue
            elif token.startswith("\x1b") or token < " ":
                continue
            else:
                draft.append(token)
            render([RULE, "❯ " + "".join(draft), RULE])
finally:
    termios.tcsetattr(fd, termios.TCSADRAIN, old)
"""


def _send_and_await_failure(
    base_url: str, client: httpx.Client, session_id: str, text: str
) -> dict[str, Any]:
    """Send *text* and return the session's first failed status edge."""
    connected = threading.Event()
    failures: queue.Queue[dict[str, Any]] = queue.Queue()
    threading.Thread(
        target=_watch_for_failure,
        args=(base_url, session_id, connected, failures),
        daemon=True,
    ).start()
    assert connected.wait(30), "the session's event stream never connected"
    send_user_text(client, session_id=session_id, text=text)
    try:
        return failures.get(timeout=90)
    except queue.Empty:
        raise AssertionError(f"the turn {text!r} never failed") from None


def _snapshot(client: httpx.Client, session_id: str) -> dict[str, Any]:
    response = client.get(f"/v1/sessions/{session_id}")
    response.raise_for_status()
    return response.json()


def _wait_until_idle(client: httpx.Client, session_id: str) -> None:
    # Idle means the runner has interrupted the refused retry, so the next send is not
    # typed into a retry that is still open.
    poll_until(lambda: _snapshot(client, session_id).get("status") == "idle", timeout_s=60)


def _texts(items: list[dict[str, Any]], role: str) -> list[str]:
    texts: list[str] = []
    for item in items:
        if item.get("role") != role:
            continue
        content = item.get("content")
        if isinstance(content, str):
            texts.append(content)
        else:
            texts.append(
                "".join(
                    block.get("text", "") for block in content or [] if isinstance(block, dict)
                )
            )
    return texts


def _reply_landed(client: httpx.Client, session_id: str) -> bool:
    if _snapshot(client, session_id).get("status") != "idle":
        return False
    return any(_REPLY in text for text in _texts(_session_items(client, session_id), "assistant"))


@pytest.mark.timeout(420)
def test_second_budget_refusal_keeps_the_model_and_a_picked_model_sends(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    control = tmp_path / "refused-models.json"
    control.write_text(json.dumps({"refuse": [_SONNET]}))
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
    providers = {
        "pinned-claude": {
            "kind": "key",
            "default": ["anthropic"],
            "anthropic": {
                "base_url": "http://127.0.0.1:9/v1",
                "api_key": "mock-key",
                "models": {
                    "default": _PICKER_MODELS[0]["resolvedModel"],
                    _SONNET: _PICKER_MODELS[0]["resolvedModel"],
                    _OPUS: _PICKER_MODELS[1]["resolvedModel"],
                    _HAIKU: _PICKER_MODELS[2]["resolvedModel"],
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
            client.patch(
                f"/v1/sessions/{session_id}", json={"model_override": _SONNET}
            ).raise_for_status()
            _wait_for_model(client, session_id, _SONNET)

            # The first refusal moves the chat from sonnet to opus.
            first = _send_and_await_failure(stack.base_url, client, session_id, "say hi")
            error = first.get("error") or {}
            message = str(error.get("message") or "")
            assert error.get("code") == "budget_exhausted", first
            assert message.startswith("sonnet's budget is used up, so this chat switched to"), (
                message
            )
            assert message.endswith("Retry to keep going on it."), message
            _wait_for_model(client, session_id, _OPUS)
            _wait_until_idle(client, session_id)

            # Opus refuses too. The second refusal must not move the chat again.
            control.write_text(json.dumps({"refuse": [_SONNET, _OPUS]}))
            second = _send_and_await_failure(stack.base_url, client, session_id, "say hi again")
            error = second.get("error") or {}
            message = str(error.get("message") or "")
            assert error.get("code") == "budget_exhausted", second
            assert message.startswith("opus's budget is used up."), message
            assert message.endswith("Pick another model to keep going."), message
            assert _snapshot(client, session_id).get("model_override") == _OPUS
            items = _session_items(client, session_id)
            assert _texts(items, "user") == ["say hi", "say hi again"], items
            assert _texts(items, "assistant") == [], items
            _wait_until_idle(client, session_id)

            # The person picks haiku, which is not refused, and sends again.
            client.patch(
                f"/v1/sessions/{session_id}", json={"model_override": _HAIKU}
            ).raise_for_status()
            _wait_for_model(client, session_id, _HAIKU)
            send_user_text(client, session_id=session_id, text="say hi on haiku")
            poll_until(lambda: _reply_landed(client, session_id), timeout_s=120)

            snapshot = _snapshot(client, session_id)
            assert snapshot.get("status") == "idle", snapshot
            assert not snapshot.get("error"), snapshot
            assert snapshot.get("model_override") == _HAIKU, snapshot
            items = _session_items(client, session_id)
            assert _texts(items, "user") == ["say hi", "say hi again", "say hi on haiku"], items
            turns = [json.loads(line) for line in turn_log.read_text().splitlines()]
            assert [(turn["prompt"], turn["outcome"]) for turn in turns] == [
                ("say hi", "refused"),
                ("say hi again", "refused"),
                ("say hi on haiku", "answered"),
            ], turns
            assert "haiku" in turns[-1]["model"], turns
        finally:
            with contextlib.suppress(httpx.HTTPError):
                client.delete(f"/v1/sessions/{session_id}")


@pytest.mark.timeout(420)
def test_a_refusal_after_the_chat_answered_on_its_fallback_moves_it_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A long-lived chat falls back again once it has answered since its last fallback.

    The chat's model was set by an earlier fallback, not by its person. Once it answered
    there, a later refusal is a new budget stop, not a second refusal in a row, so the
    chat moves on and its next send answers.
    """
    control = tmp_path / "refused-models.json"
    control.write_text(json.dumps({"refuse": [_SONNET]}))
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
        stack = resources.enter_context(server_runner(tmp_path / "stack", poll_interval=0.1))
        client = resources.enter_context(
            httpx.Client(base_url=stack.base_url, timeout=30, trust_env=False)
        )
        _start_picker_host(stack, stub_bin, tmp_path)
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
            client.patch(
                f"/v1/sessions/{session_id}", json={"model_override": _SONNET}
            ).raise_for_status()
            _wait_for_model(client, session_id, _SONNET)

            # The first refusal moves the chat to opus, and the chat answers there.
            _send_and_await_failure(stack.base_url, client, session_id, "say hi")
            _wait_for_model(client, session_id, _OPUS)
            _wait_until_idle(client, session_id)
            control.write_text(json.dumps({"refuse": []}))
            send_user_text(client, session_id=session_id, text="say hi on opus")
            poll_until(lambda: _reply_landed(client, session_id), timeout_s=120)

            # Much later opus runs out too. The chat moves on instead of asking forever.
            control.write_text(json.dumps({"refuse": [_OPUS]}))
            refused = _send_and_await_failure(stack.base_url, client, session_id, "check again")
            error = refused.get("error") or {}
            message = str(error.get("message") or "")
            assert error.get("code") == "budget_exhausted", refused
            assert message.startswith("opus's budget is used up, so this chat switched to"), (
                message
            )
            moved_to = _snapshot(client, session_id).get("model_override")
            assert moved_to not in (None, _OPUS), moved_to
            _wait_until_idle(client, session_id)

            send_user_text(client, session_id=session_id, text="check again on the new model")
            poll_until(
                lambda: (
                    [json.loads(line)["outcome"] for line in turn_log.read_text().splitlines()][
                        -1:
                    ]
                    == ["answered"]
                ),
                timeout_s=120,
            )
            turns = [json.loads(line) for line in turn_log.read_text().splitlines()]
            assert [(turn["prompt"], turn["outcome"]) for turn in turns] == [
                ("say hi", "refused"),
                ("say hi on opus", "answered"),
                ("check again", "refused"),
                ("check again on the new model", "answered"),
            ], turns
            assert _OPUS not in turns[-1]["model"], turns
        finally:
            with contextlib.suppress(httpx.HTTPError):
                client.delete(f"/v1/sessions/{session_id}")


def _start_picker_host(stack: Any, stub_bin: Path, tmp_path: Path) -> None:
    """Start the stack's host with the stand-in on its PATH and the picker's models configured."""
    providers = {
        "pinned-claude": {
            "kind": "key",
            "default": ["anthropic"],
            "anthropic": {
                "base_url": "http://127.0.0.1:9/v1",
                "api_key": "mock-key",
                "models": {
                    "default": _PICKER_MODELS[0]["resolvedModel"],
                    _SONNET: _PICKER_MODELS[0]["resolvedModel"],
                    _OPUS: _PICKER_MODELS[1]["resolvedModel"],
                    _HAIKU: _PICKER_MODELS[2]["resolvedModel"],
                },
            },
        }
    }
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
