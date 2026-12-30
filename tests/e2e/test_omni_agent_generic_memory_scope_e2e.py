"""E2E: an Omni Agent's chat keeps the generic memory tools to that agent's subtree.

Drives a real ``omnigent server`` subprocess (Factory and memory on, header auth). The
``memory_*`` tools reach ``/v1/memory`` with the calling session in the orchestration
header. From a session on an agent's board they read and change only
``/agents/<agent>/``, so a "from now on" remark can't land in the person's
account-wide entries; a session outside any agent keeps all of the person's memory.
"""

from __future__ import annotations

import uuid

import httpx

from omnigent.omni_agents.memory import preferences_path
from omnigent.runner.identity import (
    ORCHESTRATION_SOURCE_HEADER,
    RUNNER_TUNNEL_TOKEN_HEADER,
    token_bound_runner_id,
)
from omnigent.server.auth import LEVEL_OWNER
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.permission_store.sqlalchemy_store import SqlAlchemyPermissionStore
from tests.e2e.test_omni_agent_person_scope_e2e import factory_server  # noqa: F401
from tests.server.routes.test_factory_identity_sessions import ALICE, IDENTITY_AGENT_ID
from tests.server.test_omni_agent_scope import _session
from tests.server.test_omni_agent_sessions import _agent_project

_PERSON = {"X-Forwarded-Email": ALICE}


def _unfiled_session(db_uri: str, *, parent: str | None = None) -> dict[str, str]:
    """Headers of a verified tool call from an Alice session filed in no project.

    With *parent*, it's a helper that session started: helpers are stored unfiled and
    follow their parent's filing.
    """
    conversations = SqlAlchemyConversationStore(db_uri)
    session = conversations.create_conversation(
        title="Unfiled", agent_id=IDENTITY_AGENT_ID, parent_conversation_id=parent
    )
    SqlAlchemyPermissionStore(db_uri).grant(ALICE, session.id, LEVEL_OWNER)
    token = f"runner-{uuid.uuid4().hex}"
    conversations.set_runner_id(session.id, token_bound_runner_id(token))
    return {
        "X-Forwarded-Email": ALICE,
        ORCHESTRATION_SOURCE_HEADER: session.id,
        RUNNER_TUNNEL_TOKEN_HEADER: token,
    }


async def test_an_agents_chat_reads_and_writes_only_its_own_subtree(
    factory_server: tuple[httpx.AsyncClient, str],  # noqa: F811
) -> None:
    client, db_uri = factory_server
    project_id = _agent_project(db_uri)
    activated = await client.post(f"/v1/omni-agents/{project_id}/activate", headers=_PERSON)
    assert activated.status_code == 200, activated.text
    root = f"/agents/{project_id}"
    entry = "/v1/memory/entry"

    saved = await client.put(
        entry, headers=_PERSON, json={"path": "/user/preferences", "content": "Short answers."}
    )
    assert saved.status_code == 200, saved.text
    before = saved.json()

    chat = _session(db_uri, project_id, ALICE)
    refused = await client.put(
        entry, headers=chat, json={"path": "/user/preferences", "content": "Numbered lists."}
    )
    assert refused.status_code == 403, refused.text
    assert preferences_path(project_id) in refused.text
    for call in (client.get, client.delete):
        response = await call(entry, headers=chat, params={"path": "/user/preferences"})
        assert response.status_code == 403, response.text
    # A path that only starts with the root's text is another agent's.
    sibling = await client.put(
        entry, headers=chat, json={"path": f"{root}x/preferences", "content": "Numbered lists."}
    )
    assert sibling.status_code == 403, sibling.text
    after = await client.get(entry, headers=_PERSON, params={"path": "/user/preferences"})
    assert after.status_code == 200, after.text
    assert after.json()["content"] == "Short answers."
    assert after.json()["updated_at"] == before["updated_at"]

    written = await client.put(
        entry,
        headers=chat,
        json={"path": preferences_path(project_id), "content": "Numbered lists."},
    )
    assert written.status_code == 200, written.text
    mine = await client.get(entry, headers=_PERSON, params={"path": preferences_path(project_id)})
    assert mine.status_code == 200 and mine.json()["content"] == "Numbered lists.", mine.text

    # Listing from the chat sees only the agent's subtree, whatever prefix it asks for.
    for params in ({}, {"prefix": "/"}, {"prefix": "/agents"}, {"prefix": root}):
        listed = await client.get("/v1/memory/entries", headers=chat, params=params)
        assert listed.status_code == 200, listed.text
        paths = [item["path"] for item in listed.json()["entries"]]
        assert paths == [preferences_path(project_id)], (params, paths)
    # The usual places outside it list as empty, so startup indexing still works.
    for prefix in ("/user", "/feedback", f"{root}x"):
        outside = await client.get("/v1/memory/entries", headers=chat, params={"prefix": prefix})
        assert outside.status_code == 200 and outside.json()["entries"] == [], outside.text

    # A helper the chat started is held to the same subtree.
    helper = _unfiled_session(db_uri, parent=chat[ORCHESTRATION_SOURCE_HEADER])
    refused = await client.put(
        entry, headers=helper, json={"path": "/user/preferences", "content": "Numbered lists."}
    )
    assert refused.status_code == 403, refused.text
    listed = await client.get("/v1/memory/entries", headers=helper)
    assert [item["path"] for item in listed.json()["entries"]] == [preferences_path(project_id)]
    deleted = await client.delete(
        entry, headers=helper, params={"path": preferences_path(project_id)}
    )
    assert deleted.status_code == 200 and deleted.json()["deleted"], deleted.text
    rewritten = await client.put(
        entry,
        headers=chat,
        json={"path": preferences_path(project_id), "content": "Numbered lists."},
    )
    assert rewritten.status_code == 200, rewritten.text

    # A session outside any agent still reaches the person's account-wide entries.
    plain = _unfiled_session(db_uri)
    read = await client.get(entry, headers=plain, params={"path": "/user/preferences"})
    assert read.status_code == 200 and read.json()["content"] == "Short answers.", read.text
    listed = await client.get("/v1/memory/entries", headers=plain)
    assert listed.status_code == 200, listed.text
    assert {item["path"] for item in listed.json()["entries"]} == {
        "/user/preferences",
        preferences_path(project_id),
    }

    # The person still manages all of it themselves.
    for path in ("/user/preferences", preferences_path(project_id)):
        read = await client.get(entry, headers=_PERSON, params={"path": path})
        assert read.status_code == 200, read.text


async def test_a_runner_call_naming_no_session_reaches_none_of_the_persons_memory(
    factory_server: tuple[httpx.AsyncClient, str],  # noqa: F811
) -> None:
    client, db_uri = factory_server
    project_id = _agent_project(db_uri)
    activated = await client.post(f"/v1/omni-agents/{project_id}/activate", headers=_PERSON)
    assert activated.status_code == 200, activated.text
    entry = "/v1/memory/entry"
    saved = await client.put(
        entry, headers=_PERSON, json={"path": "/user/preferences", "content": "Short answers."}
    )
    assert saved.status_code == 200, saved.text
    before = saved.json()

    # The agent chat's runner, calling with its token but without naming a session.
    chat = _session(db_uri, project_id, ALICE)
    token_only = {
        "X-Forwarded-Email": ALICE,
        RUNNER_TUNNEL_TOKEN_HEADER: chat[RUNNER_TUNNEL_TOKEN_HEADER],
    }
    for blank in ({}, {ORCHESTRATION_SOURCE_HEADER: ""}):
        headers = {**token_only, **blank}
        written = await client.put(
            entry, headers=headers, json={"path": "/user/preferences", "content": "Lists."}
        )
        assert written.status_code == 403, written.text
        for call in (client.get, client.delete):
            response = await call(entry, headers=headers, params={"path": "/user/preferences"})
            assert response.status_code == 403, response.text
        listed = await client.get("/v1/memory/entries", headers=headers)
        assert listed.status_code == 403, listed.text
        searched = await client.post(
            "/v1/memory/search", headers=headers, json={"query": "answers"}
        )
        assert searched.status_code == 403, searched.text
        batch = await client.post(
            "/v1/memory/entries:batchDelete",
            headers=headers,
            json={"paths": ["/user/preferences"]},
        )
        assert batch.status_code == 403, batch.text

    kept = await client.get(entry, headers=_PERSON, params={"path": "/user/preferences"})
    assert kept.status_code == 200, kept.text
    assert kept.json()["content"] == "Short answers."
    assert kept.json()["updated_at"] == before["updated_at"]
