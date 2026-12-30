"""E2E: read-only Factory lookups never stop a turn on a permission prompt.

Runs against a real ``omnigent server`` subprocess. Claude Code asks before an Omnigent
tool it hasn't been told to allow, and its ``PermissionRequest`` hook turns that into a
card the turn waits on. A lookup that only reads the board is answered at once in every
session, a team worker's included; a write still waits for a person.
"""

from __future__ import annotations

import asyncio

import httpx
import pytest

from omnigent.mcp_selection import FACTORY_MCP_SERVICE
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from tests.e2e.test_omni_agent_person_scope_e2e import factory_server  # noqa: F401
from tests.e2e.test_omni_front_lead_unprompted_e2e import _hook, _parks_a_card, _pending
from tests.server.routes.test_factory_identity_sessions import ALICE, HEADERS
from tests.server.test_omni_agent_scope import _session
from tests.server.test_omni_agent_sessions import _agent_project


def _claude_name(tool: str) -> str:
    return f"mcp__omnigent__{FACTORY_MCP_SERVICE}__{tool}"


@pytest.mark.parametrize("role", [False, True], ids=["persons-chat", "team-worker"])
async def test_board_lookups_run_unprompted_and_writes_still_ask(
    factory_server: tuple[httpx.AsyncClient, str],  # noqa: F811
    role: bool,
) -> None:
    client, db_uri = factory_server
    omni_id = _agent_project(db_uri)
    activated = await client.post(f"/v1/omni-agents/{omni_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    session_id = _session(db_uri, omni_id, ALICE, role=role)[ORCHESTRATION_SOURCE_HEADER]

    for tool in ("ticket_list", "ticket_get", "agent_list", "identity_list"):
        answered = await asyncio.wait_for(_hook(session_id, _claude_name(tool), client), 30)
        assert answered.status_code == 200, answered.text
        assert answered.json()["hookSpecificOutput"]["decision"] == {"behavior": "allow"}
    assert await _pending(client, session_id) == []

    # A person's chat answers its own board edits unprompted, so the write that still waits
    # is one its guidance never has it make.
    await _parks_a_card(client, session_id, _claude_name("kpis_set"))
