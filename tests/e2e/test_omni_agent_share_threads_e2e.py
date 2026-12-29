"""E2E: an agent shared with Bob is listed as shared with him, and each person gets a thread.

Runs against a real ``omnigent server`` subprocess with Factory on and header auth. Alice
shares her agent at Editor the way the share dialog does; each person then opens the
agent, which starts a chat in its project and claims it as their thread, as the web
app's composer does.
"""

from __future__ import annotations

from typing import Any

import httpx

from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from omnigent.server.auth import LEVEL_OWNER
from omnigent.stores.permission_store.sqlalchemy_store import SqlAlchemyPermissionStore
from tests.e2e.test_omni_agent_person_scope_e2e import factory_server  # noqa: F401
from tests.e2e.test_omni_shared_handoff_e2e import _alices_shared, _as
from tests.server.routes.test_factory_identity_sessions import ALICE
from tests.server.routes.test_factory_routes import BOB
from tests.server.test_omni_agent_scope import _session


async def _listed(client: httpx.AsyncClient, user: str) -> dict[str, dict[str, Any]]:
    listed = await client.get("/v1/omni-agents", headers=_as(user))
    assert listed.status_code == 200, listed.text
    return {row["id"]: row for row in listed.json()["data"]}


async def _open(client: httpx.AsyncClient, db_uri: str, agent: dict[str, Any], user: str) -> str:
    """*user* opens the agent: a new chat in its project, claimed as their thread."""
    url = f"/v1/omni-agents/{agent['id']}/thread"
    before = await client.get(url, headers=_as(user))
    assert before.status_code == 200, before.text
    assert before.json()["conversation_id"] is None
    chat = _session(db_uri, agent["project_id"], user)[ORCHESTRATION_SOURCE_HEADER]
    claimed = await client.put(url, headers=_as(user), json={"conversation_id": chat})
    assert claimed.status_code == 200, claimed.text
    assert (claimed.json()["conversation_id"], claimed.json()["claimed"]) == (chat, True)
    return chat


async def test_sharer_and_recipient_each_see_the_agent_and_have_their_own_thread(
    factory_server: tuple[httpx.AsyncClient, str],  # noqa: F811
) -> None:
    client, db_uri = factory_server
    agent = await _alices_shared(client, "Release notes", "editor")

    # Bob finds it shared with him at Editor; Alice still has it as its owner.
    bobs_row = (await _listed(client, BOB))[agent["id"]]
    assert (bobs_row["shared"], bobs_row["access"], bobs_row["owner"]) == (True, "editor", ALICE)
    alices_row = (await _listed(client, ALICE))[agent["id"]]
    assert (alices_row["shared"], alices_row["access"]) == (False, "owner")

    alices = await _open(client, db_uri, agent, ALICE)
    bobs = await _open(client, db_uri, agent, BOB)
    assert alices != bobs

    # Each reads back their own thread, and opening it again doesn't swap it.
    for user, thread in ((ALICE, alices), (BOB, bobs)):
        again = await client.get(f"/v1/omni-agents/{agent['id']}/thread", headers=_as(user))
        assert again.status_code == 200 and again.json()["conversation_id"] == thread

    # Each owns only their own thread; the recipient can't open the sharer's. (The agent's
    # owner reaching chats filed in its project is the project's own visibility rule.)
    permissions = SqlAlchemyPermissionStore(db_uri)
    for owner, other, thread in ((ALICE, BOB, alices), (BOB, ALICE, bobs)):
        held = permissions.get(owner, thread)
        assert held is not None and held.level == LEVEL_OWNER
        assert permissions.get(other, thread) is None
    assert (await client.get(f"/v1/sessions/{bobs}", headers=_as(BOB))).status_code == 200
    peek = await client.get(f"/v1/sessions/{alices}", headers=_as(BOB))
    assert peek.status_code in (403, 404), peek.text
