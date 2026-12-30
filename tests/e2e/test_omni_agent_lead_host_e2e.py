"""E2E: an Omni Agent activated before a host is saved starts a live Lead once one is saved.

A real ``omnigent`` server with Factory on and a real host daemon. The agent is activated
while its project has no host, then a host is saved for it and its Lead is started again.
The Lead must start on the saved host, not on a session the first start left behind.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml

from tests._helpers.host import isolated_host
from tests._helpers.live_server import isolated_local_server

_LEAD = "orchestrator"


@dataclass(frozen=True)
class _Env:
    client: httpx.Client
    host_id: str
    workspace: Path


@pytest.fixture(scope="module")
def env(tmp_path_factory: pytest.TempPathFactory) -> Iterator[_Env]:
    root = tmp_path_factory.mktemp("omni_agent_lead_host_e2e")
    workspace = root / "workspace"
    workspace.mkdir()
    agent_yaml = root / "agent.yaml"
    agent_yaml.write_text(
        yaml.safe_dump(
            {
                "name": "omni-agent-lead-host-e2e",
                "prompt": "You are a terse assistant.",
                "executor": {"harness": "claude-sdk", "model": "claude-sonnet-4-20250514"},
            }
        ),
        encoding="utf-8",
    )
    with (
        isolated_local_server(
            root / "server",
            extra_args=["--agent", str(agent_yaml)],
            env={"OMNIGENT_FEATURES": "factory"},
        ) as url,
        httpx.Client(base_url=url, trust_env=False, timeout=60.0) as client,
        isolated_host(root / "host", url) as host,
    ):
        host.wait_online(client, timeout=45.0, poll_interval=0.2, require_readiness=False)
        yield _Env(client=client, host_id=host.host_id, workspace=workspace)


def _ok(response: httpx.Response) -> Any:
    assert response.status_code in (200, 201), (response.request.url, response.text)
    return response.json()


def _lead(client: httpx.Client, project_id: str) -> dict[str, Any]:
    identities = _ok(client.get(f"/v1/projects/{project_id}/identities"))
    rows = identities["data"] if isinstance(identities, dict) else identities
    return next(row for row in rows if row["id"] == _LEAD)


def _start_lead(client: httpx.Client, project_id: str) -> httpx.Response:
    return client.post(f"/v1/projects/{project_id}/identities/{_LEAD}/session")


def test_a_lead_started_before_a_host_is_saved_starts_live_on_the_saved_host(env: _Env) -> None:
    client = env.client
    agent = _ok(client.post("/v1/omni-agents", json={"name": "Host desk"}))
    project_id = _ok(client.post(f"/v1/omni-agents/{agent['id']}/activate"))["id"]

    # No host is saved yet, so the Lead isn't started on a session that can't run.
    early = _start_lead(client, project_id)
    assert early.status_code == 400, early.text
    assert early.json()["error"]["code"] == "factory_role_agent_required", early.text
    assert _lead(client, project_id)["active_session_id"] is None

    # Save the host for the agent, then start the Lead: it starts on that host.
    project = _ok(client.get(f"/v1/projects/{project_id}"))
    config = {**project["config"], "host_id": env.host_id, "workspace": str(env.workspace)}
    _ok(client.patch(f"/v1/projects/{project_id}", json={"config": config}))
    started = _ok(_start_lead(client, project_id))
    assert started["created"] is True, started
    session = _ok(
        client.get(f"/v1/sessions/{started['session_id']}", params={"include_items": "false"})
    )
    assert session["host_id"] == env.host_id, session
    assert session["labels"].get("omnigent.startup") != "failed", session

    # A healthy Lead on its host is resumed, not replaced.
    again = _ok(_start_lead(client, project_id))
    assert again["session_id"] == started["session_id"], again
    assert again["created"] is False, again
