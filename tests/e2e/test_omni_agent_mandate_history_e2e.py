"""An Omni Agent rewrites its own mandate through a real server, and its owner undoes it.

Starts a real ``omnigent server`` subprocess with Factory on, from an environment that
holds only what the server needs. No LLM is involved: the agent's session calls the
Factory tool gateway over HTTP the way its tool bridge does. No runner is started, so
the test binds each session to a runner token in the server's database, as a runner
does when it claims a session.
"""

from __future__ import annotations

import json
import os
import secrets
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from omnigent.omni_agents.guidance import MANDATE_TOOL_NAME
from omnigent.runner.identity import RUNNER_TUNNEL_TOKEN_HEADER, token_bound_runner_id
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from tests._helpers.live_server import find_free_port
from tests.e2e.helpers import HEALTH_TIMEOUT_S
from tests.server.helpers import build_agent_bundle

REPO_ROOT = Path(__file__).resolve().parents[2]


class Server:
    def __init__(self, base_url: str, db_uri: str) -> None:
        self.base_url = base_url
        self.db_uri = db_uri
        self.http = httpx.Client(base_url=base_url, timeout=30)


@pytest.fixture
def server(tmp_path: Path) -> Iterator[Server]:
    port = find_free_port()
    db_uri = f"sqlite:///{tmp_path / 'server.db'}"
    home = tmp_path / "home"
    home.mkdir()
    env = {
        "PATH": os.path.dirname(sys.executable) + ":/usr/bin:/bin",
        "LANG": "C.UTF-8",
        "HOME": str(home),
        "TMPDIR": str(tmp_path),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "XDG_DATA_HOME": str(home / ".local" / "share"),
        "PYTHONPATH": str(REPO_ROOT),
        "OMNIGENT_FEATURES": "factory",
        "OMNIGENT_SKIP_WEB_UI": "true",
    }
    log = (tmp_path / "server.log").open("w")
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "omnigent.cli",
            "server",
            "--port",
            str(port),
            "--database-uri",
            db_uri,
            "--artifact-location",
            str(tmp_path / "artifacts"),
        ],
        env=env,
        cwd=tmp_path,
        stdout=log,
        stderr=subprocess.STDOUT,
    )
    base_url = f"http://127.0.0.1:{port}"
    try:
        deadline = time.monotonic() + HEALTH_TIMEOUT_S
        while True:
            if process.poll() is not None:
                raise RuntimeError((tmp_path / "server.log").read_text()[-4000:])
            try:
                if httpx.get(f"{base_url}/health", timeout=2).status_code == 200:
                    break
            except httpx.TransportError:
                pass
            if time.monotonic() > deadline:
                raise RuntimeError("server did not start")
            time.sleep(0.25)
        served = Server(base_url, db_uri)
        yield served
        served.http.close()
    finally:
        process.terminate()
        try:
            process.wait(timeout=15)
        except subprocess.TimeoutExpired:
            process.kill()
        log.close()


def _session_in(server: Server, project_id: str) -> dict[str, str]:
    """A session filed in *project_id*, and the headers its tool bridge sends."""
    created = server.http.post(
        "/v1/sessions",
        data={"metadata": json.dumps({"title": "front desk", "project_id": project_id})},
        files={"bundle": ("agent.tar.gz", build_agent_bundle(name="omni"), "application/gzip")},
    )
    assert created.status_code == 201, created.text
    session_id = created.json()["session_id"]
    conversations = SqlAlchemyConversationStore(server.db_uri)
    conv = conversations.get_conversation(session_id)
    assert conv is not None and conv.project_id == project_id, conv
    token = secrets.token_urlsafe(16)
    conversations.set_runner_id(session_id, token_bound_runner_id(token))
    return {"X-Omnigent-Session-Id": session_id, RUNNER_TUNNEL_TOKEN_HEADER: token}


def _tool(server: Server, session: dict[str, str], name: str, **arguments: Any) -> str:
    response = server.http.post(
        "/v1/factory/mcp",
        headers=session,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        },
    )
    assert response.status_code == 200, response.text
    result = response.json()["result"]
    assert not result.get("isError"), result
    return str(result["content"][0]["text"])


def _refused(server: Server, session: dict[str, str], name: str, **arguments: Any) -> str:
    response = server.http.post(
        "/v1/factory/mcp",
        headers=session,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        },
    )
    assert response.status_code == 200, response.text
    result = response.json()["result"]
    assert result.get("isError"), result
    return str(result["content"][0]["text"])


def _mandate(server: Server, project_id: str) -> str:
    settings = server.http.get(f"/v1/projects/{project_id}/factory")
    assert settings.status_code == 200, settings.text
    return settings.json()["mandate"]


def test_the_agent_writes_its_mandate_and_its_owner_undoes_it(server: Server) -> None:
    created = server.http.post(
        "/v1/projects",
        json={
            "name": "Omni",
            "config": {"omni_agent": {"v": 1, "instructions": "Help with releases."}},
        },
    )
    assert created.status_code == 200, created.text
    agent = created.json()["id"]
    activated = server.http.post(f"/v1/omni-agents/{agent}/activate")
    assert activated.status_code == 200, activated.text
    assert _mandate(server, agent) == "Help with releases."

    # The agent's front session edits its mandate, and it applies at once.
    front = _session_in(server, agent)
    _tool(
        server,
        front,
        MANDATE_TOOL_NAME,
        operation="add_section",
        section="On-call",
        text="Help with on-call.",
    )
    edited = _mandate(server, agent)
    assert "Help with releases." in edited and "Help with on-call." in edited, edited
    # A proposal isn't a second way in: the server refuses it on an agent's board.
    refusal = _refused(server, front, "mandate_propose", text="Only on-call.")
    assert MANDATE_TOOL_NAME in refusal, refusal
    assert _mandate(server, agent) == edited
    waiting = server.http.get(f"/v1/projects/{agent}/factory/mandate-proposals")
    assert waiting.json()["items"] == []

    # The history shows the change, who made it, and the text it replaced.
    history = server.http.get(f"/v1/projects/{agent}/factory/mandate-history").json()
    assert history["kept"] is True
    change, baseline = history["items"]
    assert (change["via"], change["session_id"]) == ("session", front["X-Omnigent-Session-Id"])
    assert (baseline["via"], baseline["text"]) == ("baseline", "Help with releases.")

    # The owner, a Manager, undoes it.
    undone = server.http.post(
        f"/v1/projects/{agent}/factory/mandate-history/restore",
        json={"revision_id": baseline["id"]},
    )
    assert undone.status_code == 200, undone.text
    assert _mandate(server, agent) == "Help with releases."
    newest = server.http.get(f"/v1/projects/{agent}/factory/mandate-history").json()["items"][0]
    assert (newest["via"], newest["restored_from"]) == ("restore", baseline["id"])

    # A session on an ordinary Factory project still only proposes.
    # A managed runtime, so turning Factory on needs no connected host.
    ordinary = server.http.post(
        "/v1/projects", json={"name": "Payments", "config": {"host_type": "managed"}}
    )
    assert ordinary.status_code == 200, ordinary.text
    board = ordinary.json()["id"]
    enabled = server.http.put(f"/v1/projects/{board}/factory", json={"enabled": True})
    assert enabled.status_code == 200, enabled.text
    lead = _session_in(server, board)
    proposed = _tool(server, lead, "mandate_propose", text="Ship weekly.")
    assert "data for review" in proposed
    assert _mandate(server, board) == ""
    waiting = server.http.get(f"/v1/projects/{board}/factory/mandate-proposals")
    assert len(waiting.json()["items"]) == 1
    assert server.http.get(f"/v1/projects/{board}/factory/mandate-history").json() == {
        "kept": False,
        "items": [],
    }
    # Its session can't reach the agent's mandate either: tools act on its own project.
    assert _mandate(server, agent) == "Help with releases."


def test_a_new_agents_first_chat_writes_its_mandate_and_settings_reads_it(server: Server) -> None:
    """An agent made by name alone, as the web app makes one, writes its own mandate from
    its first chat: that chat turns the board on, so it has the tool and the history."""
    made = server.http.post("/v1/omni-agents", json={"name": "On-call helper"})
    assert made.status_code == 200, made.text
    agent = made.json()
    project = agent["project_id"]

    session = _session_in(server, project)
    listed = server.http.post(
        "/v1/factory/mcp",
        headers=session,
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
    )
    assert listed.status_code == 200, listed.text
    offered = {tool["name"] for tool in listed.json()["result"]["tools"]}
    assert MANDATE_TOOL_NAME in offered and "mandate_propose" not in offered, offered

    _tool(
        server,
        session,
        MANDATE_TOOL_NAME,
        operation="add_section",
        section="Paging",
        text="Page the owner before paging others.",
    )
    # Settings reads the agent's instructions, which are its mandate once the board is on.
    read = server.http.get(f"/v1/omni-agents/{agent['id']}")
    assert "Page the owner before paging others." in read.json()["instructions"]
    history = server.http.get(f"/v1/projects/{project}/factory/mandate-history").json()
    assert history["kept"] is True
    assert [item["via"] for item in history["items"]] == ["session", "baseline"]
