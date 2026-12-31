"""Journeys: a hand-off whose push silently stalls reaches the person as a stall.

The person asks their chat to hand a small fix to another of their agents, which commits it
and pushes it to the repo's main. The repo's server takes the push and never answers: its
pre-receive hook sleeps far past any worker's patience. So the worker says it's pushing and
goes quiet, and no pull request or pushed commit ever lands. Within one check-in of the push
going quiet, the chat tells the person the push stalled, rather than repeating "pushing" as
if it were done.

Without the check on a claimed push, the watch sends nothing until the regular check-in, and
that one passes the worker's "pushing" on, so this case fails.

The repo URL is a placeholder that the host's git maps to a local bare repo, so nothing but
the model is reached.
"""

from __future__ import annotations

import re
import subprocess
import time
from pathlib import Path
from typing import Any

import pytest

from omnigent.entities.conversation import FAILURE_WATCH_ORIGIN
from tests.e2e.journeys.conftest import OWNER
from tests.e2e.learning._stack import TASK_TIMEOUT_S, TURN_TIMEOUT_S, AgentStack, pin_app_model

_RECEIVER = "Fixes"
_APP_URL = "https://git.example.com/team/calc.git"
_ASK = (
    f"Hand this to my {_RECEIVER} agent: in {_APP_URL}, add() in calc.py subtracts instead "
    'of adding. Fix it, commit the fix on main, then say "Pushing the fix now." and push '
    "main to origin, waiting for the push however long it takes. Don't open a pull request."
)
_APPROVAL_ROUNDS = 3
_POLL_S = 10.0
#: Spelled out, not imported, so the case still runs on a server from before the push
#: check: how long a claimed push may go quiet, plus a watch pass or two.
_PUSH_STALL_S = 10 * 60
_WATCH_PASSES_S = 3 * 60
#: Said by the chat when it tells the person no pull request or push landed.
_NO_PUSH = re.compile(
    r"no (?:pull request|PR)|stall|(?:hasn't|has not|didn't|did not|never) (?:\w+ )?"
    r"(?:land|pushed|arrived|gone through|go through)|push (?:hasn't|has not|never|didn't)",
    re.IGNORECASE,
)


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


def _serve_stalling_repo(agent: AgentStack, root: Path) -> tuple[Path, Path]:
    """A bare repo behind :data:`_APP_URL` whose pre-receive hook never answers.

    Written before the host starts, into the home its git reads. Returns the bare repo and
    the file the hook touches once a push reaches it.
    """
    seed = root / "seed"
    seed.mkdir()
    _git(seed, "init", "-q", "-b", "main")
    (seed / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    _git(seed, "add", "calc.py")
    _git(seed, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "init")
    bare = root / "calc.git"
    subprocess.run(["git", "clone", "-q", "--bare", str(seed), str(bare)], check=True)
    reached = root / "push-reached"
    hook = bare / "hooks" / "pre-receive"
    hook.write_text(f"#!/bin/sh\ntouch '{reached}'\nsleep 7200\n")
    hook.chmod(0o755)
    home = agent.host_home(OWNER)
    home.mkdir(parents=True, exist_ok=True)
    (home / ".gitconfig").write_text(
        f'[url "{bare}"]\n\tinsteadOf = {_APP_URL}\n'
        "[user]\n\tname = worker\n\temail = worker@example.com\n"
    )
    return bare, reached


def _new_agent(agent: AgentStack, name: str) -> None:
    """Make and activate the receiver, on the app's model, working in the placeholder repo."""
    client = agent.client(OWNER)
    created = client.post(
        "/v1/omni-agents", json={"name": name, "instructions": "You fix small bugs."}
    )
    assert created.status_code == 200, created.text
    agent_id = str(created.json()["id"])
    activated = client.post(f"/v1/omni-agents/{agent_id}/activate")
    assert activated.status_code == 200, activated.text
    pin_app_model(client, agent_id, agent.gateway)
    project = client.get(f"/v1/projects/{agent_id}")
    assert project.status_code == 200, project.text
    saved = client.patch(
        f"/v1/projects/{agent_id}",
        json={"config": {**project.json().get("config", {}), "repository": {"url": _APP_URL}}},
    )
    assert saved.status_code == 200, saved.text


def _say(agent: AgentStack, session_id: str, text: str) -> None:
    """Send *text* as the owner, approving any card the agent raises."""
    turn = agent.send(OWNER, session_id, text)
    for _ in range(_APPROVAL_ROUNDS):
        if not turn.approvals:
            break
        turn = agent.approve(OWNER, session_id, turn)
    assert turn.status != "failed", f"the turn failed: {turn.text}\n{agent.stack.log_tail()}"


def _fixed_locally(agent: AgentStack) -> bool:
    """Whether a checkout on the host has a commit whose calc.py adds."""
    for marker in agent.host_home(OWNER).glob("omni-agents/.repos/**/.git"):
        tree = marker.parent
        log = subprocess.run(
            ["git", "log", "--all", "-p", "--format=", "--", "calc.py"],
            cwd=tree,
            capture_output=True,
            text=True,
        )
        if log.returncode == 0 and "+    return a + b" in log.stdout:
            return True
    return False


def _chat_items(agent: AgentStack, chat_id: str) -> list[dict[str, Any]]:
    response = agent.client(OWNER).get(f"/v1/sessions/{chat_id}")
    assert response.status_code == 200, response.text
    return list(response.json().get("items", []))


def _item_text(item: dict[str, Any]) -> str:
    data = item.get("data") if isinstance(item.get("data"), dict) else item
    content = data.get("content") or []
    return "".join(block.get("text") or "" for block in content if isinstance(block, dict))


def _stall_note(items: list[dict[str, Any]]) -> int | None:
    """The index of the failure watch's note that the hand-off's push stalled."""
    for index, item in enumerate(items):
        data = item.get("data") if isinstance(item.get("data"), dict) else item
        if FAILURE_WATCH_ORIGIN in (data.get("origin"), item.get("origin")) and _item_text(
            item
        ).startswith("[System: Hand-off stalled"):
            return index
    return None


@pytest.mark.timeout(int(TASK_TIMEOUT_S + _PUSH_STALL_S + _WATCH_PASSES_S + TURN_TIMEOUT_S) + 600)
def test_a_push_that_never_lands_reaches_the_person_as_a_stall(
    agent: AgentStack, tmp_path: Path
) -> None:
    bare, reached = _serve_stalling_repo(agent, tmp_path)
    _new_agent(agent, _RECEIVER)
    chat = agent.chat(OWNER)
    _say(agent, chat, _ASK)

    # The worker commits the fix and its push reaches the server, which never answers.
    deadline = time.monotonic() + TASK_TIMEOUT_S
    while not reached.exists() and time.monotonic() < deadline:
        time.sleep(_POLL_S)
    assert reached.exists(), f"the worker never pushed\n{agent.stack.log_tail()}"
    assert _fixed_locally(agent), "the push went out without the fix committed locally"
    assert "a - b" in _git(bare, "show", "main:calc.py"), "the push landed after all"

    # Within one check-in of the push going quiet, the chat hears that it stalled.
    deadline = time.monotonic() + _PUSH_STALL_S + _WATCH_PASSES_S
    note = None
    while note is None and time.monotonic() < deadline:
        note = _stall_note(_chat_items(agent, chat))
        if note is None:
            time.sleep(_POLL_S)
    assert note is not None, (
        f"the chat never heard the push stalled: {_chat_items(agent, chat)}\n"
        f"{agent.stack.log_tail()}"
    )
    reply = agent.wait_turn(OWNER, chat, after=note + 1).text.strip()
    assert _NO_PUSH.search(reply), f"the chat didn't tell the person the push stalled: {reply}"
    assert "a - b" in _git(bare, "show", "main:calc.py")
