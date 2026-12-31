"""Real-server E2E: deleting an Omni Agent archives what it owns, and restore brings it back.

A real ``omnigent`` server with Factory on and a real host daemon. The agent gets a board
(opening its thread turns it on), a thread chat, an automation and a memory entry, and it
makes a private agent of its own. Deleting it archives the chat, pauses the automation so
it stops firing, turns the board off so its memory can't be read, and takes both agents
off the Agents list. Restoring it brings all of that back.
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

_THREAD_LABEL = "omni_agent_thread"
# Far enough off that the schedule never comes due during the test.
_NEVER_DUE_RULE = "FREQ=YEARLY;BYMONTH=2;BYMONTHDAY=29;BYHOUR=0;BYMINUTE=0"
_MEMORY_PATH = "/project/decisions/ship-day"


@dataclass(frozen=True)
class _Env:
    client: httpx.Client
    host_id: str
    agent_id: str
    workspace: Path


@pytest.fixture(scope="module")
def env(tmp_path_factory: pytest.TempPathFactory) -> Iterator[_Env]:
    root = tmp_path_factory.mktemp("omni_agent_delete_e2e")
    workspace = root / "workspace"
    workspace.mkdir()
    agent_yaml = root / "agent.yaml"
    agent_yaml.write_text(
        yaml.safe_dump(
            {
                "name": "omni-agent-delete-e2e",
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
        resp = client.get("/v1/agents")
        assert resp.status_code == 200, resp.text
        agent_id = next(
            a["id"] for a in resp.json()["data"] if a["name"] == "omni-agent-delete-e2e"
        )
        yield _Env(client=client, host_id=host.host_id, agent_id=agent_id, workspace=workspace)


def _ok(response: httpx.Response) -> Any:
    assert response.status_code in (200, 201), (response.request.url, response.text)
    return response.json()


def _start_chat(env: _Env, project_id: str, labels: dict[str, str]) -> str:
    resp = env.client.post(
        "/v1/sessions",
        json={
            "agent_id": env.agent_id,
            "host_id": env.host_id,
            "workspace": str(env.workspace),
            "project_id": project_id,
            "labels": labels,
            "initial_items": [],
        },
    )
    assert resp.status_code == 201, resp.text
    return str(resp.json()["id"])


def _agent_ids(client: httpx.Client) -> set[str]:
    return {agent["id"] for agent in _ok(client.get("/v1/omni-agents"))["data"]}


def _automation_ids(client: httpx.Client) -> set[str]:
    return {task["id"] for task in _ok(client.get("/v1/scheduled-tasks"))["scheduled_tasks"]}


def test_delete_archives_an_agent_and_restore_brings_it_back(env: _Env) -> None:
    client = env.client
    agent = _ok(client.post("/v1/omni-agents", json={"name": "Release desk"}))
    # Opening the thread turns the agent's board on, as the first visit does.
    _ok(client.get(f"/v1/omni-agents/{agent['id']}/thread"))
    chat = _start_chat(env, agent["id"], {_THREAD_LABEL: agent["id"]})
    made = _ok(
        client.post("/v1/omni-agents", json={"name": "Hotfixes", "created_by": agent["id"]})
    )
    task = _ok(
        client.post(
            "/v1/scheduled-tasks",
            json={
                "name": "Morning check",
                "prompt": "Anything new on the release?",
                "rrule": _NEVER_DUE_RULE,
                "agent_id": env.agent_id,
                "host_id": env.host_id,
                "workspace": str(env.workspace),
                "omni_agent_id": agent["id"],
            },
        )
    )
    _ok(
        client.put(
            f"/v1/projects/{agent['id']}/memory/entry",
            json={"path": _MEMORY_PATH, "text": "Ship on Tuesdays."},
        )
    )

    preview = _ok(client.get(f"/v1/omni-agents/{agent['id']}/deletion"))
    assert preview["sessions"] >= 1
    assert preview["automations"] == 1
    assert [entry["name"] for entry in preview["agents"]] == ["Hotfixes"]

    deleted = _ok(client.delete(f"/v1/omni-agents/{agent['id']}"))
    assert deleted["deleted_at"] is not None
    assert not {agent["id"], made["id"]} & _agent_ids(client)
    assert client.get(f"/v1/omni-agents/{agent['id']}").status_code == 404
    assert [entry["id"] for entry in _ok(client.get("/v1/omni-agents/deleted"))["data"]] == [
        agent["id"]
    ]
    assert _ok(client.get(f"/v1/sessions/{chat}"))["archived"] is True
    assert _ok(client.get(f"/v1/scheduled-tasks/{task['id']}"))["state"] == "paused"
    # It leaves the Automations list with its agent.
    assert task["id"] not in _automation_ids(client)
    # A deleted agent's automation doesn't fire, even on Run now.
    assert client.post(f"/v1/scheduled-tasks/{task['id']}/run").status_code == 409
    memory = client.get(f"/v1/projects/{agent['id']}/memory/entry", params={"path": _MEMORY_PATH})
    assert memory.status_code != 200

    restored = _ok(client.post(f"/v1/omni-agents/{agent['id']}/restore"))
    assert restored["deleted_at"] is None
    assert {agent["id"], made["id"]} <= _agent_ids(client)
    assert _ok(client.get("/v1/omni-agents/deleted"))["data"] == []
    assert _ok(client.get(f"/v1/sessions/{chat}"))["archived"] is False
    assert _ok(client.get(f"/v1/scheduled-tasks/{task['id']}"))["state"] == "active"
    assert task["id"] in _automation_ids(client)
    entry = _ok(
        client.get(f"/v1/projects/{agent['id']}/memory/entry", params={"path": _MEMORY_PATH})
    )
    assert entry["text"] == "Ship on Tuesdays."
    assert _ok(client.get(f"/v1/omni-agents/{agent['id']}/thread"))["conversation_id"] == chat

    # Deleting for good takes what archiving covers, with no way back, and frees the name.
    purged = _ok(client.post(f"/v1/omni-agents/{agent['id']}/purge"))
    assert purged["deleted"] is True
    assert not {agent["id"], made["id"]} & _agent_ids(client)
    assert _ok(client.get("/v1/omni-agents/deleted"))["data"] == []
    assert client.post(f"/v1/omni-agents/{agent['id']}/restore").status_code == 404
    assert client.get(f"/v1/sessions/{chat}").status_code == 404
    assert client.get(f"/v1/scheduled-tasks/{task['id']}").status_code == 404
    again = _ok(client.post("/v1/omni-agents", json={"name": agent["name"]}))
    assert again["id"] != agent["id"]


def test_omni_cant_be_deleted(env: _Env) -> None:
    response = env.client.delete("/v1/omni-agents/omni")
    assert response.status_code == 400, response.text
    listed = _ok(env.client.get("/v1/omni-agents"))["data"]
    assert listed[0]["builtin"] == "omni"
