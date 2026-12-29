"""E2E: an agent shared with Bob is listed as shared with him, and each person gets a thread.

Runs against a real ``omnigent server`` subprocess with Factory on and header auth. Alice
shares her agent at Editor the way the share dialog does. Each person's chat is stored in
the agent's project with the thread label the composer sets, so the server picks each
person's thread from the same project's chats.
"""

from __future__ import annotations

from typing import Any

import httpx

from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from omnigent.server.omni_agents import THREAD_LABEL_KEY
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from tests.e2e.test_omni_agent_person_scope_e2e import factory_server  # noqa: F401
from tests.e2e.test_omni_shared_handoff_e2e import _alices_shared, _as
from tests.server.routes.test_factory_identity_sessions import ALICE
from tests.server.routes.test_factory_routes import BOB
from tests.server.test_omni_agent_scope import _session

CAROL = "carol@example.com"


async def _listed(client: httpx.AsyncClient, user: str) -> dict[str, dict[str, Any]]:
    listed = await client.get("/v1/omni-agents", headers=_as(user))
    assert listed.status_code == 200, listed.text
    return {row["id"]: row for row in listed.json()["data"]}


def _chat(db_uri: str, agent: dict[str, Any], user: str, *, thread: bool = True) -> str:
    """A chat of *user*'s in the agent's project, labeled as a thread as the composer does."""
    chat = _session(db_uri, agent["project_id"], user)[ORCHESTRATION_SOURCE_HEADER]
    if thread:
        SqlAlchemyConversationStore(db_uri).set_labels(chat, {THREAD_LABEL_KEY: agent["id"]})
    return chat


async def _thread(client: httpx.AsyncClient, agent: dict[str, Any], user: str) -> str | None:
    shown = await client.get(f"/v1/omni-agents/{agent['id']}/thread", headers=_as(user))
    assert shown.status_code == 200, shown.text
    return shown.json()["conversation_id"]


async def test_sharer_and_recipient_each_see_the_agent_and_have_their_own_thread(
    factory_server: tuple[httpx.AsyncClient, str],  # noqa: F811
) -> None:
    client, db_uri = factory_server
    agent = await _alices_shared(client, "Release notes", "editor")
    thread_url = f"/v1/omni-agents/{agent['id']}/thread"

    # Bob finds it shared with him at Editor; Alice still has it as its owner.
    bobs_row = (await _listed(client, BOB))[agent["id"]]
    assert (bobs_row["shared"], bobs_row["access"], bobs_row["owner"]) == (True, "editor", ALICE)
    alices_row = (await _listed(client, ALICE))[agent["id"]]
    assert (alices_row["shared"], alices_row["access"]) == (False, "owner")
    assert await _thread(client, agent, BOB) is None

    # Alice's chat is the project's oldest thread chat, yet Bob's thread is his own.
    alices = _chat(db_uri, agent, ALICE)
    assert await _thread(client, agent, BOB) is None
    bobs = _chat(db_uri, agent, BOB)
    assert alices != bobs
    assert await _thread(client, agent, ALICE) == alices
    assert await _thread(client, agent, BOB) == bobs

    # Bob can't make Alice's chat his thread, or open it; hers is unchanged.
    taken = await client.put(thread_url, headers=_as(BOB), json={"conversation_id": alices})
    assert 400 <= taken.status_code < 500, taken.text
    assert "isn't yours" in taken.text
    assert await _thread(client, agent, ALICE) == alices
    assert await _thread(client, agent, BOB) == bobs
    assert (await client.get(f"/v1/sessions/{bobs}", headers=_as(BOB))).status_code == 200
    peek = await client.get(f"/v1/sessions/{alices}", headers=_as(BOB))
    assert peek.status_code in (403, 404), peek.text


async def test_a_viewer_share_gives_no_thread_to_chat_in(
    factory_server: tuple[httpx.AsyncClient, str],  # noqa: F811
) -> None:
    client, db_uri = factory_server
    agent = await _alices_shared(client, "Read only", "viewer")
    granted = await client.put(
        f"/v1/projects/{agent['project_id']}/factory/shares/{CAROL}",
        headers=_as(ALICE),
        json={"level": "viewer"},
    )
    assert granted.status_code == 200, granted.text
    chat = _chat(db_uri, agent, CAROL, thread=False)
    claimed = await client.put(
        f"/v1/omni-agents/{agent['id']}/thread",
        headers=_as(CAROL),
        json={"conversation_id": chat},
    )
    assert 400 <= claimed.status_code < 500, claimed.text
    assert await _thread(client, agent, CAROL) is None
