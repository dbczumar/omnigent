"""E2E: a running Claude process follows an Omni Agent's edited mandate at its next turn.

A native Claude process keeps the instructions it launched with, and a hidden hook adds
an edit to the next prompt. Claude Code shows the model only a short preview of hook
context over its size cap. An Omni Agent's whole guidance is far over that cap, so an
update that carried all of it never showed the model the new rule.

Runs the resilience lab: a real server with Factory on, the real ``omnigent host``
daemon, the real Claude Code TUI and the shared mock model.
"""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import Callable

import psutil
import pytest

from tests.e2e.resilience.lab.lab import MAIN_LOOP_TOOL, Lab

_TURN_TIMEOUT_S = 120.0
_OLD_RULE = f"Old rule {uuid.uuid4().hex[:8]}: sign replies as Ada."
_NEW_RULE = f"New rule {uuid.uuid4().hex[:8]}: sign replies as Grace."


def _claude_pids(lab: Lab) -> set[int]:
    pids = set()
    for proc in lab.host_side_processes():
        try:
            if proc.name() == "claude" or any(
                part.endswith("/claude") for part in proc.cmdline()[:1]
            ):
                pids.add(proc.pid)
        except psutil.Error:
            continue
    return pids


def _turn_requests(lab: Lab, marker: str) -> list[str]:
    """The model requests that Claude's main loop sent for the turn carrying *marker*."""
    assert lab.model is not None
    main_loop = MAIN_LOOP_TOOL["claude"]
    return [
        text
        for body in lab.model.requests()
        if any(tool.get("name") == main_loop for tool in body.get("tools") or [])
        and marker in (text := json.dumps(body, ensure_ascii=False))
    ]


def _turn(lab: Lab, session_id: str) -> str:
    marker = f"LAB_{uuid.uuid4().hex[:10].upper()}"
    lab.script_turn(marker, [{"text": f"reply {marker}"}])
    response = lab.send_message(session_id, f"Reply with {marker}")
    assert response.status_code < 400, response.text
    lab.wait_for_text(session_id, f"reply {marker}", timeout=_TURN_TIMEOUT_S)
    return marker


def _omni_agent(lab: Lab) -> str:
    """An Omni Agent on the lab's host with its board on, so its rules are its mandate."""
    assert lab.client is not None
    config = {
        "host_id": lab.host_id,
        "workspace": str(lab.workspace),
        "omni_agent": {"v": 1, "instructions": _OLD_RULE},
    }
    created = lab.client.post("/v1/projects", json={"name": "Omni", "config": config})
    assert created.status_code == 200, created.text
    agent: str = created.json()["id"]
    activated = lab.client.post(f"/v1/omni-agents/{agent}/activate")
    assert activated.status_code == 200, activated.text
    board = lab.client.put(f"/v1/projects/{agent}/factory", json={"enabled": True})
    assert board.status_code == 200, board.text
    return agent


def _edit_rules(lab: Lab, agent: str, text: str) -> None:
    assert lab.client is not None
    edited = lab.client.patch(f"/v1/omni-agents/{agent}", json={"instructions": text})
    assert edited.status_code == 200, edited.text
    assert lab.client.get(f"/v1/projects/{agent}/factory").json()["mandate"] == text


@pytest.mark.parametrize("server_restart", [False, True], ids=["live", "server_restart"])
def test_a_running_claude_follows_an_edited_mandate(
    lab_factory: Callable[..., Lab], server_restart: bool
) -> None:
    lab = lab_factory(server_env={"OMNIGENT_FEATURES": "factory"})
    agent = _omni_agent(lab)
    session_id = lab.create_session("claude", project_id=agent)

    first = _turn(lab, session_id)
    launched = _turn_requests(lab, first)
    assert launched and all(_OLD_RULE in body for body in launched)
    claude = _claude_pids(lab)
    assert claude

    if server_restart:
        # The runner and its Claude outlive the server. The edit lands before the
        # session's next init, which then carries it.
        before = time.time()
        lab.restart_server(downtime_s=3.0)
        for tag in ("host.tunnel", "runner.tunnel"):
            lab.proxies.host.wait_for_connection({tag}, opened_after=before, timeout=90)
        _edit_rules(lab, agent, _NEW_RULE)
    else:
        _edit_rules(lab, agent, _NEW_RULE)
        # The server pushes the edit to the runner in the background, with no read-back.
        time.sleep(2.0)  # custom-lint: disable=sleep-then-assert -- no read-back

    after = _turn(lab, session_id)
    # The same Claude process answered: this is a running process, not a relaunch.
    assert claude & _claude_pids(lab)
    followed = _turn_requests(lab, after)
    assert followed and all(_NEW_RULE in body for body in followed)
