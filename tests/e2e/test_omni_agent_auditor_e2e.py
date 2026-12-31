"""An Omni Agent's auditor runs review passes on a real server.

Starts a real ``omnigent server`` subprocess with the pass interval shortened through
``OMNIGENT_AUDITOR_PASS_SECONDS``, so the pass loop ticks every second. No LLM is involved.
Activating the agent provisions the auditor role; the first look at the agent only records
the time, and once an interval has passed the pass loop starts the auditor's one session.
The pass itself is not checked here: the harness runs no runner, so a pass to the new session
is deferred, and delivery is covered in-process by the server auditor tests.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

from omnigent.factory.identity_store import AUDITOR_IDENTITY_UUID, SqlAlchemyProjectIdentityStore
from omnigent.omni_agents.auditor import AUDITOR_NAME
from omnigent.stores.conversation_store import PROJECT_IDENTITY_LABEL_KEY
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from tests._helpers.live_server import find_free_port
from tests.e2e.helpers import HEALTH_TIMEOUT_S
from tests.e2e.test_omni_agent_mandate_history_e2e import Server

REPO_ROOT = Path(__file__).resolve().parents[2]
_WAIT_S = 60.0
_PASS_SECONDS = "1"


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
        "OMNIGENT_AUDITOR_PASS_SECONDS": _PASS_SECONDS,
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


def test_the_auditor_is_provisioned_and_its_pass_loop_starts_its_session(server: Server) -> None:
    created = server.http.post(
        "/v1/projects",
        json={
            "name": "Omni",
            "config": {
                "omni_agent": {"v": 1, "instructions": "Make code changes for me."},
                "host_type": "managed",
            },
        },
    )
    assert created.status_code == 200, created.text
    agent = created.json()["id"]
    activated = server.http.post(f"/v1/omni-agents/{agent}/activate")
    assert activated.status_code == 200, activated.text

    identities = SqlAlchemyProjectIdentityStore(server.db_uri)
    auditor = identities.get_identity(agent, AUDITOR_IDENTITY_UUID)
    assert auditor is not None and auditor.name == AUDITOR_NAME

    # The loop starts the auditor's session on the first pass that is due, so it waits for the
    # interval after its first look at the agent.
    deadline = time.monotonic() + _WAIT_S
    session_id = None
    while session_id is None:
        auditor = identities.get_identity(agent, AUDITOR_IDENTITY_UUID)
        session_id = auditor.active_session_id if auditor is not None else None
        if time.monotonic() > deadline:
            raise AssertionError("the auditor's session didn't start")
        time.sleep(0.25)

    conversations = SqlAlchemyConversationStore(server.db_uri)
    session = conversations.get_conversation(session_id)
    assert session is not None
    assert session.labels.get(PROJECT_IDENTITY_LABEL_KEY) == AUDITOR_IDENTITY_UUID
