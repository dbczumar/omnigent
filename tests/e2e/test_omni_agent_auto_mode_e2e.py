"""E2E: chats with Omni and with a new agent start in the harness's automatic reviewer.

Starts a real ``omnigent server`` subprocess with Factory on and drives it over HTTP the
way the composer does. Claude Code chats launch in Auto, Codex chats in Approve for me,
and a person's own pick still wins. Set ``AGENT_AUTO_MODE_EVIDENCE_DIR`` to keep what
each create stored.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any

import httpx

from omnigent.native.permission_modes import PERMISSION_LAUNCH_ARGS
from omnigent.server.omni_agents import THREAD_LABEL_KEY
from omnigent.stores.agent_store.sqlalchemy_store import SqlAlchemyAgentStore
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from tests.e2e.test_omni_agent_person_scope_e2e import factory_server  # noqa: F401
from tests.server.helpers import policy_tool_call_request
from tests.server.routes.test_factory_identity_sessions import ALICE

HEADERS = {"X-Forwarded-Email": ALICE}
AUTO = PERMISSION_LAUNCH_ARGS["claude-native"]["auto"]
APPROVE_FOR_ME = PERMISSION_LAUNCH_ARGS["codex-native"]["approve-for-me"]


def _claude_code_agent_id(db_uri: str) -> str:
    """Return the Claude Code wrapper agent the server seeds at start."""
    agent = SqlAlchemyAgentStore(db_uri).get_by_name("claude-native-ui")
    assert agent is not None
    return agent.id


async def _chat(
    client: httpx.AsyncClient, db_uri: str, project_id: str, **body: Any
) -> list[str] | None:
    created = await client.post(
        "/v1/sessions",
        json={
            "project_id": project_id,
            "agent_id": _claude_code_agent_id(db_uri),
            "labels": {THREAD_LABEL_KEY: project_id},
            **body,
        },
        headers=HEADERS,
    )
    assert created.status_code == 201, created.text
    stored = SqlAlchemyConversationStore(db_uri).get_conversation(created.json()["id"])
    assert stored is not None
    return stored.terminal_launch_args


async def test_omni_and_a_new_agent_start_in_the_automatic_reviewer(
    factory_server: tuple[httpx.AsyncClient, str],  # noqa: F811
) -> None:
    client, db_uri = factory_server
    listed = await client.get("/v1/omni-agents", headers=HEADERS)
    assert listed.status_code == 200, listed.text
    omni = listed.json()["data"][0]
    assert omni["builtin"] == "omni"
    created = await client.post(
        "/v1/omni-agents",
        json={"name": "Release desk", "instructions": "Keep releases moving."},
        headers=HEADERS,
    )
    assert created.status_code == 200, created.text
    agent = created.json()

    evidence = {
        "omni_claude_code": await _chat(client, db_uri, omni["project_id"]),
        "new_agent_claude_code": await _chat(client, db_uri, agent["project_id"]),
        "new_agent_codex": await _chat(
            client, db_uri, agent["project_id"], harness_override="codex-native"
        ),
        "new_agent_person_picked_default": await _chat(
            client, db_uri, agent["project_id"], automatic_approval=False
        ),
    }
    assert evidence == {
        "omni_claude_code": AUTO,
        "new_agent_claude_code": AUTO,
        "new_agent_codex": APPROVE_FOR_ME,
        "new_agent_person_picked_default": PERMISSION_LAUNCH_ARGS["claude-native"]["default"],
    }
    if out := os.environ.get("AGENT_AUTO_MODE_EVIDENCE_DIR"):
        Path(out, "agent-auto-mode.json").write_text(json.dumps(evidence, indent=2))


async def test_omni_schedules_an_automation_its_owner_asks_for_without_a_card(
    factory_server: tuple[httpx.AsyncClient, str],  # noqa: F811
) -> None:
    """An automation the owner asks their own Omni for is created with no approval card."""
    client, db_uri = factory_server
    listed = await client.get("/v1/omni-agents", headers=HEADERS)
    assert listed.status_code == 200, listed.text
    omni = listed.json()["data"][0]
    created = await client.post(
        "/v1/sessions",
        json={
            "project_id": omni["project_id"],
            "agent_id": _claude_code_agent_id(db_uri),
            "labels": {THREAD_LABEL_KEY: omni["project_id"]},
        },
        headers=HEADERS,
    )
    assert created.status_code == 201, created.text
    session_id = created.json()["id"]
    # A request that still asks parks until someone answers; fail fast instead.
    evaluated = await asyncio.wait_for(
        client.post(
            f"/v1/sessions/{session_id}/policies/evaluate",
            json=policy_tool_call_request(
                "sys_scheduled_task_create",
                {
                    "name": "Morning queue",
                    "prompt": "Summarize what's waiting on me.",
                    "cron_expression": "0 9 * * 1-5",
                    "permission_mode": None,
                },
            ),
            headers=HEADERS,
        ),
        timeout=10,
    )
    assert evaluated.status_code == 200, evaluated.text
    assert evaluated.json()["result"] == "POLICY_ACTION_ALLOW"
    listed_sessions = await client.get(
        "/v1/sessions", params={"project": omni["name"]}, headers=HEADERS
    )
    assert listed_sessions.status_code == 200, listed_sessions.text
    row = next(r for r in listed_sessions.json()["data"] if r["id"] == session_id)
    assert not row.get("pending_elicitations_count"), row
