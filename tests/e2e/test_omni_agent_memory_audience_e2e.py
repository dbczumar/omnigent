"""E2E: two people share an Omni Agent, and what it remembers keeps its audience.

Drives a real ``omnigent server`` subprocess (Factory and memory on, header auth)
over HTTP as Alice, who owns the agent, and Bob, an Editor. Proves:

- a fact from Alice's chat lands in Alice's own memory, never Bob's or the board's;
- a chat's shared write waits for [Save for everyone], then lands citing its person;
- a worker's cited write is shared, and its uncited one is saved for the requester only;
- the Manager deletes any shared entry, and Bob deletes only those that came from him.
"""

from __future__ import annotations

import json
import re

import httpx

from omnigent.factory.identity_store import SqlAlchemyProjectIdentityStore
from omnigent.factory.ticket_store import SqlAlchemyProjectTicketStore
from omnigent.omni_agents.memory import MEMORY_SAVE_FENCE, preferences_path
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from omnigent.stores.conversation_store import PROJECT_IDENTITY_LABEL_KEY
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from tests.e2e.test_omni_agent_person_scope_e2e import factory_server  # noqa: F401
from tests.server.routes.test_factory_identity_sessions import ALICE
from tests.server.routes.test_factory_routes import BOB
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_scope import _session, _shared_agent, _task

_SAVE_BLOCK = re.compile(rf"```{MEMORY_SAVE_FENCE}\n(.+)\n```")


def _person(who: str) -> dict[str, str]:
    return {"X-Forwarded-Email": who}


async def _own(client: httpx.AsyncClient, who: str, path: str) -> str | None:
    """*path* in *who*'s own long-term memory, read as they would read it."""
    response = await client.get("/v1/memory/entry", headers=_person(who), params={"path": path})
    if response.status_code == 404:
        return None
    assert response.status_code == 200, response.text
    return str(response.json()["content"])


async def _board(client: httpx.AsyncClient, project_id: str, path: str) -> dict | None:
    response = await client.get(
        f"/v1/projects/{project_id}/memory/entry", headers=_person(ALICE), params={"path": path}
    )
    if response.status_code == 404:
        return None
    assert response.status_code == 200, response.text
    return dict(response.json())


async def test_memory_keeps_the_audience_of_its_source(
    factory_server: tuple[httpx.AsyncClient, str],  # noqa: F811
) -> None:
    client, db_uri = factory_server
    project_id = await _shared_agent(client, db_uri)
    alice = _session(db_uri, project_id, ALICE)
    bob = _session(db_uri, project_id, BOB)

    # Alice's preference stays in Alice's memory.
    failed, text = await _call(
        client, alice, "memory_write", parse_json=False, path="preferences", text="Bullets."
    )
    assert not failed, text
    assert await _own(client, ALICE, preferences_path(project_id)) == "Bullets."
    assert await _own(client, BOB, preferences_path(project_id)) is None
    listed = await client.get(f"/v1/projects/{project_id}/memory/entries", headers=_person(BOB))
    assert listed.status_code == 200 and listed.json()["entries"] == [], listed.text

    # Bob's chat asks before sharing; only his own click saves it for everyone.
    failed, text = await _call(
        client,
        bob,
        "memory_write",
        parse_json=False,
        path="/project/decisions/ci",
        text="CI runs on the large pool.",
    )
    assert not failed, text
    match = _SAVE_BLOCK.search(text)
    assert match is not None, text
    url = f"/v1/projects/{project_id}/memory/saves/{json.loads(match.group(1))['save']}"
    assert await _board(client, project_id, "/project/decisions/ci") is None
    assert (await client.post(url, headers=bob, json={"choice": "everyone"})).status_code == 403
    saved = await client.post(url, headers=_person(BOB), json={"choice": "everyone"})
    assert saved.status_code == 200, saved.text
    entry = await _board(client, project_id, "/project/decisions/ci")
    assert entry is not None and entry["source"]["from"] == BOB, entry

    # A worker on Bob's task shares what it cites and keeps the rest for Bob.
    task = await _task(client, bob, "Speed up CI")
    worker = _session(db_uri, project_id, ALICE)
    worker_id = worker[ORCHESTRATION_SOURCE_HEADER]
    identities = SqlAlchemyProjectIdentityStore(db_uri)
    role = identities.create_identity(project_id, actor_user_id=ALICE, name="Builder")
    SqlAlchemyConversationStore(db_uri).set_labels(
        worker_id, {PROJECT_IDENTITY_LABEL_KEY: role.id}
    )
    assert identities.set_active_session(project_id, role.id, worker_id, expected=None)
    SqlAlchemyProjectTicketStore(db_uri).link_session(project_id, task, worker_id)
    failed, text = await _call(
        client,
        worker,
        "memory_write",
        parse_json=False,
        path="/project/gotchas/ci",
        text="The large pool halves CI time.",
        source={"kind": "ci_run", "ref": "run 42"},
    )
    assert not failed, text
    entry = await _board(client, project_id, "/project/gotchas/ci")
    assert entry is not None and entry["source"]["kind"] == "ci_run", entry
    failed, text = await _call(
        client,
        worker,
        "memory_write",
        parse_json=False,
        path="/project/gotchas/flaky",
        text="Skip the flaky test.",
    )
    assert not failed, text
    assert await _board(client, project_id, "/project/gotchas/flaky") is None
    personal = f"/agents/{project_id}/gotchas/flaky"
    assert await _own(client, BOB, personal) == "Skip the flaky test."
    assert await _own(client, ALICE, personal) is None

    # Bob deletes what came from him (his chat's save, his task's finding), not Alice's
    # entry; Alice, a Manager, deletes any.
    entry_url = f"/v1/projects/{project_id}/memory/entry"
    put = await client.put(
        entry_url, headers=_person(ALICE), json={"path": "/project/team/owner", "text": "Alice."}
    )
    assert put.status_code == 200, put.text
    refused = await client.delete(
        entry_url, headers=_person(BOB), params={"path": "/project/team/owner"}
    )
    assert refused.status_code == 403, refused.text
    own = await client.delete(
        entry_url, headers=_person(BOB), params={"path": "/project/gotchas/ci"}
    )
    assert own.status_code == 200 and own.json() == {"deleted": True}, own.text
    for path in ("/project/decisions/ci", "/project/team/owner"):
        managed = await client.delete(entry_url, headers=_person(ALICE), params={"path": path})
        assert managed.status_code == 200 and managed.json() == {"deleted": True}, managed.text
