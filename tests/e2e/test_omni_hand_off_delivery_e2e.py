"""E2E: a task Omni hands to another agent arrives in that agent's thread and starts a turn.

A real ``omnigent server`` and host, with a scripted model. Omni's chat calls
``omni_task_record`` through the MCP gateway a native harness uses; nothing else sends the
request, so the receiving thread hears of it only if the tool delivers it.
"""

from __future__ import annotations

import json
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
            # Omni's Tasks tab says who has it, and that they've started.
            listed = owner.get("/v1/factory/tasks", params={"project": omni["id"]})
            assert listed.status_code == 200, listed.text
            row = next(entry for entry in listed.json()["data"] if entry["id"] == task["id"])
            assert row["hand_off"]["agent"] == "Builder", row
            assert row["hand_off"]["session_id"] == thread, row
            assert row["hand_off"]["started"] is True and row["stuck"] is False, row
