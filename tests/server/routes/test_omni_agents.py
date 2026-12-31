"""Omni Agents API (``/v1/omni-agents``) over HTTP with real stores.

Agents are hidden projects and a person's thread is their labeled chat on the
agent's project, so these journeys check the project and session APIs agree.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI

from omnigent.factory.agent_worker_harness import saved_worker_harness
from omnigent.runtime.agent_cache import AgentCache
from omnigent.server.app import create_app
from omnigent.server.auth import LEVEL_OWNER, UnifiedAuthProvider
from omnigent.server.omni_agents import THREAD_LABEL_KEY, omni_project_id
from omnigent.stores.agent_store.sqlalchemy_store import SqlAlchemyAgentStore
from omnigent.stores.artifact_store.local import LocalArtifactStore
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.file_store.sqlalchemy_store import SqlAlchemyFileStore
from omnigent.stores.permission_store.sqlalchemy_store import SqlAlchemyPermissionStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore

ALICE = "alice@example.com"
BOB = "bob@example.com"


def _as(user: str) -> dict[str, str]:
    return {"X-Forwarded-Email": user}


@dataclass
class Stores:
    conversations: SqlAlchemyConversationStore
    permissions: SqlAlchemyPermissionStore


@pytest.fixture()
def stores(db_uri: str) -> Stores:
    return Stores(SqlAlchemyConversationStore(db_uri), SqlAlchemyPermissionStore(db_uri))


@pytest.fixture()
def app(runtime_init: None, db_uri: str, tmp_path: Path, stores: Stores) -> FastAPI:
    artifact_store = LocalArtifactStore(str(tmp_path / "artifacts"))
    return create_app(
        agent_store=SqlAlchemyAgentStore(db_uri),
        file_store=SqlAlchemyFileStore(db_uri),
        conversation_store=stores.conversations,
        artifact_store=artifact_store,
        agent_cache=AgentCache(artifact_store=artifact_store, cache_dir=tmp_path / "cache"),
        project_store=SqlAlchemyProjectStore(db_uri),
        auth_provider=UnifiedAuthProvider(source="header", local_single_user=False),
        permission_store=stores.permissions,
    )


@pytest_asyncio.fixture()
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


def _chat(stores: Stores, owner: str, project_id: str | None) -> str:
    """A chat filed in *project_id* and owned by *owner*, as session create leaves it."""
    conversation = stores.conversations.create_conversation(project_id=project_id)
    stores.permissions.grant(owner, conversation.id, LEVEL_OWNER)
    return conversation.id


async def test_omni_exists_on_first_list_and_only_once(client: httpx.AsyncClient) -> None:
    first, second = await asyncio.gather(
        client.get("/v1/omni-agents", headers=_as(ALICE)),
        client.get("/v1/omni-agents", headers=_as(ALICE)),
    )
    assert first.status_code == 200, first.text
    assert second.status_code == 200, second.text
    agents = first.json()["data"]
    assert [agent["name"] for agent in agents] == ["Omni"]
    omni = agents[0]
    assert omni["builtin"] == "omni"
    assert omni["description"] == "your chief of staff, who takes work off your plate"
    assert omni["owner"] == omni["identity"] == ALICE
    assert omni["id"] == omni_project_id(ALICE)
    assert second.json()["data"][0]["id"] == omni["id"]
    # Bob gets his own Omni, never Alice's.
    bob = (await client.get("/v1/omni-agents/omni", headers=_as(BOB))).json()
    assert bob["id"] != omni["id"] and bob["owner"] == BOB


async def test_create_list_update_and_hidden_from_projects(client: httpx.AsyncClient) -> None:
    created = await client.post(
        "/v1/omni-agents",
        json={"name": "Authoring PRs", "description": "turns fixes into PRs", "instructions": "x"},
        headers=_as(ALICE),
    )
    assert created.status_code == 200, created.text
    agent = created.json()
    listed = (await client.get("/v1/omni-agents", headers=_as(ALICE))).json()["data"]
    assert [a["name"] for a in listed] == ["Omni", "Authoring PRs"]

    patched = await client.patch(
        f"/v1/omni-agents/{agent['id']}",
        json={"name": "PR author", "instructions": "never merge"},
        headers=_as(ALICE),
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["name"] == "PR author"
    assert patched.json()["instructions"] == "never merge"
    assert patched.json()["description"] == "turns fixes into PRs"

    # Omni keeps its name.
    renamed = await client.patch(
        "/v1/omni-agents/omni", json={"name": "Not Omni"}, headers=_as(ALICE)
    )
    assert renamed.status_code == 400

    # Agent projects are flagged in the sidebar's project list; plain ones aren't.
    await client.post("/v1/projects", json={"name": "Plain"}, headers=_as(ALICE))
    summaries = (await client.get("/v1/sessions/projects", headers=_as(ALICE))).json()
    flags = {row["name"]: row["omni_agent_id"] for row in summaries}
    assert flags == {"Omni": omni_project_id(ALICE), "PR author": agent["id"], "Plain": None}

    # Bob can't see or change Alice's agent.
    assert (
        await client.get(f"/v1/omni-agents/{agent['id']}", headers=_as(BOB))
    ).status_code == 404
    assert [
        a["name"] for a in (await client.get("/v1/omni-agents", headers=_as(BOB))).json()["data"]
    ] == ["Omni"]


async def test_model_and_effort_are_saved_read_and_cleared(client: httpx.AsyncClient) -> None:
    created = await client.post("/v1/omni-agents", json={"name": "Picky"}, headers=_as(ALICE))
    agent = created.json()
    assert (agent["model"], agent["effort"]) == (None, None)
    url = f"/v1/omni-agents/{agent['id']}"

    saved = await client.patch(url, json={"model": "sonnet", "effort": "low"}, headers=_as(ALICE))
    assert saved.status_code == 200, saved.text
    assert (saved.json()["model"], saved.json()["effort"]) == ("sonnet", "low")
    read = (await client.get(url, headers=_as(ALICE))).json()
    assert (read["model"], read["effort"]) == ("sonnet", "low")

    # A null clears only the field it names; one left out is untouched.
    effort_only = await client.patch(url, json={"effort": None}, headers=_as(ALICE))
    assert (effort_only.json()["model"], effort_only.json()["effort"]) == ("sonnet", None)
    cleared = await client.patch(url, json={"model": None}, headers=_as(ALICE))
    assert (cleared.json()["model"], cleared.json()["effort"]) == (None, None)

    # A value the launch can't take is refused and nothing is saved.
    refused = await client.patch(url, json={"model": "bad model; rm"}, headers=_as(ALICE))
    assert refused.status_code == 400
    assert (await client.get(url, headers=_as(ALICE))).json()["model"] is None

    # Bob can't set Alice's agent's model.
    assert (await client.patch(url, json={"model": "sonnet"}, headers=_as(BOB))).status_code == 404


async def test_model_and_effort_picked_at_create_are_saved(
    client: httpx.AsyncClient, db_uri: str
) -> None:
    created = await client.post(
        "/v1/omni-agents",
        json={"chosen_name": "Writer", "model": "opus", "effort": "medium"},
        headers=_as(ALICE),
    )
    assert created.status_code == 200, created.text
    agent = created.json()
    assert (agent["model"], agent["effort"]) == ("opus", "medium")
    read = (await client.get(f"/v1/omni-agents/{agent['id']}", headers=_as(ALICE))).json()
    assert (read["model"], read["effort"]) == ("opus", "medium")
    # Where the board's session defaults keep them, so chats and workers read the same value.
    project = SqlAlchemyProjectStore(db_uri).get(agent["id"], user_id=ALICE)
    assert project is not None
    assert (project.config["model"], project.config["effort"]) == ("opus", "medium")

    before = (await client.get("/v1/omni-agents", headers=_as(ALICE))).json()["data"]
    refused = await client.post(
        "/v1/omni-agents", json={"name": "Bad", "model": "bad model; rm"}, headers=_as(ALICE)
    )
    assert refused.status_code == 400, refused.text
    after = (await client.get("/v1/omni-agents", headers=_as(ALICE))).json()["data"]
    assert [a["id"] for a in after] == [a["id"] for a in before]


async def test_thread_claim_keeps_one_per_person(
    stores: Stores, client: httpx.AsyncClient
) -> None:
    omni = (await client.get("/v1/omni-agents/omni", headers=_as(ALICE))).json()
    url = f"/v1/omni-agents/{omni['id']}/thread"
    assert (await client.get(url, headers=_as(ALICE))).json()["conversation_id"] is None

    first = _chat(stores, ALICE, omni["id"])
    second = _chat(stores, ALICE, omni["id"])
    claimed = (await client.put(url, json={"conversation_id": first}, headers=_as(ALICE))).json()
    assert claimed == {
        "object": "omni_agent.thread",
        "agent_id": omni["id"],
        "conversation_id": first,
        "claimed": True,
    }
    # A second tab's chat loses to the older thread and is archived.
    lost = (await client.put(url, json={"conversation_id": second}, headers=_as(ALICE))).json()
    assert lost["conversation_id"] == first and lost["claimed"] is False
    assert stores.conversations.get_conversation(second).archived
    assert (await client.get(url, headers=_as(ALICE))).json()["conversation_id"] == first
    labels = stores.conversations.get_labels(first, (THREAD_LABEL_KEY,))
    assert labels == {THREAD_LABEL_KEY: omni["id"]}

    # Someone else's chat, or a chat on another project, can't be claimed.
    bobs = _chat(stores, BOB, omni["id"])
    refused = await client.put(url, json={"conversation_id": bobs}, headers=_as(ALICE))
    assert refused.status_code == 400
    stray = _chat(stores, ALICE, None)
    refused = await client.put(url, json={"conversation_id": stray}, headers=_as(ALICE))
    assert refused.status_code == 400

    # An archived thread no longer counts, so the next open starts a new one.
    stores.conversations.update_conversation(first, archived=True)
    assert (await client.get(url, headers=_as(ALICE))).json()["conversation_id"] is None


async def test_reset_omni_archives_thread_and_restores_defaults(
    stores: Stores, client: httpx.AsyncClient
) -> None:
    omni = (await client.get("/v1/omni-agents/omni", headers=_as(ALICE))).json()
    await client.patch(
        "/v1/omni-agents/omni",
        json={"description": "changed", "instructions": "changed"},
        headers=_as(ALICE),
    )
    thread = _chat(stores, ALICE, omni["id"])
    url = f"/v1/omni-agents/{omni['id']}/thread"
    await client.put(url, json={"conversation_id": thread}, headers=_as(ALICE))

    reset = await client.post("/v1/omni-agents/omni/reset", headers=_as(ALICE))
    assert reset.status_code == 200, reset.text
    assert reset.json()["id"] == omni["id"]
    assert reset.json()["description"] == "your chief of staff, who takes work off your plate"
    assert reset.json()["instructions"] == omni["instructions"]
    assert stores.conversations.get_conversation(thread).archived
    assert (await client.get(url, headers=_as(ALICE))).json()["conversation_id"] is None


async def test_update_keeps_block_keys_it_does_not_own(
    client: httpx.AsyncClient, db_uri: str
) -> None:
    created = await client.post("/v1/omni-agents", json={"name": "Builder"}, headers=_as(ALICE))
    agent = created.json()
    assert agent["worker_harness"] is None
    projects = SqlAlchemyProjectStore(db_uri)
    project = projects.get(agent["id"], user_id=ALICE)
    assert project is not None
    block = {**project.config["omni_agent"], "worker_harness": "codex"}
    projects.update(agent["id"], user_id=ALICE, config={**project.config, "omni_agent": block})

    patched = await client.patch(
        f"/v1/omni-agents/{agent['id']}",
        json={"name": "Builder 2", "instructions": "Ship it."},
        headers=_as(ALICE),
    )
    assert patched.status_code == 200, patched.text
    body = patched.json()
    assert (body["name"], body["instructions"], body["worker_harness"]) == (
        "Builder 2",
        "Ship it.",
        "codex",
    )


async def test_an_agent_created_on_codex_saves_codex_for_settings_and_chat(
    client: httpx.AsyncClient, db_uri: str
) -> None:
    created = await client.post(
        "/v1/omni-agents",
        json={
            "chosen_name": "Reviewer",
            "worker_harness": "codex-native",
            "chat_agent_id": "ag_codex",
        },
        headers=_as(ALICE),
    )
    assert created.status_code == 200, created.text
    agent = created.json()
    assert (agent["worker_harness"], agent["name"]) == ("codex-native", "Reviewer")

    project = SqlAlchemyProjectStore(db_uri).get(agent["id"], user_id=ALICE)
    assert project is not None
    # The settings row reads the saved harness; the chat composer seeds from the project's
    # saved agent. Both come from the create, so neither falls back to the default.
    assert saved_worker_harness(project.config) == "codex-native"
    assert project.config["agent_id"] == "ag_codex"


async def test_a_create_naming_a_non_native_harness_is_refused(client: httpx.AsyncClient) -> None:
    before = (await client.get("/v1/omni-agents", headers=_as(ALICE))).json()["data"]
    refused = await client.post(
        "/v1/omni-agents",
        json={"name": "Builder", "worker_harness": "claude-sdk", "chat_agent_id": "ag_sdk"},
        headers=_as(ALICE),
    )
    assert refused.status_code == 400, refused.text
    after = (await client.get("/v1/omni-agents", headers=_as(ALICE))).json()["data"]
    assert [a["id"] for a in after] == [a["id"] for a in before]


async def test_omni_comes_back_after_its_marker_is_dropped(
    client: httpx.AsyncClient, db_uri: str
) -> None:
    omni = (await client.get("/v1/omni-agents", headers=_as(ALICE))).json()["data"][0]
    projects = SqlAlchemyProjectStore(db_uri)
    project = projects.get(omni["id"], user_id=ALICE)
    assert project is not None
    # A generic project config write that doesn't know about the agent block.
    projects.update(omni["id"], user_id=ALICE, config={})

    listed = await client.get("/v1/omni-agents", headers=_as(ALICE))
    assert listed.status_code == 200, listed.text
    first = listed.json()["data"][0]
    assert (first["id"], first["builtin"]) == (omni["id"], omni["builtin"])


async def test_agent_made_by_an_agent_nests_until_promoted(
    client: httpx.AsyncClient, db_uri: str
) -> None:
    omni = (await client.get("/v1/omni-agents", headers=_as(ALICE))).json()["data"][0]
    made = await client.post(
        "/v1/omni-agents",
        json={"name": "Deploys", "instructions": "Ship on Tuesdays.", "created_by": omni["id"]},
        headers=_as(ALICE),
    )
    assert made.status_code == 200, made.text
    deploys = made.json()
    assert (deploys["created_by"], deploys["parent_id"], deploys["is_new"]) == (
        omni["id"],
        omni["id"],
        True,
    )
    assert "Deploys" in deploys["announcement"] and "under Omni" in deploys["announcement"]

    # Opening it clears "new"; it still nests under Omni.
    thread = await client.get(f"/v1/omni-agents/{deploys['id']}/thread", headers=_as(ALICE))
    assert thread.status_code == 200, thread.text
    listed = (await client.get("/v1/omni-agents", headers=_as(ALICE))).json()["data"]
    row = next(a for a in listed if a["id"] == deploys["id"])
    assert (row["parent_id"], row["is_new"]) == (omni["id"], False)

    before = SqlAlchemyProjectStore(db_uri).get(deploys["id"], user_id=ALICE)
    promoted = await client.post(f"/v1/omni-agents/{deploys['id']}/promote", headers=_as(ALICE))
    assert promoted.status_code == 200, promoted.text
    body = promoted.json()
    # Promote only moves it in the nav; the creator, owner and the rest stay.
    assert (body["parent_id"], body["promoted"], body["created_by"]) == (None, True, omni["id"])
    assert (body["owner"], body["instructions"], body["name"]) == (
        ALICE,
        "Ship on Tuesdays.",
        "Deploys",
    )
    after = SqlAlchemyProjectStore(db_uri).get(deploys["id"], user_id=ALICE)
    assert before is not None and after is not None
    unchanged = {k: v for k, v in after.config.items() if k != "omni_agent"}
    assert unchanged == {k: v for k, v in before.config.items() if k != "omni_agent"}
    assert after.user_id == before.user_id

    # Editing it later keeps its place in the nav.
    await client.patch(
        f"/v1/omni-agents/{deploys['id']}", json={"description": "Releases"}, headers=_as(ALICE)
    )
    again = (await client.get(f"/v1/omni-agents/{deploys['id']}", headers=_as(ALICE))).json()
    assert (again["parent_id"], again["promoted"]) == (None, True)


async def test_creator_must_be_one_of_the_callers_agents(client: httpx.AsyncClient) -> None:
    alices = (await client.get("/v1/omni-agents", headers=_as(ALICE))).json()["data"][0]
    refused = await client.post(
        "/v1/omni-agents",
        json={"name": "Sneaky", "created_by": alices["id"]},
        headers=_as(BOB),
    )
    assert refused.status_code == 404, refused.text
