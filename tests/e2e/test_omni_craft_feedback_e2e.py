"""E2E: a remark to Omni about another agent's craft ends up in that agent's mandate.

Runs against a real ``omnigent server`` subprocess, as ``test_omni_specialist_handoff_e2e``
does: sessions are seeded in its SQLite file and call tools through the MCP gateway a
native harness uses. Omni passes the remark into the person's thread with the agent, and
that thread changes its own mandate with the tool its model would call.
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


async def test_craft_feedback_given_to_omni_lands_in_the_specialists_mandate(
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
