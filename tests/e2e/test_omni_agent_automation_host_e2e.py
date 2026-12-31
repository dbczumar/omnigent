"""E2E: a new-session automation aimed at an Omni Agent runs where the agent's chat runs.

A real ``omnigent`` server with Factory on and two real host daemons. The agent's chat
runs on host A, in a folder holding a file the automation reads. An automation made the
way New automation makes it names the agent but no host or workspace. Its run must start
on host A in the chat's folder, not on the less busy host B in a same-named empty folder.
When the agent's host is offline, the run fails with that reason and starts nowhere else.

No model runs a turn, so no LLM credentials are needed.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml

from omnigent.server.auth import LEVEL_OWNER, RESERVED_USER_LOCAL
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.permission_store.sqlalchemy_store import SqlAlchemyPermissionStore
from tests._helpers.host import Host, isolated_host
from tests._helpers.live_server import isolated_local_server

pytestmark = pytest.mark.timeout(300)


@dataclass(frozen=True)
class _Env:
    client: httpx.Client
    url: str
    root: Path
    db_uri: str
    host_a: Host
    host_b: Host


@pytest.fixture(scope="module")
def env(tmp_path_factory: pytest.TempPathFactory) -> Iterator[_Env]:
    root = tmp_path_factory.mktemp("omni_agent_automation_host_e2e")
    agent_yaml = root / "agent.yaml"
    agent_yaml.write_text(
        yaml.safe_dump(
            {
                "name": "omni-agent-automation-host-e2e",
                "prompt": "You are a terse assistant.",
                "executor": {"harness": "openai-agents", "model": "gpt-5.4"},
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
        isolated_host(root / "host-a", url) as host_a,
        isolated_host(root / "host-b", url) as host_b,
    ):
        for host in (host_a, host_b):
            host.wait_online(client, timeout=45.0, poll_interval=0.2, require_readiness=False)
        yield _Env(
            client=client,
            url=url,
            root=root,
            db_uri=f"sqlite:///{root / 'server' / 'chat.db'}",
            host_a=host_a,
            host_b=host_b,
        )


def _ok(response: httpx.Response) -> Any:
    assert response.status_code in (200, 201, 202), (response.request.url, response.text)
    return response.json()


def _reading_folder(host: Host) -> Path:
    """An agent folder on *host* holding the file the automation reads."""
    folder = host.home / "omni-agents" / f"reader-{uuid.uuid4().hex[:8]}"
    folder.mkdir(parents=True)
    (folder / "reading-list.md").write_text("- Designing Data-Intensive Applications\n")
    return folder


def _agent_with_chat(env: _Env, host_id: str, folder: Path) -> tuple[str, str]:
    """A new agent whose chat is running on *host_id* in *folder*: its id and chat's id."""
    client = env.client
    agent = _ok(client.post("/v1/omni-agents", json={"name": f"Reader {uuid.uuid4().hex[:6]}"}))
    project_id = _ok(client.post(f"/v1/omni-agents/{agent['id']}/activate"))["id"]
    # The chat as the app stores it: on the host, in the agent's folder, owned by its person.
    conversations = SqlAlchemyConversationStore(env.db_uri)
    chat = conversations.create_conversation(
        title="Chat",
        agent_id=_server_agent_id(client),
        project_id=project_id,
        host_id=host_id,
        workspace=str(folder),
    )
    # Running, so its host counts as the busier one and any-host placement goes elsewhere.
    conversations.set_session_live_status(chat.id, "running")
    permissions = SqlAlchemyPermissionStore(env.db_uri)
    permissions.ensure_user(RESERVED_USER_LOCAL)
    permissions.grant(RESERVED_USER_LOCAL, chat.id, LEVEL_OWNER)
    claimed = _ok(
        client.put(f"/v1/omni-agents/{agent['id']}/thread", json={"conversation_id": chat.id})
    )
    assert claimed["conversation_id"] == chat.id, claimed
    return agent["id"], chat.id


def _server_agent_id(client: httpx.Client) -> str:
    agents = _ok(client.get("/v1/agents"))
    rows = agents["data"] if isinstance(agents, dict) else agents
    return next(row["id"] for row in rows if row["name"] == "omni-agent-automation-host-e2e")


def _new_session_automation(client: httpx.Client, agent_id: str) -> str:
    """An automation made the way New automation makes it: the agent, no host or workspace."""
    task = _ok(
        client.post(
            "/v1/scheduled-tasks",
            json={
                "name": f"Reading list {uuid.uuid4().hex[:6]}",
                "prompt": "Read reading-list.md and reply with one line naming its first book.",
                "rrule": "FREQ=DAILY;BYHOUR=9;BYMINUTE=0",
                "session_mode": "new",
                "agent_id": _server_agent_id(client),
                "omni_agent_id": agent_id,
            },
        )
    )
    assert task["host_id"] is None and task["workspace"] is None, task
    return task["id"]


def _run_now(client: httpx.Client, task_id: str) -> dict[str, Any]:
    """Run *task_id* now; its run once it has a session or has ended."""
    _ok(client.post(f"/v1/scheduled-tasks/{task_id}/run"))
    deadline = time.monotonic() + 90.0
    while True:
        runs = _ok(client.get(f"/v1/scheduled-tasks/{task_id}/runs"))["runs"]
        if runs and (
            runs[0]["conversation_id"]
            or runs[0]["status"] not in ("scheduled", "starting", "running")
        ):
            return runs[0]
        assert time.monotonic() < deadline, f"no run of {task_id} started in 90s: {runs}"
        time.sleep(0.25)


def _run_session(client: httpx.Client, run: dict[str, Any]) -> dict[str, Any]:
    assert run["conversation_id"], (run["status"], run["error_code"], run["error_detail"])
    return _ok(
        client.get(f"/v1/sessions/{run['conversation_id']}", params={"include_items": "false"})
    )


def test_a_new_session_automation_runs_on_its_agents_host_and_folder(env: _Env) -> None:
    folder = _reading_folder(env.host_a)
    agent_id, _chat = _agent_with_chat(env, env.host_a.host_id, folder)
    task_id = _new_session_automation(env.client, agent_id)

    session = _run_session(env.client, _run_now(env.client, task_id))

    # The chat makes host A the busier one, so picking any connected host would choose B.
    assert session["host_id"] == env.host_a.host_id, (session["host_id"], env.host_b.host_id)
    assert session["workspace"] == str(folder), session["workspace"]


def test_a_chat_on_a_removed_host_leaves_the_run_to_the_agents_saved_host(env: _Env) -> None:
    folder = _reading_folder(env.host_a)
    removed_host = uuid.uuid4().hex  # Never registered, as a host that was removed.
    agent_id, _chat = _agent_with_chat(env, removed_host, folder)
    project = _ok(env.client.get(f"/v1/projects/{agent_id}"))
    config = {**project["config"], "host_id": env.host_a.host_id, "workspace": str(folder)}
    _ok(env.client.patch(f"/v1/projects/{agent_id}", json={"config": config}))
    task_id = _new_session_automation(env.client, agent_id)

    session = _run_session(env.client, _run_now(env.client, task_id))

    # Host A is busier, so picking any connected host would choose B.
    assert session["host_id"] == env.host_a.host_id, (session["host_id"], env.host_b.host_id)
    assert session["workspace"] == str(folder), session["workspace"]


def test_a_run_whose_agents_host_is_offline_fails_and_starts_nowhere_else(env: _Env) -> None:
    with isolated_host(env.root / f"host-c-{uuid.uuid4().hex[:6]}", env.url) as host_c:
        host_c.wait_online(env.client, timeout=45.0, poll_interval=0.2, require_readiness=False)
        agent_id, _chat = _agent_with_chat(env, host_c.host_id, _reading_folder(host_c))
    task_id = _new_session_automation(env.client, agent_id)

    run = _run_now(env.client, task_id)

    assert run["status"] == "failed", run
    assert run["error_code"] == "host_offline", run
    assert host_c.host_id in (run["error_detail"] or ""), run
    assert run["conversation_id"] is None, run
