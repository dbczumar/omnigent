"""E2E: a Done ticket's card stops reporting its idle worker session as running.

A worker that leaves a background shell behind keeps its runner fresh and its
background flag set after its turn ends. While the ticket is open that card correctly
shows the worker running. Once the ticket reaches an end stage the worker is no
longer working on it, so the card must show the session's own (idle) state, as the
session's GET already does.

This boots a real ``omnigent server`` on SQLite with the factory on. A test-owned
bootstrap thread in the server process applies the two facts a live runner would
record: its liveness stamp and its background-work flag. It is the only way to reach
those facts without a real runner, and it calls the same store methods the runner
tunnel and the status-file report use. Everything the test asserts goes through the
public HTTP API.
"""

from __future__ import annotations

import json
import os
import sys
import time
import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml

from tests._helpers.host import isolated_host
from tests._helpers.live_server import isolated_local_server

pytestmark = [pytest.mark.skipif(sys.platform == "win32", reason="POSIX server process")]

_PROBE_ENV = "DONE_CARD_PROBE_DIR"
_DONE_STAGE = "done"
_OPEN_STAGE = "open"

# Test-owned state channel: a thread in the server process applies the requests a
# live runner would have sent, through the server's own store methods.
_STATE_BOOTSTRAP = r"""
import json as _json
import os as _os
import threading as _threading
import time as _time

_probe_dir = _os.environ["DONE_CARD_PROBE_DIR"]


def _apply(request):
    from omnigent.server import session_live_state

    store = session_live_state._store
    if request["op"] == "bind":
        store.set_runner_id(request["session_id"], request["runner_id"])
    elif request["op"] == "idle":
        store.set_session_live_status(request["session_id"], "idle")
    elif request["op"] == "runner_online":
        store.touch_runner_liveness([request["runner_id"]], int(_time.time()))
    elif request["op"] == "background":
        store.set_background_work_running(
            request["session_id"], True, runner_id=request["runner_id"]
        )


def _serve():
    while True:
        _time.sleep(0.02)
        for name in sorted(_os.listdir(_probe_dir)):
            if not (name.startswith("req-") and name.endswith(".json")):
                continue
            path = _os.path.join(_probe_dir, name)
            with open(path) as handle:
                request = _json.load(handle)
            _os.unlink(path)
            _apply(request)
            answer = _os.path.join(_probe_dir, "ack-" + name[4:])
            with open(answer + ".tmp", "w") as out:
                out.write("ok")
            _os.replace(answer + ".tmp", answer)


_threading.Thread(target=_serve, name="test-done-card-state", daemon=True).start()

from omnigent.cli import main

main()
"""


def _agent_yaml(path: Path) -> Path:
    path.write_text(
        yaml.safe_dump(
            {
                "name": "done-card-agent",
                "prompt": "You are a terse test assistant.",
                "executor": {
                    "harness": "openai-agents",
                    "model": "done-card-model",
                    "profile": "",
                    "auth": {
                        "type": "api_key",
                        "api_key": "unused-key",
                        "base_url": "http://127.0.0.1:9/v1",
                    },
                },
            }
        )
    )
    return path


def _ok(response: httpx.Response) -> Any:
    assert response.status_code in (200, 201), (response.request.url, response.text)
    return response.json()


class _StateChannel:
    """Ask the server process to apply one state change and wait for its ack."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self._sequence = 0

    def apply(self, **request: Any) -> None:
        self._sequence += 1
        label = f"{self._sequence:03d}.json"
        pending = self.directory / f"req-{label}.tmp"
        pending.write_text(json.dumps(request))
        os.replace(pending, self.directory / f"req-{label}")
        ack = self.directory / f"ack-{label}"
        deadline = time.monotonic() + 60
        while not ack.exists():
            assert time.monotonic() < deadline, "server state channel did not answer"
            time.sleep(0.02)


def _card_state(client: httpx.Client, project_id: str, stage_id: str, ticket_id: str) -> str:
    page = _ok(
        client.get(
            f"/v1/projects/{project_id}/tickets", params={"stage_id": stage_id, "limit": 50}
        )
    )
    (card,) = [row for row in page["data"] if row["id"] == ticket_id]
    (agent,) = card["card_status"]["agents"]
    return agent["state"]


def test_done_ticket_card_does_not_show_idle_worker_as_running(tmp_path: Path) -> None:
    probe_dir = tmp_path / "state-channel"
    probe_dir.mkdir()
    agent = _agent_yaml(tmp_path / "agent.yaml")
    runner_id = f"runner_{uuid.uuid4().hex[:16]}"
    with (
        isolated_local_server(
            tmp_path / "server",
            bootstrap=_STATE_BOOTSTRAP,
            env={_PROBE_ENV: str(probe_dir), "OMNIGENT_FEATURES": "factory"},
            extra_args=["--agent", str(agent)],
        ) as base_url,
        isolated_host(tmp_path / "host", base_url) as host,
        httpx.Client(base_url=base_url, timeout=60, trust_env=False) as client,
    ):
        host.wait_online(client, timeout=180)
        channel = _StateChannel(probe_dir)
        workspace = tmp_path / "workspace"
        workspace.mkdir()
        project_id = _ok(
            client.post(
                "/v1/projects",
                json={
                    "name": "Done card",
                    "factory_enabled": True,
                    "config": {"host_id": host.host_id, "workspace": str(workspace)},
                },
            )
        )["id"]
        _ok(client.put(f"/v1/projects/{project_id}/factory", json={"enabled": True}))
        agent_id = next(
            row["id"]
            for row in _ok(client.get("/v1/agents"))["data"]
            if row["name"] == "done-card-agent"
        )
        session_id = _ok(
            client.post(
                "/v1/sessions",
                json={"agent_id": agent_id, "project_id": project_id, "title": "Worker"},
            )
        )["id"]
        # The worker is bound to a runner that is online, as a host's runner would be.
        channel.apply(op="bind", session_id=session_id, runner_id=runner_id)
        channel.apply(op="runner_online", runner_id=runner_id)
        # The worker's turn has ended, and a background shell still runs under its runner.
        channel.apply(op="idle", session_id=session_id)
        channel.apply(op="background", session_id=session_id, runner_id=runner_id)
        session = _ok(client.get(f"/v1/sessions/{session_id}"))
        assert session["status"] == "idle", session

        tickets = f"/v1/projects/{project_id}/tickets"
        ticket_id = _ok(client.post(tickets, json={"title": "Handed-off work"}))["id"]
        _ok(client.put(f"{tickets}/{ticket_id}/sessions/{session_id}", json={}))

        # Open, the card reports the background work as the worker running it.
        assert _card_state(client, project_id, _OPEN_STAGE, ticket_id) == "running"

        _ok(client.patch(f"{tickets}/{ticket_id}", json={"stage_id": _DONE_STAGE}))
        channel.apply(op="runner_online", runner_id=runner_id)
        session = _ok(client.get(f"/v1/sessions/{session_id}"))
        assert session["status"] == "idle", session
        # The session's own state, the same one its GET reads, not a spinner.
        assert _card_state(client, project_id, _DONE_STAGE, ticket_id) == "idle"
