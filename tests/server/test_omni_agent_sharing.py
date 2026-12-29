"""Sharing an agent: it shows in each grantee's Agents list, and each has their own thread.

Runs through the real server app. Alice owns the agent and shares it through its
project's shares: Bob is an Editor, Carol a Viewer and Erin a Manager; Dave has no
access.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from omnigent.factory.project_settings import SqlAlchemyFactorySettingsStore
from omnigent.server.auth import LEVEL_OWNER
from omnigent.server.omni_agents import THREAD_LABEL_KEY
from omnigent.stores.conversation_store import PROJECT_IDENTITY_LABEL_KEY
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.permission_store.sqlalchemy_store import SqlAlchemyPermissionStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    HEADERS,
    PROJECT_AGENT_ID,
    client_for,  # noqa: F401
)

pytestmark = pytest.mark.asyncio

BOB = "bob@example.com"
CAROL = "carol@example.com"
DAVE = "dave@example.com"
ERIN = "erin@example.com"


def _as(user: str) -> dict[str, str]:
    return {"X-Forwarded-Email": user}


async def _shared_agent(client: Any) -> dict[str, Any]:
    """Alice's agent, its board on, shared with Bob, Carol and Erin."""
    created = await client.post(
        "/v1/omni-agents",
        json={"name": "Release desk", "instructions": "Keep releases moving."},
        headers=HEADERS,
    )
    assert created.status_code == 200, created.text
    agent = created.json()
    # Alice opening it turns its board on; only an active board is shared.
    opened = await client.get(f"/v1/omni-agents/{agent['id']}/thread", headers=HEADERS)
    assert opened.status_code == 200, opened.text
    shares = f"/v1/projects/{agent['project_id']}/factory/shares"
    for user, level in ((BOB, "editor"), (CAROL, "viewer"), (ERIN, "manager")):
        granted = await client.put(f"{shares}/{user}", headers=HEADERS, json={"level": level})
        assert granted.status_code == 200, granted.text
    return agent


async def _start_thread(client: Any, user: str, agent: dict[str, Any]) -> str:
    """Start *user*'s chat on the agent the way the composer does, and claim it."""
    created = await client.post(
        "/v1/sessions",
        json={
            "project_id": agent["project_id"],
            "agent_id": PROJECT_AGENT_ID,
            "labels": {THREAD_LABEL_KEY: agent["id"]},
        },
        headers=_as(user),
    )
    assert created.status_code == 201, created.text
    conversation_id = created.json()["id"]
    claimed = await client.put(
        f"/v1/omni-agents/{agent['id']}/thread",
        json={"conversation_id": conversation_id},
        headers=_as(user),
    )
    assert claimed.status_code == 200, claimed.text
    assert claimed.json() == {
        "object": "omni_agent.thread",
        "agent_id": agent["id"],
        "conversation_id": conversation_id,
        "claimed": True,
    }
    return conversation_id


async def test_a_shared_agent_is_listed_for_each_grantee_with_their_access(
    client_for: Any,  # noqa: F811
) -> None:
    client = client_for("factory")
    agent = await _shared_agent(client)

    for user, access in ((BOB, "editor"), (CAROL, "viewer"), (ERIN, "manager")):
        listed = await client.get("/v1/omni-agents", headers=_as(user))
        assert listed.status_code == 200, listed.text
        rows = listed.json()["data"]
        # Their own Omni first, then what's shared with them.
        assert rows[0]["builtin"] == "omni" and rows[0]["access"] == "owner"
        assert rows[0]["owner"] == user
        shared = [row for row in rows if row["id"] == agent["id"]]
        assert len(shared) == 1
        assert shared[0]["access"] == access
        assert shared[0]["shared"] is True
        assert shared[0]["owner"] == ALICE
        assert shared[0]["parent_id"] is None

        got = await client.get(f"/v1/omni-agents/{agent['id']}", headers=_as(user))
        assert got.status_code == 200, got.text
        assert got.json()["access"] == access

    own = (await client.get("/v1/omni-agents", headers=HEADERS)).json()["data"]
    mine = [row for row in own if row["id"] == agent["id"]]
    assert [(row["access"], row["shared"]) for row in mine] == [("owner", False)]

    # Someone it isn't shared with neither lists nor reads it.
    stranger = (await client.get("/v1/omni-agents", headers=_as(DAVE))).json()["data"]
    assert agent["id"] not in {row["id"] for row in stranger}
    hidden = await client.get(f"/v1/omni-agents/{agent['id']}", headers=_as(DAVE))
    assert hidden.status_code == 404
    hidden_thread = await client.get(f"/v1/omni-agents/{agent['id']}/thread", headers=_as(DAVE))
    assert hidden_thread.status_code == 404


async def test_omni_is_never_listed_as_shared(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    omni = (await client.get("/v1/omni-agents/omni", headers=HEADERS)).json()
    opened = await client.get(f"/v1/omni-agents/{omni['id']}/thread", headers=HEADERS)
    assert opened.status_code == 200, opened.text
    granted = await client.put(
        f"/v1/projects/{omni['project_id']}/factory/shares/{BOB}",
        headers=HEADERS,
        json={"level": "editor"},
    )
    assert granted.status_code == 200, granted.text

    listed = (await client.get("/v1/omni-agents", headers=_as(BOB))).json()["data"]
    assert omni["id"] not in {row["id"] for row in listed}
    assert (await client.get(f"/v1/omni-agents/{omni['id']}", headers=_as(BOB))).status_code == 404


async def test_the_owner_and_an_editor_each_have_their_own_thread(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    agent = await _shared_agent(client)

    alices = await _start_thread(client, ALICE, agent)
    bobs = await _start_thread(client, BOB, agent)
    assert alices != bobs

    for user, thread in ((ALICE, alices), (BOB, bobs)):
        read = await client.get(f"/v1/omni-agents/{agent['id']}/thread", headers=_as(user))
        assert read.status_code == 200, read.text
        assert read.json()["conversation_id"] == thread

    # Bob's chat is filed on the agent's project and is his, not Alice's.
    stored = SqlAlchemyConversationStore(db_uri).get_conversation(bobs, label_keys=())
    assert stored is not None and stored.project_id == agent["project_id"]
    assert (await client.get(f"/v1/sessions/{bobs}", headers=_as(BOB))).status_code == 200

    # Bob can't make Alice's chat his thread.
    stolen = await client.put(
        f"/v1/omni-agents/{agent['id']}/thread",
        json={"conversation_id": alices},
        headers=_as(BOB),
    )
    assert stolen.status_code == 400
    assert "isn't yours" in stolen.text


async def test_a_viewer_reads_the_agent_but_cannot_chat_with_it(
    client_for: Any,  # noqa: F811
) -> None:
    client = client_for("factory")
    agent = await _shared_agent(client)

    thread = await client.get(f"/v1/omni-agents/{agent['id']}/thread", headers=_as(CAROL))
    assert thread.status_code == 200, thread.text
    assert thread.json()["conversation_id"] is None

    refused = await client.post(
        "/v1/sessions",
        json={"project_id": agent["project_id"], "agent_id": PROJECT_AGENT_ID},
        headers=_as(CAROL),
    )
    assert refused.status_code == 404
    claimed = await client.put(
        f"/v1/omni-agents/{agent['id']}/thread",
        json={"conversation_id": "0" * 32},
        headers=_as(CAROL),
    )
    assert claimed.status_code == 403
    assert "Editor" in claimed.text


async def test_a_shared_agent_chat_takes_none_of_the_owners_launch_defaults(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    agent = await _shared_agent(client)
    projects = SqlAlchemyProjectStore(db_uri)
    project = projects.get(agent["project_id"], user_id=ALICE)
    assert project is not None
    projects.update(
        project.id,
        user_id=ALICE,
        config={**project.config, "agent_id": PROJECT_AGENT_ID, "workspace": "/alice/private"},
    )

    created = await client.post(
        "/v1/sessions",
        json={"project_id": agent["project_id"], "agent_id": PROJECT_AGENT_ID},
        headers=_as(BOB),
    )
    assert created.status_code == 201, created.text
    assert created.json().get("workspace") in (None, "")
    stored = SqlAlchemyConversationStore(db_uri).get_conversation(
        created.json()["id"], label_keys=()
    )
    assert stored is not None and stored.workspace != "/alice/private"

    # Without an agent of its own, the owner's saved agent doesn't fill in either.
    missing = await client.post(
        "/v1/sessions", json={"project_id": agent["project_id"]}, headers=_as(BOB)
    )
    assert missing.status_code in (400, 422), missing.text


async def test_an_ordinary_shared_project_still_refuses_a_grantees_new_session(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    project = SqlAlchemyProjectStore(db_uri).create(
        uuid.uuid4().hex, name="Release board", user_id=ALICE, config={}
    )
    SqlAlchemyFactorySettingsStore(db_uri).update(
        project.id, actor_user_id=ALICE, changes={"enabled": True}
    )
    granted = await client.put(
        f"/v1/projects/{project.id}/factory/shares/{BOB}",
        headers=HEADERS,
        json={"level": "editor"},
    )
    assert granted.status_code == 200, granted.text
    refused = await client.post(
        "/v1/sessions",
        json={"project_id": project.id, "agent_id": PROJECT_AGENT_ID},
        headers=_as(BOB),
    )
    assert refused.status_code == 404


async def test_a_manager_renames_a_shared_agent_and_an_editor_cannot(
    client_for: Any,  # noqa: F811
) -> None:
    client = client_for("factory")
    agent = await _shared_agent(client)

    refused = await client.patch(
        f"/v1/omni-agents/{agent['id']}", json={"name": "Bob's desk"}, headers=_as(BOB)
    )
    assert refused.status_code == 403
    renamed = await client.patch(
        f"/v1/omni-agents/{agent['id']}",
        json={"name": "Deploy desk", "description": "Ships releases"},
        headers=_as(ERIN),
    )
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["access"] == "manager"
    owners = (await client.get(f"/v1/omni-agents/{agent['id']}", headers=HEADERS)).json()
    assert (owners["name"], owners["description"]) == ("Deploy desk", "Ships releases")
    assert owners["access"] == "owner"


async def test_a_persons_thread_is_hidden_from_other_people_and_managers(
    client_for: Any,  # noqa: F811
) -> None:
    client = client_for("factory")
    agent = await _shared_agent(client)
    alices = await _start_thread(client, ALICE, agent)
    bobs = await _start_thread(client, BOB, agent)
    erins = await _start_thread(client, ERIN, agent)

    # Nobody opens another person's thread: not its Viewer or Editor, and not its
    # Manager (Erin), even the owner's.
    for user, thread in (
        (BOB, alices),
        (CAROL, alices),
        (CAROL, bobs),
        (ERIN, alices),
        (ERIN, bobs),
        (BOB, erins),
    ):
        hidden = await client.get(f"/v1/sessions/{thread}", headers=_as(user))
        assert hidden.status_code in (403, 404), (user, hidden.text)
    for user, thread in ((ALICE, alices), (BOB, bobs), (ERIN, erins)):
        own = await client.get(f"/v1/sessions/{thread}", headers=_as(user))
        assert own.status_code == 200, (user, own.text)
    # The owner still reaches them, as the agent's workers run as her.
    for thread in (bobs, erins):
        assert (await client.get(f"/v1/sessions/{thread}", headers=HEADERS)).status_code == 200

    # A chat on the agent's project that isn't (yet) anyone's thread is private too.
    plain = await client.post(
        "/v1/sessions",
        json={"project_id": agent["project_id"], "agent_id": PROJECT_AGENT_ID},
        headers=_as(BOB),
    )
    assert plain.status_code == 201, plain.text
    plain_id = plain.json()["id"]
    hidden = await client.get(f"/v1/sessions/{plain_id}", headers=_as(CAROL))
    assert hidden.status_code in (403, 404), hidden.text
    assert (await client.get(f"/v1/sessions/{plain_id}", headers=_as(BOB))).status_code == 200


def _user_message(text: str) -> dict[str, Any]:
    return {
        "type": "message",
        "data": {"role": "user", "content": [{"type": "input_text", "text": text}]},
    }


async def test_a_manager_cannot_post_into_another_persons_thread(
    client_for: Any,  # noqa: F811
) -> None:
    client = client_for("factory")
    agent = await _shared_agent(client)
    bobs = await _start_thread(client, BOB, agent)
    alices = await _start_thread(client, ALICE, agent)

    # Erin manages the agent, but she can't post into Bob's thread or Alice's.
    for user, thread in ((ERIN, bobs), (ERIN, alices)):
        posted = await client.post(
            f"/v1/sessions/{thread}/events",
            json=_user_message("Ship it."),
            headers=_as(user),
        )
        assert posted.status_code in (403, 404), (user, posted.text)
    # Bob still posts into his own: it passes the access check and only waits on a
    # runner, which this test doesn't start. And Erin still manages the agent.
    own = await client.post(
        f"/v1/sessions/{bobs}/events", json=_user_message("Ship it."), headers=_as(BOB)
    )
    assert own.json()["error"]["code"] == "runner_unavailable", own.text
    renamed = await client.patch(
        f"/v1/omni-agents/{agent['id']}", json={"name": "Release crew"}, headers=_as(ERIN)
    )
    assert renamed.status_code == 200, renamed.text


async def test_a_manager_reaches_the_agents_team_but_no_ones_chat_by_any_route(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    agent = await _shared_agent(client)
    alices = await _start_thread(client, ALICE, agent)
    # A chat of Alice's that never became her thread is still hers alone.
    unclaimed = await client.post(
        "/v1/sessions",
        json={"project_id": agent["project_id"], "agent_id": PROJECT_AGENT_ID},
        headers=HEADERS,
    )
    assert unclaimed.status_code == 201, unclaimed.text
    # One of the agent's role sessions, which run as Alice.
    conversations = SqlAlchemyConversationStore(db_uri)
    team = conversations.create_conversation(
        title="Coordinator", agent_id=PROJECT_AGENT_ID, project_id=agent["project_id"]
    )
    permissions = SqlAlchemyPermissionStore(db_uri)
    permissions.grant(ALICE, team.id, LEVEL_OWNER)
    conversations.set_labels(team.id, {PROJECT_IDENTITY_LABEL_KEY: uuid.uuid4().hex})

    for chat in (alices, unclaimed.json()["id"]):
        for method, path, body in (
            ("GET", f"/v1/sessions/{chat}", None),
            ("GET", f"/v1/sessions/{chat}/items", None),
            ("POST", f"/v1/sessions/{chat}/events", {"type": "interrupt", "data": {}}),
        ):
            refused = await client.request(method, path, json=body, headers=_as(ERIN))
            assert refused.status_code in (403, 404), (path, refused.text)
    for path in (f"/v1/sessions/{team.id}", f"/v1/sessions/{team.id}/items"):
        seen = await client.get(path, headers=_as(ERIN))
        assert seen.status_code == 200, (path, seen.text)
