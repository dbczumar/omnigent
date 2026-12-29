"""E2E: each step of relaying a craft remark from Omni to another agent's mandate.

Runs against a real ``omnigent server`` subprocess, as ``test_omni_specialist_handoff_e2e``
does: sessions are seeded in its SQLite file and call tools through the MCP gateway a
native harness uses, playing the steps the guidance tells each model to take. No model
runs, so this shows the tools allow the hand-off, not that a model follows the guidance;
the guidance's wording is covered by ``tests/omni_agents/test_guidance_wording.py``.

The steps:
1. Omni finds the person's thread with the agent.
2. Omni's message to that thread is accepted.
3. That thread changes its own mandate.
4. Its answer reaches Omni.

The edit writes directly here: the person's own thread runs uncapped. Under forwarded-turn
caps (Slack or connection input), the same call becomes a proposal the person accepts.
"""

from __future__ import annotations

import httpx

from omnigent.omni_agents.guidance import CRAFT_FEEDBACK_PREFIX
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from tests.e2e.test_omni_agent_list_e2e import _accepted, _acting_as, _send
from tests.e2e.test_omni_agent_person_scope_e2e import factory_server  # noqa: F401
from tests.e2e.test_omni_specialist_handoff_e2e import _omni_with_agents
from tests.server.routes.test_factory_identity_sessions import HEADERS
from tests.server.test_factory_tools import _call

_REMARK = "never merge your own pull requests"
_RULE = "Never merge your own pull requests; leave the merge to a person."


async def _mandate(client: httpx.AsyncClient, project_id: str) -> str:
    settings = await client.get(f"/v1/projects/{project_id}/factory", headers=HEADERS)
    assert settings.status_code == 200, settings.text
    return str(settings.json()["mandate"] or "")


async def test_omni_can_relay_a_craft_remark_into_the_specialists_mandate(
    factory_server: tuple[httpx.AsyncClient, str],  # noqa: F811
) -> None:
    client, db_uri = factory_server
    omni_id, omni_chat, agents = await _omni_with_agents(client, db_uri)
    deploys = agents["Deploys"]
    omni_before = await _mandate(client, omni_id)

    # Omni finds the person's thread with Deploys and passes the remark on, quoted.
    failed, picked = await _call(client, omni_chat, "agent_list", agent_id=deploys)
    assert not failed, picked
    thread = picked["data"][0]["session_id"]
    passed_on = await _send(client, omni_chat, thread, f'{CRAFT_FEEDBACK_PREFIX} "{_REMARK}"')
    assert _accepted(passed_on), passed_on.text

    # That thread makes it a standing rule in its own mandate, and tells Omni's chat.
    deploys_chat = _acting_as(db_uri, thread)
    failed, receipt = await _call(
        client,
        deploys_chat,
        "omni_mandate_edit",
        operation="add_section",
        section="Merging",
        text=f"- {_RULE}",
    )
    assert not failed, receipt
    assert receipt["saved"] is True, receipt
    answered = await _send(
        client, deploys_chat, omni_chat[ORCHESTRATION_SOURCE_HEADER], f"Added the rule: {_RULE}"
    )
    assert _accepted(answered), answered.text

    assert _RULE in await _mandate(client, deploys)
    # The rule is Deploys', not Omni's.
    assert await _mandate(client, omni_id) == omni_before
    history = await client.get(f"/v1/projects/{deploys}/factory/mandate-history", headers=HEADERS)
    assert history.status_code == 200, history.text
    assert _RULE in history.json()["items"][0]["text"]
