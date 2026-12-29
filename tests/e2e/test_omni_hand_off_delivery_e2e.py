"""E2E: a task Omni hands to another agent arrives in that agent's thread and starts a turn.

A real ``omnigent server`` and host, with a scripted model. Omni's chat calls
``omni_task_record`` through the MCP gateway a native harness uses; nothing else sends the
request, so the receiving thread hears of it only if the tool delivers it.
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml

from omnigent.factory.milestones import STUCK_LABEL
from omnigent.runner.identity import (
    ORCHESTRATION_SOURCE_HEADER,
    RUNNER_TUNNEL_TOKEN_HEADER,
    token_bound_runner_id,
)
from omnigent.server.auth import LEVEL_OWNER
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.permission_store.sqlalchemy_store import SqlAlchemyPermissionStore
from tests._helpers.live_server import terminate_process
from tests._helpers.polling import poll_until
from tests._helpers.server_runner import server_runner
from tests._helpers.session import bundle_files, post_session_bundle
from tests.e2e.conftest import configure_mock_llm, get_mock_requests

_REPO = Path(__file__).resolve().parents[2]
_TITLE = "Fix the flaky export test"
_ACK = "Filed it as T-1 on my board."


def _spec(mock: str) -> dict[str, Any]:
    return {
        "name": "hand-off",
        "prompt": "Reply briefly.",
        "executor": {
            "harness": "openai-agents",
            "model": "gpt-4o",
            "auth": {"type": "api_key", "api_key": "mock-key", "base_url": f"{mock}/v1"},
        },
    }


def _omni_chat(db_uri: str, omni_id: str, owner: str, agent_id: str) -> dict[str, str]:
    """Headers of the owner's chat with Omni, as its runner calls tools."""
    conversations = SqlAlchemyConversationStore(db_uri)
    chat = conversations.create_conversation(title="Omni", agent_id=agent_id, project_id=omni_id)
    permissions = SqlAlchemyPermissionStore(db_uri)
    permissions.ensure_user(owner)
    permissions.grant(owner, chat.id, LEVEL_OWNER)
    token = f"runner-{uuid.uuid4().hex}"
    conversations.set_runner_id(chat.id, token_bound_runner_id(token))
    # Headerless requests are the local owner, who runs the host.
    return {
        ORCHESTRATION_SOURCE_HEADER: chat.id,
        RUNNER_TUNNEL_TOKEN_HEADER: token,
    }


async def _call(
    client: httpx.AsyncClient, chat: dict[str, str], tool: str, **arguments: Any
) -> tuple[bool, Any]:
    """Call *tool* from *chat* through the gateway its harness uses: failed, and its output."""
    response = await client.post(
        "/v1/factory/mcp",
        headers={
            "X-Omnigent-Session-Id": chat[ORCHESTRATION_SOURCE_HEADER],
            RUNNER_TUNNEL_TOKEN_HEADER: chat[RUNNER_TUNNEL_TOKEN_HEADER],
        },
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": tool, "arguments": arguments},
        },
    )
    assert response.status_code == 200, response.text
    assert "result" in response.json(), response.text
    result = response.json()["result"]
    text = result["content"][0]["text"]
    return bool(result.get("isError")), text if result.get("isError") else json.loads(text)


@pytest.mark.timeout(300)
async def test_a_hand_off_to_a_new_agent_starts_a_turn_in_its_thread(
    tmp_path: Path, isolated_mock_llm_server_url: str
) -> None:
    mock = isolated_mock_llm_server_url
    env = {
        "OMNIGENT_FEATURES": "factory,memory",
        "OPENAI_API_KEY": "mock-key",
        "OPENAI_BASE_URL": f"{mock}/v1",
        "OMNIGENT_SKIP_ONBOARD": "1",
        "OMNIGENT_NO_UPDATE_CHECK": "1",
        "OMNIGENT_DISABLE_CATALOG_LOOKUP": "1",
    }
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    with server_runner(tmp_path / "stack", workspace=workspace, server_env=env) as stack:
        stack.start_host(env=env, cwd=workspace)
        with httpx.Client(base_url=stack.base_url, timeout=60, trust_env=False) as owner:
            poll_until(
                lambda: any(
                    host.get("status") == "online"
                    for host in owner.get("/v1/hosts").json().get("hosts", [])
                ),
                timeout_s=45,
            )
            # A real session on the host, for an agent the threads it starts can run.
            created = post_session_bundle(
                owner.post,
                "/v1/sessions",
                bundle_files({"agent.yaml": yaml.safe_dump(_spec(mock)).encode()}),
                metadata={"host_id": stack.host_id, "workspace": str(workspace)},
            )
            assert created.status_code in (200, 201), created.text
            agent_id = owner.get(f"/v1/sessions/{created.json()['session_id']}").json()["agent_id"]
            agents = owner.get("/v1/omni-agents")
            assert agents.status_code == 200, agents.text
            omni = agents.json()["data"][0]
            assert omni["builtin"] == "omni", omni
            person = omni["owner"]
            activated = owner.post(f"/v1/omni-agents/{omni['id']}/activate")
            assert activated.status_code == 200, activated.text

        chat = _omni_chat(stack.database_uri, omni["id"], person, agent_id)
        configure_mock_llm(mock, [{"text": _ACK}], match=_TITLE)
        async with httpx.AsyncClient(
            base_url=stack.base_url, timeout=60, trust_env=False
        ) as client:
            failed, made = await _call(
                client, chat, "omni_agent_create", name="Builder", description="Builds things"
            )
            assert not failed, made
            # Its launch defaults put its threads on the host, as its Settings would.
            agent = (await client.get(f"/v1/projects/{made['id']}")).json()
            placed = await client.patch(
                f"/v1/projects/{made['id']}",
                json={
                    "config": {
                        **agent["config"],
                        "host_id": stack.host_id,
                        "workspace": str(workspace),
                        "agent_id": agent_id,
                    }
                },
            )
            assert placed.status_code == 200, placed.text
            failed, task = await _call(
                client,
                chat,
                "omni_task_record",
                title=_TITLE,
                handed_to=made["id"],
                why="you asked for Builder",
            )
            assert not failed, task
            thread = task["handed_to"]["session_id"]

        def items() -> list[dict[str, Any]]:
            with httpx.Client(base_url=stack.base_url, timeout=60, trust_env=False) as owner:
                page = owner.get(f"/v1/sessions/{thread}/items", params={"limit": 100})
                page.raise_for_status()
                return page.json()["data"]

        # The request is the thread's first message, from Omni's chat.
        poll_until(items, timeout_s=30)
        first = items()[0]
        text = json.dumps(first)
        assert first["type"] == "message" and first["role"] == "user", first
        assert f"[Message from session {chat[ORCHESTRATION_SOURCE_HEADER]}]" in text, text
        assert _TITLE in text and f"{task['reference']}" in text, text
        # And a turn runs there: the model is asked, and its answer lands in the thread.
        poll_until(
            lambda: any(_TITLE in json.dumps(r) for r in get_mock_requests(mock)), timeout_s=120
        )
        poll_until(lambda: _ACK in json.dumps(items()), timeout_s=120)
        assert task["delivered"] is True, task
        assert "to Builder" in task["reply"] and "Tracking" not in task["reply"], task

        with httpx.Client(base_url=stack.base_url, timeout=60, trust_env=False) as owner:
            ticket = owner.get(f"/v1/projects/{omni['id']}/tickets/{task['id']}")
            assert ticket.status_code == 200, ticket.text
            assert STUCK_LABEL not in {label["key"] for label in ticket.json()["labels"]}
            # The task's activity says where the request went.
            events = owner.get(
                f"/v1/projects/{omni['id']}/tickets/{task['id']}/events", params={"limit": 100}
            )
            assert events.status_code == 200, events.text
            lines = [event["payload"].get("text", "") for event in events.json()["data"]]
            assert any(line.startswith("Sent to Builder's thread: ") for line in lines), lines
            # Omni's Tasks tab says who has it, and that they've started.
            listed = owner.get("/v1/factory/tasks", params={"project": omni["id"]})
            assert listed.status_code == 200, listed.text
            row = next(entry for entry in listed.json()["data"] if entry["id"] == task["id"])
            assert row["hand_off"]["agent"] == "Builder", row
            assert row["hand_off"]["session_id"] == thread, row
            assert row["hand_off"]["started"] is True and row["stuck"] is False, row


_SECOND_TITLE = "Tidy the usage chart legend"
_SECOND_ACK = "Filed it as T-2 on my board."


@pytest.mark.timeout(540)
@pytest.mark.parametrize("host_restarts", [False, True], ids=["host-up", "host-restarts"])
async def test_a_hand_off_after_the_threads_runner_stopped_still_starts_a_turn(
    tmp_path: Path, isolated_mock_llm_server_url: str, host_restarts: bool
) -> None:
    """A thread whose runner exited while its host stayed up still takes the next hand-off.

    That's the usual state of an agent's thread an hour after its last turn, or after its
    host restarted: the request was saved but no runner was started to run it.
    """
    mock = isolated_mock_llm_server_url
    config = tmp_path / "config"
    config.mkdir()
    # The runner exits soon after its turn, as an idle one does after an hour.
    config.joinpath("config.yaml").write_text(json.dumps({"runner": {"idle_timeout_s": 3}}))
    env = {
        "OMNIGENT_FEATURES": "factory,memory",
        "OPENAI_API_KEY": "mock-key",
        "OPENAI_BASE_URL": f"{mock}/v1",
        "OMNIGENT_SKIP_ONBOARD": "1",
        "OMNIGENT_NO_UPDATE_CHECK": "1",
        "OMNIGENT_DISABLE_CATALOG_LOOKUP": "1",
    }
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    with server_runner(tmp_path / "stack", workspace=workspace, server_env=env) as stack:
        stack.start_host(env={**env, "OMNIGENT_CONFIG_HOME": str(config)}, cwd=workspace)
        with httpx.Client(base_url=stack.base_url, timeout=60, trust_env=False) as owner:
            poll_until(
                lambda: any(
                    host.get("status") == "online"
                    for host in owner.get("/v1/hosts").json().get("hosts", [])
                ),
                timeout_s=45,
            )
            created = post_session_bundle(
                owner.post,
                "/v1/sessions",
                bundle_files({"agent.yaml": yaml.safe_dump(_spec(mock)).encode()}),
                metadata={"host_id": stack.host_id, "workspace": str(workspace)},
            )
            assert created.status_code in (200, 201), created.text
            agent_id = owner.get(f"/v1/sessions/{created.json()['session_id']}").json()["agent_id"]
            omni = owner.get("/v1/omni-agents").json()["data"][0]
            person = omni["owner"]
            activated = owner.post(f"/v1/omni-agents/{omni['id']}/activate")
            assert activated.status_code == 200, activated.text

        chat = _omni_chat(stack.database_uri, omni["id"], person, agent_id)
        configure_mock_llm(mock, [{"text": _ACK}], match=_TITLE)
        configure_mock_llm(mock, [{"text": _SECOND_ACK}], match=_SECOND_TITLE)
        async with httpx.AsyncClient(
            base_url=stack.base_url, timeout=60, trust_env=False
        ) as client:
            failed, made = await _call(
                client, chat, "omni_agent_create", name="Builder", description="Builds things"
            )
            assert not failed, made
            agent = (await client.get(f"/v1/projects/{made['id']}")).json()
            placed = await client.patch(
                f"/v1/projects/{made['id']}",
                json={
                    "config": {
                        **agent["config"],
                        "host_id": stack.host_id,
                        "workspace": str(workspace),
                        "agent_id": agent_id,
                    }
                },
            )
            assert placed.status_code == 200, placed.text
            failed, first = await _call(
                client, chat, "omni_task_record", title=_TITLE, handed_to=made["id"], why="x"
            )
            assert not failed, first
        thread = first["handed_to"]["session_id"]

        with httpx.Client(base_url=stack.base_url, timeout=60, trust_env=False) as owner:

            def items() -> str:
                page = owner.get(f"/v1/sessions/{thread}/items", params={"limit": 100})
                page.raise_for_status()
                return json.dumps(page.json()["data"])

            def runner_online() -> bool:
                health = owner.get("/health", params={"session_id": thread})
                health.raise_for_status()
                return bool(health.json()["session"]["runner_online"])

            poll_until(lambda: _ACK in items(), timeout_s=120)
            # The thread's runner exits; its host stays connected.
            poll_until(lambda: not runner_online(), timeout_s=120)
            hosts = owner.get("/v1/hosts").json().get("hosts", [])
            assert any(host.get("status") == "online" for host in hosts), hosts
        if host_restarts:
            # As during a deploy: the hand-off arrives while the thread's host is away.
            terminate_process(stack.host)
            stack.host = None
            with httpx.Client(base_url=stack.base_url, timeout=60, trust_env=False) as owner:
                poll_until(
                    lambda: all(
                        host.get("status") != "online"
                        for host in owner.get("/v1/hosts").json().get("hosts", [])
                    ),
                    timeout_s=60,
                )

        async with httpx.AsyncClient(
            base_url=stack.base_url, timeout=60, trust_env=False
        ) as client:
            failed, second = await _call(
                client,
                chat,
                "omni_task_record",
                title=_SECOND_TITLE,
                handed_to=made["id"],
                why="x",
            )
            assert not failed, second
            assert second["handed_to"]["session_id"] == thread, second
            assert second["delivered"] is True, second
        if host_restarts:
            stack.start_host(env={**env, "OMNIGENT_CONFIG_HOME": str(config)}, cwd=workspace)

        with httpx.Client(base_url=stack.base_url, timeout=60, trust_env=False) as owner:

            def thread_items() -> str:
                page = owner.get(f"/v1/sessions/{thread}/items", params={"limit": 100})
                page.raise_for_status()
                return json.dumps(page.json()["data"])

            # The request reaches the thread and a turn runs on it: at once while the host is
            # up, else on the failure watch's retry a minute or two after the hand-off.
            poll_until(lambda: _SECOND_TITLE in thread_items(), timeout_s=240)
            poll_until(lambda: _SECOND_ACK in thread_items(), timeout_s=120)


@pytest.mark.timeout(540)
async def test_stop_on_an_idle_thread_cancels_its_queued_hand_off(
    tmp_path: Path, isolated_mock_llm_server_url: str
) -> None:
    """A person can drop work queued on a thread whose runner is offline, with Stop.

    The request stays queued while the thread's host is away; Stop empties the queue, so
    it never runs when the host comes back.
    """
    mock = isolated_mock_llm_server_url
    config = tmp_path / "config"
    config.mkdir()
    config.joinpath("config.yaml").write_text(json.dumps({"runner": {"idle_timeout_s": 3}}))
    env = {
        "OMNIGENT_FEATURES": "factory,memory",
        "OPENAI_API_KEY": "mock-key",
        "OPENAI_BASE_URL": f"{mock}/v1",
        "OMNIGENT_SKIP_ONBOARD": "1",
        "OMNIGENT_NO_UPDATE_CHECK": "1",
        "OMNIGENT_DISABLE_CATALOG_LOOKUP": "1",
    }
    host_env = {**env, "OMNIGENT_CONFIG_HOME": str(config)}
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    with server_runner(tmp_path / "stack", workspace=workspace, server_env=env) as stack:
        stack.start_host(env=host_env, cwd=workspace)
        with httpx.Client(base_url=stack.base_url, timeout=60, trust_env=False) as owner:
            poll_until(
                lambda: any(
                    host.get("status") == "online"
                    for host in owner.get("/v1/hosts").json().get("hosts", [])
                ),
                timeout_s=45,
            )
            created = post_session_bundle(
                owner.post,
                "/v1/sessions",
                bundle_files({"agent.yaml": yaml.safe_dump(_spec(mock)).encode()}),
                metadata={"host_id": stack.host_id, "workspace": str(workspace)},
            )
            assert created.status_code in (200, 201), created.text
            agent_id = owner.get(f"/v1/sessions/{created.json()['session_id']}").json()["agent_id"]
            omni = owner.get("/v1/omni-agents").json()["data"][0]
            person = omni["owner"]
            activated = owner.post(f"/v1/omni-agents/{omni['id']}/activate")
            assert activated.status_code == 200, activated.text

        chat = _omni_chat(stack.database_uri, omni["id"], person, agent_id)
        configure_mock_llm(mock, [{"text": _ACK}], match=_TITLE)
        configure_mock_llm(mock, [{"text": _SECOND_ACK}], match=_SECOND_TITLE)
        async with httpx.AsyncClient(
            base_url=stack.base_url, timeout=60, trust_env=False
        ) as client:
            failed, made = await _call(
                client, chat, "omni_agent_create", name="Builder", description="Builds things"
            )
            assert not failed, made
            agent = (await client.get(f"/v1/projects/{made['id']}")).json()
            placed = await client.patch(
                f"/v1/projects/{made['id']}",
                json={
                    "config": {
                        **agent["config"],
                        "host_id": stack.host_id,
                        "workspace": str(workspace),
                        "agent_id": agent_id,
                    }
                },
            )
            assert placed.status_code == 200, placed.text
            failed, first = await _call(
                client, chat, "omni_task_record", title=_TITLE, handed_to=made["id"], why="x"
            )
            assert not failed, first
        thread = first["handed_to"]["session_id"]

        with httpx.Client(base_url=stack.base_url, timeout=60, trust_env=False) as owner:

            def items() -> str:
                page = owner.get(f"/v1/sessions/{thread}/items", params={"limit": 100})
                page.raise_for_status()
                return json.dumps(page.json()["data"])

            def runner_online() -> bool:
                health = owner.get("/health", params={"session_id": thread})
                health.raise_for_status()
                return bool(health.json()["session"]["runner_online"])

            poll_until(lambda: _ACK in items(), timeout_s=120)
            poll_until(lambda: not runner_online(), timeout_s=120)
            terminate_process(stack.host)
            stack.host = None
            poll_until(
                lambda: all(
                    host.get("status") != "online"
                    for host in owner.get("/v1/hosts").json().get("hosts", [])
                ),
                timeout_s=60,
            )

        async with httpx.AsyncClient(
            base_url=stack.base_url, timeout=60, trust_env=False
        ) as client:
            failed, second = await _call(
                client,
                chat,
                "omni_task_record",
                title=_SECOND_TITLE,
                handed_to=made["id"],
                why="x",
            )
            assert not failed, second

        with httpx.Client(base_url=stack.base_url, timeout=60, trust_env=False) as owner:

            def queued() -> list[Any]:
                session = owner.get(f"/v1/sessions/{thread}")
                session.raise_for_status()
                return session.json().get("pending_inputs") or []

            assert len(queued()) == 1, queued()
            # The person presses Stop on the idle thread.
            stopped = owner.post(f"/v1/sessions/{thread}/events", json={"type": "interrupt"})
            assert stopped.status_code < 300, stopped.text
            poll_until(lambda: queued() == [], timeout_s=30)

        stack.start_host(env=host_env, cwd=workspace)
        with httpx.Client(base_url=stack.base_url, timeout=60, trust_env=False) as owner:
            # Past the failure watch's first retry, the dropped request still hasn't run.
            deadline = time.monotonic() + 150
            while time.monotonic() < deadline:
                page = owner.get(f"/v1/sessions/{thread}/items", params={"limit": 100})
                assert _SECOND_TITLE not in json.dumps(page.json()["data"])
                assert not any(_SECOND_TITLE in json.dumps(r) for r in get_mock_requests(mock))
                await asyncio.sleep(5)
