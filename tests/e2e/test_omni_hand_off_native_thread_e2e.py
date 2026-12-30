"""E2E: a hand-off to a native Claude Code thread whose runner went idle starts a turn.

A real ``omnigent server`` and host with the real ``claude`` CLI. The receiving agent's
thread is a Claude Code native session, as created agents' threads are; its runner exits
when idle while the host stays connected. Omni's chat then hands it a task through the
MCP gateway, and the request must leave the thread's queue and start a turn by itself,
without waiting for the failure watch's stall notice.
"""

from __future__ import annotations

import json
import os
import shutil
import time
from pathlib import Path
from typing import Any

import httpx
import pytest

from tests._helpers.native_session import create_native_session
from tests._helpers.polling import poll_until
from tests._helpers.server_runner import server_runner
from tests.e2e.test_omni_hand_off_delivery_e2e import _call, _omni_chat

pytestmark = pytest.mark.skipif(
    shutil.which("claude") is None or shutil.which("tmux") is None,
    reason="requires the claude CLI and tmux on PATH",
)

_FIRST = "Reply with just the word ready"
_SECOND = "Reply with just the word done"


def _mock_claude_env(mock_url: str) -> dict[str, str]:
    """Claude's own gateway auth, aimed at the mock, so the isolated host reads Claude as ready."""
    return {
        "ANTHROPIC_BASE_URL": mock_url,
        "ANTHROPIC_AUTH_TOKEN": "mock-key",
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        # Keep a machine-managed Claude policy from replacing the mock provider.
        "CLAUDE_CODE_PROVIDER_MANAGED_BY_HOST": "1",
    }


def _session(owner: httpx.Client, session_id: str) -> dict[str, Any]:
    response = owner.get(f"/v1/sessions/{session_id}")
    response.raise_for_status()
    return response.json()


def _queued(owner: httpx.Client, session_id: str) -> list[Any]:
    return list(_session(owner, session_id).get("pending_inputs") or [])


def _answered(owner: httpx.Client, session_id: str, title: str) -> bool:
    """The thread holds the request, and an assistant message came after it."""
    page = owner.get(f"/v1/sessions/{session_id}/items", params={"limit": 200})
    page.raise_for_status()
    items = page.json()["data"]
    asked = next((i for i, item in enumerate(items) if title in json.dumps(item)), None)
    return asked is not None and any(
        item.get("type") == "message" and item.get("role") == "assistant"
        for item in items[asked + 1 :]
    )


def _runner_online(owner: httpx.Client, session_id: str) -> bool:
    health = owner.get("/health", params={"session_id": session_id})
    health.raise_for_status()
    return bool(health.json()["session"]["runner_online"])


@pytest.mark.timeout(600)
async def test_a_hand_off_to_an_idle_native_thread_starts_its_turn(
    tmp_path: Path, isolated_mock_llm_server_url: str
) -> None:
    config = tmp_path / "config"
    config.mkdir()
    # The runner exits soon after its turn, as an idle one does after an hour.
    config.joinpath("config.yaml").write_text(json.dumps({"runner": {"idle_timeout_s": 5}}))
    env = {
        "OMNIGENT_FEATURES": "factory,memory",
        "OMNIGENT_SKIP_ONBOARD": "1",
        "OMNIGENT_NO_UPDATE_CHECK": "1",
        "OMNIGENT_DISABLE_CATALOG_LOOKUP": "1",
        "PATH": os.environ.get("PATH", ""),
    }
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    with server_runner(tmp_path / "stack", workspace=workspace, server_env=env) as stack:
        stack.start_host(
            env={
                **env,
                **_mock_claude_env(isolated_mock_llm_server_url),
                "OMNIGENT_CONFIG_HOME": str(config),
            },
            cwd=workspace,
        )
        with httpx.Client(base_url=stack.base_url, timeout=60, trust_env=False) as owner:
            poll_until(
                lambda: any(
                    host.get("status") == "online"
                    for host in owner.get("/v1/hosts").json().get("hosts", [])
                ),
                timeout_s=45,
            )
            native = create_native_session(
                owner,
                stack.base_url,
                harness="claude",
                metadata={"host_id": stack.host_id, "workspace": str(workspace)},
            )
            agent_id = _session(owner, native["session_id"])["agent_id"]
            omni = owner.get("/v1/omni-agents").json()["data"][0]
            person = omni["owner"]
            activated = owner.post(f"/v1/omni-agents/{omni['id']}/activate")
            assert activated.status_code == 200, activated.text

        chat = _omni_chat(stack.database_uri, omni["id"], person, agent_id)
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
                client, chat, "omni_task_record", title=_FIRST, handed_to=made["id"], why="x"
            )
            assert not failed, first
        thread = first["handed_to"]["session_id"]

        with httpx.Client(base_url=stack.base_url, timeout=60, trust_env=False) as owner:
            started = time.monotonic()
            assert first["delivered"] is True, first
            poll_until(lambda: _answered(owner, thread, _FIRST), timeout_s=180)
            print(f"first hand-off answered after {time.monotonic() - started:.1f}s")
            # The thread's runner exits; its host stays connected.
            poll_until(lambda: not _runner_online(owner, thread), timeout_s=240)

        async with httpx.AsyncClient(
            base_url=stack.base_url, timeout=60, trust_env=False
        ) as client:
            failed, second = await _call(
                client, chat, "omni_task_record", title=_SECOND, handed_to=made["id"], why="x"
            )
            assert not failed, second
            assert second["handed_to"]["session_id"] == thread, second

        with httpx.Client(base_url=stack.base_url, timeout=60, trust_env=False) as owner:
            started = time.monotonic()
            assert second["delivered"] is True, second
            # Well inside the failure watch's 5-minute stall notice.
            poll_until(lambda: _answered(owner, thread, _SECOND), timeout_s=150)
            print(f"second hand-off answered after {time.monotonic() - started:.1f}s")
            assert not _queued(owner, thread)
