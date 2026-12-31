"""E2E: a catch-up's first board read in the owner's Omni chat carries their sources.

A real ``omnigent server`` and host. The owner's chat with Omni reads its board through
the MCP gateway its harness uses, as a native harness does for "Catch me up.". The read
comes back with the owner's sources check, naming what isn't connected, and with what to
do next: a chat launched before its guidance changed still reads every tool result.
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml

from omnigent.omni_agents.board_sources import SOURCES_RESULT_KEY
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


def _spec(mock: str) -> dict[str, Any]:
    return {
        "name": "catch-up",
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
    return {ORCHESTRATION_SOURCE_HEADER: chat.id, RUNNER_TUNNEL_TOKEN_HEADER: token}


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
async def test_a_catch_up_board_read_in_the_owners_chat_names_their_missing_sources(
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
            created = post_session_bundle(
                owner.post,
                "/v1/sessions",
                bundle_files({"agent.yaml": yaml.safe_dump(_spec(mock)).encode()}),
                metadata={"host_id": stack.host_id, "workspace": str(workspace)},
            )
            assert created.status_code in (200, 201), created.text
            agent_id = owner.get(f"/v1/sessions/{created.json()['session_id']}").json()["agent_id"]
            omni = owner.get("/v1/omni-agents").json()["data"][0]
            assert omni["builtin"] == "omni", omni
            person = omni["owner"]
            activated = owner.post(f"/v1/omni-agents/{omni['id']}/activate")
            assert activated.status_code == 200, activated.text

        chat = _omni_chat(stack.database_uri, omni["id"], person, agent_id)
        async with httpx.AsyncClient(
            base_url=stack.base_url, timeout=60, trust_env=False
        ) as client:
            failed, board = await _call(client, chat, "ticket_list")
            assert not failed, board
            sources = board[SOURCES_RESULT_KEY]
            assert sources["checked_first"] is True
            assert sources["summary"] == (
                "Not connected on this server: GitHub, Slack, Calendar, Gmail; "
                "read them with your own tools if they can. "
                "This server's GitHub connection reads only github.com: review requests on "
                "other code hosts arrive as mail, so look for them in Gmail."
            ), sources
            assert {source["name"] for source in sources["sources"]} >= {"GitHub", "Slack"}
            assert all(
                source.get("how_to_connect")
                for source in sources["sources"]
                if source.get("status") != "connected"
            ), sources
            steps = sources.get("next", "")
            assert "isn't connected" in steps and "how_to_connect" in steps, sources
            assert "Never close or cancel anything on a catch-up" in steps, sources

            # The rest of the turn reads the board alone.
            failed, again = await _call(client, chat, "ticket_list")
            assert not failed and SOURCES_RESULT_KEY not in again
