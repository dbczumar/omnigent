"""E2E: a new conversation with Omni becomes where Omni opens, and the earlier one stays.

Starts a real ``omnigent server`` subprocess with Factory on and header auth. The person
already has a conversation with Omni; they start another from Omni's start screen, which
files the chat in Omni's project with the agent's thread label, as the composer does.
Opening Omni (the sidebar row, the logo) then lands in the new one, the earlier one is
still live, and archiving the new one goes back to it.
"""

from __future__ import annotations

import httpx

from omnigent.server.auth import LEVEL_OWNER
from omnigent.server.omni_agents import THREAD_LABEL_KEY
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.permission_store.sqlalchemy_store import SqlAlchemyPermissionStore
from tests.e2e.test_omni_agent_person_scope_e2e import factory_server  # noqa: F401
from tests.server.routes.test_factory_identity_sessions import ALICE, HEADERS, IDENTITY_AGENT_ID


def _conversation(db_uri: str, agent_id: str, conversation_id: str) -> str:
    conversations = SqlAlchemyConversationStore(db_uri)
    made = conversations.create_conversation(
        agent_id=IDENTITY_AGENT_ID, project_id=agent_id, conversation_id=conversation_id
    )
    permissions = SqlAlchemyPermissionStore(db_uri)
    permissions.ensure_user(ALICE)
    permissions.grant(ALICE, made.id, LEVEL_OWNER)
    conversations.set_labels(made.id, {THREAD_LABEL_KEY: agent_id})
    return made.id


async def test_a_new_omni_conversation_is_where_omni_opens_and_the_earlier_one_stays(
    factory_server: tuple[httpx.AsyncClient, str],  # noqa: F811
) -> None:
    client, db_uri = factory_server
    omni = await client.get("/v1/omni-agents/omni", headers=HEADERS)
    assert omni.status_code == 200, omni.text
    omni_id = omni.json()["id"]
    thread_url = f"/v1/omni-agents/{omni_id}/thread"

    # Ids that sort in creation order, so two chats made in one second keep it.
    earlier = _conversation(db_uri, omni_id, "0" * 32)
    opened = await client.get(thread_url, headers=HEADERS)
    assert opened.status_code == 200, opened.text
    assert opened.json()["conversation_id"] == earlier

    newer = _conversation(db_uri, omni_id, "f" * 32)
    opened = await client.get(thread_url, headers=HEADERS)
    assert opened.json()["conversation_id"] == newer
    kept = await client.get(f"/v1/sessions/{earlier}", headers=HEADERS)
    assert kept.status_code == 200, kept.text
    assert not kept.json().get("archived"), kept.json()

    archived = await client.patch(
        f"/v1/sessions/{newer}", headers=HEADERS, json={"archived": True}
    )
    assert archived.status_code == 200, archived.text
    opened = await client.get(thread_url, headers=HEADERS)
    assert opened.json()["conversation_id"] == earlier
