"""E2E: Alice shares an agent with Bob; each sees it and has their own thread with it.

Starts a real ``omnigent server`` subprocess with Factory on and header auth, then
drives it over HTTP only, the way the web app does: Alice makes the agent and shares
it from its project's share list, then each person starts a chat on the agent and
claims it as their thread.
"""

from __future__ import annotations

import json
from typing import Any

import httpx

from omnigent.server.omni_agents import THREAD_LABEL_KEY
from tests.e2e.test_omni_agent_person_scope_e2e import factory_server  # noqa: F401
from tests.server.helpers import build_agent_bundle
from tests.server.routes.test_factory_identity_sessions import ALICE, IDENTITY_AGENT_ID
from tests.server.routes.test_factory_routes import BOB

STRANGER = "dave@example.com"
VIEWER = "carol@example.com"
MANAGER = "erin@example.com"


def _as(user: str) -> dict[str, str]:
    return {"X-Forwarded-Email": user}


async def _start_thread(client: httpx.AsyncClient, user: str, agent: dict[str, Any]) -> str:
    created = await client.post(
        "/v1/sessions",
        json={
            "project_id": agent["project_id"],
            "agent_id": IDENTITY_AGENT_ID,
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
    assert claimed.json()["conversation_id"] == conversation_id
    return conversation_id


async def test_a_shared_agent_shows_for_both_people_with_a_thread_each(
    factory_server: tuple[httpx.AsyncClient, str],  # noqa: F811
) -> None:
    client, _ = factory_server
    created = await client.post(
        "/v1/omni-agents",
        json={"name": "Release desk", "instructions": "Keep releases moving."},
        headers=_as(ALICE),
    )
    assert created.status_code == 200, created.text
    agent = created.json()
    opened = await client.get(f"/v1/omni-agents/{agent['id']}/thread", headers=_as(ALICE))
    assert opened.status_code == 200, opened.text

    # Before it's shared, Bob doesn't see it.
    before = (await client.get("/v1/omni-agents", headers=_as(BOB))).json()["data"]
    assert agent["id"] not in {row["id"] for row in before}

    granted = await client.put(
        f"/v1/projects/{agent['project_id']}/factory/shares/{BOB}",
        headers=_as(ALICE),
        json={"level": "editor"},
    )
    assert granted.status_code == 200, granted.text

    # Both people list it: Alice as its owner, Bob under what's shared with him.
    for user, access in ((ALICE, "owner"), (BOB, "editor")):
        listed = await client.get("/v1/omni-agents", headers=_as(user))
        assert listed.status_code == 200, listed.text
        rows = [row for row in listed.json()["data"] if row["id"] == agent["id"]]
        assert [(row["access"], row["shared"], row["owner"]) for row in rows] == [
            (access, user != ALICE, ALICE)
        ]
    stranger = (await client.get("/v1/omni-agents", headers=_as(STRANGER))).json()["data"]
    assert agent["id"] not in {row["id"] for row in stranger}

    # Each starts a chat with it and gets a thread of their own.
    alices = await _start_thread(client, ALICE, agent)
    bobs = await _start_thread(client, BOB, agent)
    assert alices != bobs
    for user, thread in ((ALICE, alices), (BOB, bobs)):
        read = await client.get(f"/v1/omni-agents/{agent['id']}/thread", headers=_as(user))
        assert read.status_code == 200, read.text
        assert read.json()["conversation_id"] == thread

    # A second chat Bob starts doesn't replace his thread; it's folded into it.
    again = await client.post(
        "/v1/sessions",
        json={"project_id": agent["project_id"], "agent_id": IDENTITY_AGENT_ID},
        headers=_as(BOB),
    )
    assert again.status_code == 201, again.text
    folded = await client.put(
        f"/v1/omni-agents/{agent['id']}/thread",
        json={"conversation_id": again.json()["id"]},
        headers=_as(BOB),
    )
    assert folded.status_code == 200, folded.text
    assert folded.json() == {
        "object": "omni_agent.thread",
        "agent_id": agent["id"],
        "conversation_id": bobs,
        "claimed": False,
    }

    # Bob's thread is his to open; Alice's isn't, and he can't claim it.
    assert (await client.get(f"/v1/sessions/{bobs}", headers=_as(BOB))).status_code == 200
    assert (await client.get(f"/v1/sessions/{alices}", headers=_as(BOB))).status_code in (
        403,
        404,
    )
    stolen = await client.put(
        f"/v1/omni-agents/{agent['id']}/thread",
        json={"conversation_id": alices},
        headers=_as(BOB),
    )
    assert stolen.status_code == 400

    # Once Alice takes the share back, Bob no longer has the agent.
    revoked = await client.delete(
        f"/v1/projects/{agent['project_id']}/factory/shares/{BOB}", headers=_as(ALICE)
    )
    assert revoked.status_code in (200, 204), revoked.text
    after = (await client.get("/v1/omni-agents", headers=_as(BOB))).json()["data"]
    assert agent["id"] not in {row["id"] for row in after}
    gone = await client.get(f"/v1/omni-agents/{agent['id']}/thread", headers=_as(BOB))
    assert gone.status_code == 404


async def test_an_editor_starts_a_chat_with_a_shared_agent_and_a_viewer_is_refused(
    factory_server: tuple[httpx.AsyncClient, str],  # noqa: F811
) -> None:
    client, _ = factory_server
    created = await client.post(
        "/v1/omni-agents",
        json={"name": "Support desk", "instructions": "Answer tickets."},
        headers=_as(ALICE),
    )
    assert created.status_code == 200, created.text
    agent = created.json()
    opened = await client.get(f"/v1/omni-agents/{agent['id']}/thread", headers=_as(ALICE))
    assert opened.status_code == 200, opened.text
    for user, level in ((BOB, "editor"), (VIEWER, "viewer")):
        granted = await client.put(
            f"/v1/projects/{agent['project_id']}/factory/shares/{user}",
            headers=_as(ALICE),
            json={"level": level},
        )
        assert granted.status_code == 200, granted.text

    async def chat(user: str, *, upload: bool) -> httpx.Response:
        # Native terminal chats upload their agent bundle; the web composer sends JSON.
        if upload:
            return await client.post(
                "/v1/sessions",
                data={"metadata": json.dumps({"project_id": agent["project_id"]})},
                files={"bundle": ("agent.tar.gz", build_agent_bundle("chat"), "application/gzip")},
                headers=_as(user),
            )
        return await client.post(
            "/v1/sessions",
            json={"project_id": agent["project_id"], "agent_id": IDENTITY_AGENT_ID},
            headers=_as(user),
        )

    for upload in (False, True):
        # The Editor's chat is filed in the agent's project and is his own.
        started = await chat(BOB, upload=upload)
        assert started.status_code == 201, started.text
        session_id = started.json()["session_id" if upload else "id"]
        session = await client.get(f"/v1/sessions/{session_id}", headers=_as(BOB))
        assert session.status_code == 200, session.text
        assert session.json()["project_id"] == agent["project_id"]

        # The Viewer can read the agent but not chat with it, and nothing is left behind.
        # The refusal looks like an unknown project, as it does to a stranger.
        listed = (await client.get("/v1/omni-agents", headers=_as(VIEWER))).json()["data"]
        assert [row["access"] for row in listed if row["id"] == agent["id"]] == ["viewer"]
        refused = await chat(VIEWER, upload=upload)
        assert refused.status_code == 404, refused.text
        mine = await client.get("/v1/sessions", params={"visibility": "all"}, headers=_as(VIEWER))
        assert mine.status_code == 200, mine.text
        assert mine.json()["data"] == []
        assert (await chat(STRANGER, upload=upload)).status_code == 404


async def test_a_manager_cannot_post_into_an_editors_thread(
    factory_server: tuple[httpx.AsyncClient, str],  # noqa: F811
) -> None:
    client, _ = factory_server
    created = await client.post(
        "/v1/omni-agents",
        json={"name": "Deploy desk", "instructions": "Keep deploys moving."},
        headers=_as(ALICE),
    )
    assert created.status_code == 200, created.text
    agent = created.json()
    opened = await client.get(f"/v1/omni-agents/{agent['id']}/thread", headers=_as(ALICE))
    assert opened.status_code == 200, opened.text
    for user, level in ((BOB, "editor"), (MANAGER, "manager")):
        granted = await client.put(
            f"/v1/projects/{agent['project_id']}/factory/shares/{user}",
            headers=_as(ALICE),
            json={"level": level},
        )
        assert granted.status_code == 200, granted.text
    bobs = await _start_thread(client, BOB, agent)
    alices = await _start_thread(client, ALICE, agent)
    message = {
        "type": "message",
        "data": {"role": "user", "content": [{"type": "input_text", "text": "Ship it."}]},
    }

    # The Manager can neither open nor post into Bob's thread, nor the owner's.
    for thread in (bobs, alices):
        read = await client.get(f"/v1/sessions/{thread}", headers=_as(MANAGER))
        assert read.status_code in (403, 404), read.text
        posted = await client.post(
            f"/v1/sessions/{thread}/events", json=message, headers=_as(MANAGER)
        )
        assert posted.status_code in (403, 404), posted.text
    # Bob's own post passes the access check; it only waits on a runner, which this
    # server has none of.
    own = await client.post(f"/v1/sessions/{bobs}/events", json=message, headers=_as(BOB))
    assert own.json()["error"]["code"] == "runner_unavailable", own.text
    # The Manager still manages the agent.
    renamed = await client.patch(
        f"/v1/omni-agents/{agent['id']}", json={"name": "Deploy crew"}, headers=_as(MANAGER)
    )
    assert renamed.status_code == 200, renamed.text
