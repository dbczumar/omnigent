"""E2E: an agent over its monthly spend limit can't spend through another agent.

A real ``omnigent server`` and host, with a scripted model. An agent whose month's spend is
past its limit hands a task to another agent from its chat, through the MCP gateway a
native harness uses. The task is paused for budget on its own board and the request isn't
sent, so the receiving agent's thread never runs a turn on it. Raising the limit sends it,
and the receiving agent's thread takes its turn.
"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml

from omnigent.factory.sub_tasks import STUCK_LABEL
from omnigent.omni_agents.guidance import BUDGET_PAUSED_NOTE
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from tests._helpers.polling import poll_until
from tests._helpers.server_runner import server_runner
from tests._helpers.session import bundle_files, post_session_bundle
from tests.e2e.conftest import configure_mock_llm, get_mock_requests
from tests.e2e.test_omni_hand_off_delivery_e2e import _call, _omni_chat, _spec

_TITLE = "Compare Python job queues and recommend one"
_ACK = "Filed it as T-1 on my board."
#: The sender's limit, $0.01, and its spend this month, $0.34.
_LIMIT_MICROS = 10_000
_SPENT_USD = 0.34
#: How long the held request is watched for: past the failure watch's first retry of an
#: unstarted hand-off, which would send a saved request on.
_HELD_WATCH_SECONDS = 35.0


@pytest.mark.timeout(360)
async def test_an_over_limit_agents_hand_off_waits_unsent_until_the_limit_is_raised(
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
            agents = owner.get("/v1/omni-agents")
            assert agents.status_code == 200, agents.text
            omni = agents.json()["data"][0]
            person = omni["owner"]
            activated = owner.post(f"/v1/omni-agents/{omni['id']}/activate")
            assert activated.status_code == 200, activated.text

        omni_chat = _omni_chat(stack.database_uri, omni["id"], person, agent_id)
        configure_mock_llm(mock, [{"text": _ACK}], match=_TITLE)
        async with httpx.AsyncClient(
            base_url=stack.base_url, timeout=60, trust_env=False
        ) as client:
            made: dict[str, dict[str, Any]] = {}
            for name, what in (("Builder", "Builds things"), ("Researcher", "Looks things up")):
                failed, agent = await _call(
                    client, omni_chat, "omni_agent_create", name=name, description=what
                )
                assert not failed, agent
                made[name] = agent
            # Builder's threads run on the host, as its Settings would put them.
            builder = (await client.get(f"/v1/projects/{made['Builder']['id']}")).json()
            placed = await client.patch(
                f"/v1/projects/{made['Builder']['id']}",
                json={
                    "config": {
                        **builder["config"],
                        "host_id": stack.host_id,
                        "workspace": str(workspace),
                        "agent_id": agent_id,
                    }
                },
            )
            assert placed.status_code == 200, placed.text

            # Researcher has spent $0.34 this month against a $0.01 limit.
            sender = made["Researcher"]["id"]
            limited = await client.patch(
                f"/v1/omni-agents/{sender}", json={"monthly_limit_micros": _LIMIT_MICROS}
            )
            assert limited.status_code == 200, limited.text
            chat = _omni_chat(stack.database_uri, sender, person, agent_id)
            # Reported the way a native harness's usage frame does.
            usage = await client.post(
                f"/v1/sessions/{chat[ORCHESTRATION_SOURCE_HEADER]}/events",
                json={
                    "type": "external_session_usage",
                    "data": {
                        "model": "e2e-priced-model",
                        "cumulative_input_tokens": 100,
                        "cumulative_output_tokens": 20,
                        "cumulative_cost_usd": _SPENT_USD,
                    },
                },
            )
            assert usage.status_code == 202, usage.text

            async def over_limit() -> bool:
                spend = await client.get(f"/v1/omni-agents/{sender}/spend")
                assert spend.status_code == 200, spend.text
                return bool(spend.json()["over_limit"])

            deadline = time.monotonic() + 60
            while not await over_limit():
                assert time.monotonic() < deadline, "the spend never reached the limit"
                await asyncio.sleep(0.5)

            failed, task = await _call(
                client,
                chat,
                "omni_task_record",
                title=_TITLE,
                details="Celery, RQ and Dramatiq; a one-page recommendation.",
                handed_to=made["Builder"]["id"],
                why="you asked for Builder",
            )
            assert not failed, task
            thread = task["handed_to"]["session_id"]
            # The receipt says it's paused by this agent's own limit, and how it goes on.
            assert task["reply"] == (
                "It's paused: I've reached my monthly spend limit, so it goes to Builder once "
                "the limit is raised or next month starts."
            ), task
            assert task["paused"] == BUDGET_PAUSED_NOTE, task

        def items() -> list[dict[str, Any]]:
            with httpx.Client(base_url=stack.base_url, timeout=60, trust_env=False) as owner:
                page = owner.get(f"/v1/sessions/{thread}/items", params={"limit": 100})
                page.raise_for_status()
                return page.json()["data"]

        def asked() -> bool:
            return any(_TITLE in json.dumps(request) for request in get_mock_requests(mock))

        # Nothing reaches Builder's thread and no model runs on it, through the failure
        # watch's retries of an unstarted hand-off.
        watched_until = time.monotonic() + _HELD_WATCH_SECONDS
        while time.monotonic() < watched_until:
            assert not any(_TITLE in json.dumps(item) for item in items()), items()
            assert not asked()
            time.sleep(1.0)

        with httpx.Client(base_url=stack.base_url, timeout=60, trust_env=False) as owner:
            ticket = owner.get(f"/v1/projects/{sender}/tickets/{task['id']}")
            assert ticket.status_code == 200, ticket.text
            keys = {label["key"] for label in ticket.json()["labels"]}
            assert STUCK_LABEL not in keys, keys
            listed = owner.get("/v1/factory/tasks", params={"project": sender})
            assert listed.status_code == 200, listed.text
            row = next(entry for entry in listed.json()["data"] if entry["id"] == task["id"])
            assert row["paused"] == "budget" and row["stuck"] is False, row

            # Raising the limit sends it, and Builder's thread takes its turn.
            raised = owner.patch(
                f"/v1/omni-agents/{sender}", json={"monthly_limit_micros": 50_000_000}
            )
            assert raised.status_code == 200, raised.text

        poll_until(lambda: any(_TITLE in json.dumps(item) for item in items()), timeout_s=60)
        first = next(item for item in items() if _TITLE in json.dumps(item))
        assert first["type"] == "message" and first["role"] == "user", first
        poll_until(asked, timeout_s=120)
        poll_until(lambda: _ACK in json.dumps(items()), timeout_s=120)
        with httpx.Client(base_url=stack.base_url, timeout=60, trust_env=False) as owner:
            ticket = owner.get(f"/v1/projects/{sender}/tickets/{task['id']}")
            assert ticket.status_code == 200, ticket.text
            keys = {label["key"] for label in ticket.json()["labels"]}
            assert STUCK_LABEL not in keys, keys
