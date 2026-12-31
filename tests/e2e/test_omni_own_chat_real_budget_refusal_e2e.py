"""E2E: an agent's chat whose turns the gateway refuses for budget reaches its owner as one flag.

A real server and host run end to end. The host launches the chat's Claude pane in tmux
with the real bridge settings and hooks, through a STAND-IN ``claude`` executable (a test
double for Claude Code; no model or provider calls). On each prompt the stand-in does what
Claude Code does when the model gateway refuses the request for budget: it records the
gateway's refusal as its own API-error reply in the transcript and runs the real
StopFailure hook. Nothing hand-writes the chat's items or labels: the runner's forwarder and
the server record both turns. Within a pass of the failure watch the owner's Tasks list must
have exactly one question under Needs you, naming the budget.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import sys
import time
from pathlib import Path
from typing import Any

import httpx
import pytest

from omnigent.factory.project_settings import factory_settings
from omnigent.factory.stages import project_stages
from omnigent.factory.ticket_store import EventActor, SqlAlchemyProjectTicketStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests._helpers.native_session import create_native_session
from tests._helpers.polling import poll_until
from tests._helpers.server_runner import server_runner
from tests._helpers.session import send_user_text

pytestmark = [
    pytest.mark.posix_only,
    pytest.mark.min_runner_version("0.26.0"),
    pytest.mark.skipif(shutil.which("tmux") is None, reason="requires tmux"),
]

#: Claude Code's own reply when the gateway answers 403 with its budget refusal.
_REFUSAL = (
    'API Error: 403 {"error_code":"PERMISSION_DENIED","message":"Budget \\"journeys\\" '
    '(00000000-0000) has reached its limit"}'
)

_STANDIN_TUI = r"""
import datetime, json, os, re, subprocess, sys, termios, tty, uuid

REFUSAL = %(refusal)r
args = sys.argv[1:]

def now():
    return datetime.datetime.now(datetime.UTC).isoformat().replace("+00:00", "Z")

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

def run_hooks(event, extra):
    payload = {"session_id": claude_session, "transcript_path": transcript, "cwd": os.getcwd(),
               "hook_event_name": event, **extra}
    for command in hooks(event):
        subprocess.run(["bash", "-c", command], input=json.dumps(payload), text=True,
                       capture_output=True, timeout=30)

def record(entry):
    with open(transcript, "a") as fh:
        fh.write(json.dumps({"uuid": str(uuid.uuid4()), "parentUuid": None,
                             "sessionId": claude_session, "cwd": os.getcwd(),
                             "isSidechain": False, "timestamp": now(), **entry}) + "\n")

def render(lines):
    sys.stdout.write("\x1b[2J\x1b[H")
    for line in lines:
        sys.stdout.write(line + "\r\n")
    sys.stdout.flush()

RULE = "─" * 30
KILL_KEYS = ("\x1b[107;5u", "\x1b[117;5u")
fd = sys.stdin.fileno()
old = termios.tcgetattr(fd)
tty.setraw(fd)
run_hooks("SessionStart", {"source": "startup"})
draft = []
render([RULE, "❯ ", RULE])
try:
    while True:
        data = os.read(fd, 256).decode(errors="replace")
        if not data or "\x03" in data:
            break
        for token in re.findall(r"\x1b\[[0-9;]*u|[\s\S]", data):
            if token in KILL_KEYS:
                draft = []
            elif token == "\r" and draft:
                prompt = "".join(draft)
                draft = []
                record({"type": "user", "message": {"role": "user", "content": prompt}})
                run_hooks("UserPromptSubmit", {"prompt": prompt})
                # Claude Code answers a refused request with its own API-error reply.
                record({"type": "assistant", "isApiErrorMessage": True,
                        "message": {"role": "assistant", "model": "<synthetic>",
                                    "content": [{"type": "text", "text": REFUSAL}]}})
                run_hooks("StopFailure", {"error": "unknown", "error_details": REFUSAL,
                                          "last_assistant_message": REFUSAL})
                render(["❯ " + prompt, "", "  ⎿  " + REFUSAL[:60], RULE, "❯ ", RULE])
                continue
            elif token == "\r" or token < " " or token.startswith("\x1b"):
                continue
            else:
                draft.append(token)
            render([RULE, "❯ " + "".join(draft), RULE])
finally:
    termios.tcsetattr(fd, termios.TCSADRAIN, old)
"""


def _claude_standin(tui: Path) -> str:
    return (
        "#!/bin/sh\n"
        'if [ "$1" = "--version" ]; then echo "2.1.325 (Claude Code)"; exit 0; fi\n'
        'for arg in "$@"; do case "$arg" in -p|--print) exit 0 ;; esac; done\n'
        'case "$1" in -*) ;; ?*) exit 0 ;; esac\n'
        f'exec {shlex.quote(sys.executable)} {shlex.quote(str(tui))} "$@"\n'
    )


def _items(client: httpx.Client, session_id: str) -> list[dict[str, Any]]:
    response = client.get(f"/v1/sessions/{session_id}")
    response.raise_for_status()
    return list(response.json().get("items", []))


def _refused(items: list[dict[str, Any]]) -> int:
    """How many of the chat's replies are the plain budget line."""
    return sum(
        1
        for item in items
        if item.get("type") == "message"
        and (item.get("data") or {}).get("role") == "assistant"
        and "budget is used up" in json.dumps((item.get("data") or {}).get("content"))
    )


def _state(client: httpx.Client, session_id: str) -> str:
    snapshot = client.get(f"/v1/sessions/{session_id}", params={"include_items": "false"})
    snapshot.raise_for_status()
    body = snapshot.json()
    return json.dumps(
        {"status": body.get("status"), "last_task_error": body.get("last_task_error")}
    )


@pytest.mark.timeout(420)
def test_an_agents_chat_refused_for_budget_twice_reaches_the_owner_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tui = tmp_path / "claude-standin.py"
    tui.write_text(_STANDIN_TUI % {"refusal": _REFUSAL})
    stub_bin = tmp_path / "bin"
    stub_bin.mkdir()
    (stub_bin / "claude").write_text(_claude_standin(tui))
    (stub_bin / "claude").chmod(0o755)
    native_tmp = Path(f"/tmp/omni-obr-{os.getpid()}")
    native_tmp.mkdir(exist_ok=True)
    monkeypatch.setenv("TMPDIR", str(native_tmp))
    env = {
        "OMNIGENT_FEATURES": "factory,memory",
        "OMNIGENT_SKIP_ONBOARD": "1",
        "OMNIGENT_NO_UPDATE_CHECK": "1",
        "OMNIGENT_DISABLE_CATALOG_LOOKUP": "1",
    }
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    try:
        with server_runner(
            tmp_path / "stack", workspace=workspace, server_env=env, poll_interval=0.1
        ) as stack:
            stack.start_host(
                env={**env, "PATH": f"{stub_bin}{os.pathsep}{os.environ.get('PATH', '')}"},
                cwd=workspace,
            )
            with httpx.Client(base_url=stack.base_url, timeout=60, trust_env=False) as owner:
                poll_until(
                    lambda: any(
                        host.get("status") == "online"
                        for host in owner.get("/v1/hosts").json().get("hosts", [])
                    ),
                    timeout_s=45,
                )
                omni = owner.get("/v1/omni-agents").json()["data"][0]
                assert omni["builtin"] == "omni", omni
                activated = owner.post(f"/v1/omni-agents/{omni['id']}/activate")
                assert activated.status_code == 200, activated.text
                db_uri = stack.database_uri
                project = SqlAlchemyProjectStore(db_uri).get(omni["id"], user_id=omni["owner"])
                assert project is not None
                # Earlier finished work puts the board on the watch's rounds.
                SqlAlchemyProjectTicketStore(db_uri).create_ticket(
                    omni["id"],
                    title="Earlier work",
                    description="",
                    actor=EventActor(user_id=omni["owner"]),
                    stage_id=project_stages(factory_settings(project.config)).end_stages[0].id,
                )

                chat = str(
                    create_native_session(
                        owner,
                        stack.base_url,
                        harness="claude",
                        metadata={
                            "project_id": omni["id"],
                            "host_id": stack.host_id,
                            "workspace": str(workspace),
                        },
                    )["session_id"]
                )
                claimed = owner.put(
                    f"/v1/omni-agents/{omni['id']}/thread", json={"conversation_id": chat}
                )
                assert claimed.status_code == 200, claimed.text

                for turn, text in enumerate(("What's on my plate today?", "Are you there?"), 1):
                    send_user_text(owner, session_id=chat, text=text)
                    # Each turn really ends before the next is sent: its refusal is mirrored.
                    poll_until(
                        lambda turn=turn: _refused(_items(owner, chat)) >= turn, timeout_s=120
                    )
                    time.sleep(3)
                    print(f"[turn {turn}] {_state(owner, chat)}", flush=True)

                def needs_you() -> list[str]:
                    listed = owner.get("/v1/factory/tasks", params={"project": omni["id"]})
                    listed.raise_for_status()
                    return [row["title"] for row in listed.json()["data"] if row["needs_you"]]

                deadline = time.monotonic() + 200
                flags: list[str] = []
                while time.monotonic() < deadline and not flags:
                    flags = needs_you()
                    time.sleep(5)
                items = [
                    {
                        "type": item.get("type"),
                        "role": (item.get("data") or {}).get("role"),
                        "text": json.dumps((item.get("data") or {}).get("content"))[:120],
                        "code": (item.get("data") or {}).get("code"),
                    }
                    for item in _items(owner, chat)
                ]
                assert flags == ["Omni's chat has stopped: its model's budget is used up"], (
                    f"Needs you holds {flags}; chat {_state(owner, chat)}\nitems {items}"
                )
                # A later pass adds none.
                quiet_until = time.monotonic() + 70
                while time.monotonic() < quiet_until:
                    assert needs_you() == flags
                    time.sleep(5)
    finally:
        shutil.rmtree(native_tmp, ignore_errors=True)
