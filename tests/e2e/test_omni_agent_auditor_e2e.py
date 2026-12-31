"""An Omni Agent's auditor runs review passes on a real server.

Starts a real ``omnigent server`` subprocess with the pass interval shortened through
``OMNIGENT_AUDITOR_PASS_SECONDS``, so the pass loop ticks every second. No LLM is involved.
Activating the agent provisions the auditor role. The first look records the time; once an
interval has passed, a scheduled pass on an agent with no activity only advances the time, and
no auditor session starts. Delivery of a pass is covered in-process by the server auditor tests.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from omnigent.factory.identity_store import AUDITOR_IDENTITY_UUID, SqlAlchemyProjectIdentityStore
from omnigent.factory.project_settings import AUDIT_LAST_PASS_SETTING
from omnigent.omni_agents.auditor import AUDITOR_NAME
from omnigent.planes.project_records import factory_settings
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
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


def test_the_auditor_is_provisioned_and_a_quiet_agent_gets_no_session(server: Server) -> None:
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

    # Nothing has happened on the agent, so each scheduled pass only advances the recorded
    # time and no session starts: an idle agent costs no model turns.
    projects = SqlAlchemyProjectStore(server.db_uri)

    def recorded() -> Any:
        project = projects.get_for_access([agent]).get(agent)
        assert project is not None
        return factory_settings(project.config).get(AUDIT_LAST_PASS_SETTING)

    first = recorded()
    deadline = time.monotonic() + _WAIT_S
    while recorded() == first:
        if time.monotonic() > deadline:
            raise AssertionError("the quiet agent's pass time didn't advance")
        time.sleep(0.25)
    auditor = identities.get_identity(agent, AUDITOR_IDENTITY_UUID)
    assert auditor is not None and auditor.active_session_id is None
