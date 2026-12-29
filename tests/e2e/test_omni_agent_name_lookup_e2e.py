"""E2E: Omni reaches an agent the person names, the way the sidebar shows it, without an id.

Starts a real ``omnigent server`` subprocess with Factory on and header auth. The agent
is made through the same route as the new-agent form, and Omni's chat calls tools
through the MCP gateway a native harness uses. No runner is bound, so a message Omni
may send is accepted and stops at delivery (``runner_unavailable``).
"""

from __future__ import annotations

import httpx

from tests.e2e.test_omni_agent_list_e2e import _accepted, _send
from tests.e2e.test_omni_agent_person_scope_e2e import factory_server  # noqa: F401
from tests.server.routes.test_factory_identity_sessions import ALICE, HEADERS
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_scope import _session
from tests.server.test_omni_agent_sessions import _agent_project


async def test_omni_finds_a_form_made_agent_by_its_name_and_messages_it(
    factory_server: tuple[httpx.AsyncClient, str],  # noqa: F811
) -> None:
    """Guards "send Builder E this": the name alone, in any case, gets the person's thread."""
    client, db_uri = factory_server
    omni_id = _agent_project(db_uri)
    activated = await client.post(f"/v1/omni-agents/{omni_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    created = await client.post("/v1/omni-agents", json={"name": "Builder E"}, headers=HEADERS)
    assert created.status_code == 200, created.text
    builder = created.json()["id"]
    omni_chat = _session(db_uri, omni_id, ALICE)

    failed, found = await _call(client, omni_chat, "agent_list", name="builder e")
    assert not failed, found
    [row] = found["data"]
    assert row["id"] == builder and row["name"] == "Builder E"
    thread_id = row["session_id"]
    assert thread_id is not None
    shown = await client.get(f"/v1/omni-agents/{builder}/thread", headers=HEADERS)
    assert shown.status_code == 200 and shown.json()["conversation_id"] == thread_id

    asked = await _send(client, omni_chat, thread_id, "What's 12 times 12?")
    assert _accepted(asked), asked.text
    # Omni may read the thread to check where its message stands.
    history = await client.get(f"/v1/sessions/{thread_id}/items", headers=omni_chat)
    assert history.status_code == 200, history.text

    # A name that isn't theirs is refused with the names they do have.
    failed, refused = await _call(client, omni_chat, "agent_list", name="Builder F")
    assert failed and "Builder E" in str(refused)
    failed, refused = await _call(client, omni_chat, "agent_list", name="   ")
    assert failed and "blank" in str(refused)
