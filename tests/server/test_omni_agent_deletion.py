"""Deleting an Omni Agent archives what it owns, and restoring it brings all of it back."""

from __future__ import annotations

import asyncio
import time
import uuid
from typing import Any

import httpx
import pytest

from omnigent.entities import MessageData, NewConversationItem
from omnigent.factory.project_settings import factory_enabled
from omnigent.factory.share_provider import SqlProjectShareProvider
from omnigent.omni_agents.deletion import AgentDeletion
from omnigent.server.auth import LEVEL_EDIT, LEVEL_MANAGE, LEVEL_OWNER
from omnigent.server.omni_agents import OmniAgentService
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.permission_store.sqlalchemy_store import SqlAlchemyPermissionStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from omnigent.stores.scheduled_task_store.sqlalchemy_store import SqlAlchemyScheduledTaskStore
from tests.server.test_omni_agent_automations_routes import (  # noqa: F401
    ALICE,
    AS_ALICE,
    AS_BOB,
    BOB,
    _body,
    app,
    client,
)

pytestmark = pytest.mark.asyncio


def _ok(response: httpx.Response) -> Any:
    assert response.status_code == 200, (response.request.url, response.text)
    return response.json()


async def _agent(http: httpx.AsyncClient, name: str, **extra: Any) -> dict[str, Any]:
    agent = _ok(await http.post("/v1/omni-agents", json={"name": name, **extra}, headers=AS_ALICE))
    # Opening the thread turns its board on, as the first visit does.
    _ok(await http.get(f"/v1/omni-agents/{agent['id']}/thread", headers=AS_ALICE))
    return agent


def _session(db_uri: str, project_id: str) -> str:
    store = SqlAlchemyConversationStore(db_uri)
    conversation = store.create_conversation(project_id=project_id)
    return conversation.id


async def _automation(http: httpx.AsyncClient, db_uri: str, agent_id: str) -> str:
    created = await http.post(
        "/v1/scheduled-tasks", json=_body(db_uri, omni_agent_id=agent_id), headers=AS_ALICE
    )
    assert created.status_code in (200, 201), created.text
    return str(created.json()["id"])


def _listed(response: dict[str, Any]) -> set[str]:
    return {agent["id"] for agent in response["data"]}


async def test_delete_archives_the_agent_and_restore_brings_it_back(
    client: httpx.AsyncClient,  # noqa: F811
    db_uri: str,
) -> None:
    agent = await _agent(client, "Release desk")
    omni = _ok(await client.get("/v1/omni-agents/omni", headers=AS_ALICE))
    child = await _agent(client, "Hotfixes", created_by=agent["id"])
    promoted = await _agent(client, "Docs", created_by=agent["id"])
    _ok(await client.post(f"/v1/omni-agents/{promoted['id']}/promote", headers=AS_ALICE))
    sibling = await _agent(client, "Other desk", created_by=omni["id"])
    session_id = _session(db_uri, agent["id"])
    child_session = _session(db_uri, child["id"])
    task_id = await _automation(client, db_uri, agent["id"])
    memory = await client.put(
        f"/v1/projects/{agent['id']}/memory/entry",
        json={"path": "/project/decisions/ship", "text": "Ship on Tuesdays."},
        headers=AS_ALICE,
    )
    assert memory.status_code == 200, memory.text

    preview = _ok(await client.get(f"/v1/omni-agents/{agent['id']}/deletion", headers=AS_ALICE))
    assert preview["sessions"] >= 1
    assert preview["automations"] == 1
    # The promoted agent stands on its own, so it isn't deleted with its creator.
    assert [entry["id"] for entry in preview["agents"]] == [child["id"]]

    deleted = _ok(await client.delete(f"/v1/omni-agents/{agent['id']}", headers=AS_ALICE))
    assert deleted["deleted_at"] is not None
    assert "restore_until" not in deleted

    listed = _listed(_ok(await client.get("/v1/omni-agents", headers=AS_ALICE)))
    assert agent["id"] not in listed and child["id"] not in listed
    assert {omni["id"], promoted["id"], sibling["id"]} <= listed
    gone = await client.get(f"/v1/omni-agents/{agent['id']}", headers=AS_ALICE)
    assert gone.status_code == 404
    # Only the agent shows as deleted; its child comes back with it.
    assert _listed(_ok(await client.get("/v1/omni-agents/deleted", headers=AS_ALICE))) == {
        agent["id"]
    }

    conversations = SqlAlchemyConversationStore(db_uri)
    for conversation_id in (session_id, child_session):
        stored = conversations.get_conversation(conversation_id)
        assert stored is not None and stored.archived
    task = SqlAlchemyScheduledTaskStore(db_uri).get(task_id)
    assert task is not None and task.state == "paused"
    project = SqlAlchemyProjectStore(db_uri).get(agent["id"], user_id=ALICE)
    assert project is not None and not factory_enabled(project.config)
    unread = await client.get(
        f"/v1/projects/{agent['id']}/memory/entry",
        params={"path": "/project/decisions/ship"},
        headers=AS_ALICE,
    )
    assert unread.status_code != 200
    # A deleted agent's automations stay put until it's restored.
    ran = await client.post(f"/v1/scheduled-tasks/{task_id}/run", headers=AS_ALICE)
    assert ran.status_code == 409, ran.text
    resumed = await client.patch(
        f"/v1/scheduled-tasks/{task_id}", json={"state": "active"}, headers=AS_ALICE
    )
    assert resumed.status_code == 409, resumed.text
    aimed = await client.post(
        "/v1/scheduled-tasks", json=_body(db_uri, omni_agent_id=agent["id"]), headers=AS_ALICE
    )
    assert aimed.status_code == 409, aimed.text

    restored = _ok(await client.post(f"/v1/omni-agents/{agent['id']}/restore", headers=AS_ALICE))
    assert restored["deleted_at"] is None
    listed = _listed(_ok(await client.get("/v1/omni-agents", headers=AS_ALICE)))
    assert {agent["id"], child["id"]} <= listed
    assert _ok(await client.get("/v1/omni-agents/deleted", headers=AS_ALICE))["data"] == []
    for conversation_id in (session_id, child_session):
        stored = conversations.get_conversation(conversation_id)
        assert stored is not None and not stored.archived
    task = SqlAlchemyScheduledTaskStore(db_uri).get(task_id)
    assert task is not None and task.state == "active"
    project = SqlAlchemyProjectStore(db_uri).get(agent["id"], user_id=ALICE)
    assert project is not None and factory_enabled(project.config)
    entry = _ok(
        await client.get(
            f"/v1/projects/{agent['id']}/memory/entry",
            params={"path": "/project/decisions/ship"},
            headers=AS_ALICE,
        )
    )
    assert entry["text"] == "Ship on Tuesdays."


async def test_deleting_an_agent_cancels_what_its_open_tasks_handed_off_until_restored(
    client: httpx.AsyncClient,  # noqa: F811
) -> None:
    """No hand-off outlives the agent that asked for it: deleting that agent cancels its
    open hand-off on another agent and leaves a done one done; restoring brings the
    cancelled one back, and one on an agent archived with it comes back open."""
    agent = await _agent(client, "Release desk")
    helper = await _agent(client, "Code desk")
    made = await _agent(client, "Hotfixes", created_by=agent["id"])

    async def ticket(project_id: str, title: str, **extra: Any) -> str:
        return str(
            _ok(
                await client.post(
                    f"/v1/projects/{project_id}/tickets",
                    json={"title": title, **extra},
                    headers=AS_ALICE,
                )
            )["id"]
        )

    async def view(ticket_id: str, project_id: str = helper["id"]) -> dict[str, Any]:
        return _ok(
            await client.get(f"/v1/projects/{project_id}/tickets/{ticket_id}", headers=AS_ALICE)
        )

    task = await ticket(agent["id"], "Fix the flaky export test")
    handed = await ticket(helper["id"], "Fix the export test (for T-1)")
    finished = await ticket(helper["id"], "Find the flaky test (for T-1)")
    own = await ticket(made["id"], "Patch the release branch")
    for child, board in ((handed, helper["id"]), (finished, helper["id"]), (own, made["id"])):
        _ok(
            await client.put(
                f"/v1/projects/{agent['id']}/tickets/{task}/children",
                json={"child_ticket_id": child, "child_project_id": board},
                headers=AS_ALICE,
            )
        )
    _ok(
        await client.patch(
            f"/v1/projects/{helper['id']}/tickets/{finished}",
            json={"stage_id": "done"},
            headers=AS_ALICE,
        )
    )

    _ok(await client.delete(f"/v1/omni-agents/{agent['id']}", headers=AS_ALICE))

    cancelled = await view(handed)
    assert cancelled["stage_id"] == "canceled"
    assert {"key": "cancelled-with", "value": task} in [
        {"key": label["key"], "value": label["value"]} for label in cancelled["labels"]
    ]
    assert (await view(finished))["stage_id"] == "done"

    _ok(await client.post(f"/v1/omni-agents/{agent['id']}/restore", headers=AS_ALICE))

    reopened = await view(handed)
    assert reopened["stage_id"] == "open"
    assert "cancelled-with" not in [label["key"] for label in reopened["labels"]]
    kept = await view(own, made["id"])
    assert kept["stage_id"] == "open"
    assert "cancelled-with" not in [label["key"] for label in kept["labels"]]


async def test_restore_leaves_sessions_archived_before_the_delete(
    client: httpx.AsyncClient,  # noqa: F811
    db_uri: str,
) -> None:
    agent = await _agent(client, "Release desk")
    earlier = _session(db_uri, agent["id"])
    conversations = SqlAlchemyConversationStore(db_uri)
    conversations.update_conversation(earlier, archived=True)
    paused_task = await _automation(client, db_uri, agent["id"])
    SqlAlchemyScheduledTaskStore(db_uri).update(paused_task, state="paused")

    _ok(await client.delete(f"/v1/omni-agents/{agent['id']}", headers=AS_ALICE))
    _ok(await client.post(f"/v1/omni-agents/{agent['id']}/restore", headers=AS_ALICE))

    stored = conversations.get_conversation(earlier)
    assert stored is not None and stored.archived
    task = SqlAlchemyScheduledTaskStore(db_uri).get(paused_task)
    assert task is not None and task.state == "paused"


async def test_omni_cant_be_deleted(client: httpx.AsyncClient) -> None:  # noqa: F811
    response = await client.delete("/v1/omni-agents/omni", headers=AS_ALICE)
    assert response.status_code == 400
    assert "Reset it instead" in response.text


async def test_shared_agents_stay_when_their_creator_is_deleted(
    client: httpx.AsyncClient,  # noqa: F811
    db_uri: str,
) -> None:
    agent = await _agent(client, "Release desk")
    shared = await _agent(client, "Shared child", created_by=agent["id"])
    project = SqlAlchemyProjectStore(db_uri).get(shared["id"], user_id=ALICE)
    assert project is not None
    SqlProjectShareProvider(db_uri).grant(project, BOB, LEVEL_EDIT, actor=ALICE)

    preview = _ok(await client.get(f"/v1/omni-agents/{agent['id']}/deletion", headers=AS_ALICE))
    assert preview["agents"] == []
    _ok(await client.delete(f"/v1/omni-agents/{agent['id']}", headers=AS_ALICE))
    listed = _ok(await client.get("/v1/omni-agents", headers=AS_ALICE))["data"]
    # Its creator is gone, so it moves to the top level.
    assert {entry["id"]: entry["parent_id"] for entry in listed}[shared["id"]] is None


@pytest.mark.parametrize(("level", "status"), [(LEVEL_EDIT, 403), (LEVEL_MANAGE, 200)])
async def test_only_owner_and_managers_can_delete(
    client: httpx.AsyncClient,  # noqa: F811
    db_uri: str,
    level: int,
    status: int,
) -> None:
    agent = await _agent(client, "Release desk")
    project = SqlAlchemyProjectStore(db_uri).get(agent["id"], user_id=ALICE)
    assert project is not None
    SqlProjectShareProvider(db_uri).grant(project, BOB, level, actor=ALICE)
    response = await client.delete(f"/v1/omni-agents/{agent['id']}", headers=AS_BOB)
    assert response.status_code == status, response.text
    gone = await client.get(f"/v1/omni-agents/{agent['id']}", headers=AS_ALICE)
    assert gone.status_code == (404 if status == 200 else 200)
    if status == 200:
        restored = await client.post(f"/v1/omni-agents/{agent['id']}/restore", headers=AS_BOB)
        assert _ok(restored)["deleted_at"] is None


async def test_a_stranger_cant_find_the_agent(client: httpx.AsyncClient) -> None:  # noqa: F811
    agent = await _agent(client, "Release desk")
    response = await client.delete(f"/v1/omni-agents/{agent['id']}", headers=AS_BOB)
    assert response.status_code == 404


async def test_agents_its_agents_made_go_with_it(
    client: httpx.AsyncClient,  # noqa: F811
) -> None:
    agent = await _agent(client, "Release desk")
    child = await _agent(client, "Hotfixes", created_by=agent["id"])
    grandchild = await _agent(client, "Backports", created_by=child["id"])
    preview = _ok(await client.get(f"/v1/omni-agents/{agent['id']}/deletion", headers=AS_ALICE))
    assert {entry["id"] for entry in preview["agents"]} == {child["id"], grandchild["id"]}

    _ok(await client.delete(f"/v1/omni-agents/{agent['id']}", headers=AS_ALICE))
    assert (
        _listed(_ok(await client.get("/v1/omni-agents", headers=AS_ALICE)))
        & {
            child["id"],
            grandchild["id"],
        }
        == set()
    )
    _ok(await client.post(f"/v1/omni-agents/{agent['id']}/restore", headers=AS_ALICE))
    assert {child["id"], grandchild["id"]} <= _listed(
        _ok(await client.get("/v1/omni-agents", headers=AS_ALICE))
    )


async def test_a_deleted_agent_cant_be_activated(
    client: httpx.AsyncClient,  # noqa: F811
) -> None:
    agent = await _agent(client, "Release desk")
    _ok(await client.delete(f"/v1/omni-agents/{agent['id']}", headers=AS_ALICE))
    activated = await client.post(f"/v1/omni-agents/{agent['id']}/activate", headers=AS_ALICE)
    assert activated.status_code == 404, activated.text


async def test_a_delete_that_fails_partway_stays_restorable(
    app: Any,  # noqa: F811
    client: httpx.AsyncClient,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    agent = await _agent(client, "Release desk")
    task_id = await _automation(client, db_uri, agent["id"])
    factory = app.state.factory

    def broken(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("settings store is down")

    monkeypatch.setattr(factory.settings, "update", broken)
    with pytest.raises(RuntimeError):
        await client.delete(f"/v1/omni-agents/{agent['id']}", headers=AS_ALICE)
    monkeypatch.undo()

    assert agent["id"] not in _listed(_ok(await client.get("/v1/omni-agents", headers=AS_ALICE)))
    deleted = _ok(await client.get("/v1/omni-agents/deleted", headers=AS_ALICE))
    assert agent["id"] in _listed(deleted)
    _ok(await client.post(f"/v1/omni-agents/{agent['id']}/restore", headers=AS_ALICE))
    task = SqlAlchemyScheduledTaskStore(db_uri).get(task_id)
    assert task is not None and task.state == "active"


async def test_an_archived_agent_stays_restorable_and_a_child_is_refused(
    client: httpx.AsyncClient,  # noqa: F811
    db_uri: str,
) -> None:
    agent = await _agent(client, "Release desk")
    child = await _agent(client, "Hotfixes", created_by=agent["id"])
    _ok(await client.delete(f"/v1/omni-agents/{agent['id']}", headers=AS_ALICE))

    with_parent = await client.post(f"/v1/omni-agents/{child['id']}/restore", headers=AS_ALICE)
    assert with_parent.status_code == 400
    assert "Restore that one" in with_parent.text

    store = SqlAlchemyProjectStore(db_uri)
    project = store.get(agent["id"], user_id=ALICE)
    assert project is not None
    block = dict(project.config["omni_agent"])
    # Like an archived session, an archived agent waits as long as it takes.
    block["deleted"] = {**block["deleted"], "at": int(time.time()) - 400 * 24 * 3600}
    store.update(agent["id"], user_id=ALICE, config={**project.config, "omni_agent": block})
    assert _listed(_ok(await client.get("/v1/omni-agents/deleted", headers=AS_ALICE))) == {
        agent["id"]
    }
    _ok(await client.post(f"/v1/omni-agents/{agent['id']}/restore", headers=AS_ALICE))


async def test_unknown_agent_is_not_found(client: httpx.AsyncClient) -> None:  # noqa: F811
    missing = uuid.uuid4().hex
    assert (await client.delete(f"/v1/omni-agents/{missing}", headers=AS_ALICE)).status_code == 404
    restore = await client.post(f"/v1/omni-agents/{missing}/restore", headers=AS_ALICE)
    assert restore.status_code == 404


async def test_a_deleted_agents_name_can_be_reused_and_restore_keeps_both(
    client: httpx.AsyncClient,  # noqa: F811
) -> None:
    old = await _agent(client, "Release desk")
    deleted = _ok(await client.delete(f"/v1/omni-agents/{old['id']}", headers=AS_ALICE))
    assert deleted["name"] == "Release desk"
    listed = _ok(await client.get("/v1/omni-agents/deleted", headers=AS_ALICE))["data"]
    assert [agent["name"] for agent in listed] == ["Release desk"]

    new = await _agent(client, "Release desk")
    assert new["name"] == "Release desk"

    restored = _ok(await client.post(f"/v1/omni-agents/{old['id']}/restore", headers=AS_ALICE))
    assert restored["name"] == "Release desk (restored)"
    names = {
        agent["id"]: agent["name"]
        for agent in _ok(await client.get("/v1/omni-agents", headers=AS_ALICE))["data"]
    }
    assert names[new["id"]] == "Release desk"
    assert names[old["id"]] == "Release desk (restored)"


async def test_restore_takes_its_name_back_when_its_free(
    client: httpx.AsyncClient,  # noqa: F811
) -> None:
    agent = await _agent(client, "Release desk")
    _ok(await client.delete(f"/v1/omni-agents/{agent['id']}", headers=AS_ALICE))
    restored = _ok(await client.post(f"/v1/omni-agents/{agent['id']}/restore", headers=AS_ALICE))
    assert restored["name"] == "Release desk"


async def test_an_agent_deleted_while_it_kept_its_name_frees_it(
    client: httpx.AsyncClient,  # noqa: F811
    db_uri: str,
) -> None:
    old = await _agent(client, "Release desk")
    _ok(await client.delete(f"/v1/omni-agents/{old['id']}", headers=AS_ALICE))
    # Agents deleted before deletes freed the name still hold it.
    store = SqlAlchemyProjectStore(db_uri)
    project = store.get(old["id"], user_id=ALICE)
    assert project is not None
    block = dict(project.config["omni_agent"])
    block["deleted"] = {k: v for k, v in block["deleted"].items() if k != "name"}
    store.update(
        old["id"],
        user_id=ALICE,
        name="Release desk",
        config={**project.config, "omni_agent": block},
    )

    new = await _agent(client, "Release desk")
    assert new["name"] == "Release desk"
    listed = _ok(await client.get("/v1/omni-agents/deleted", headers=AS_ALICE))["data"]
    assert [agent["name"] for agent in listed] == ["Release desk"]


async def test_a_taken_name_is_refused_in_agent_words(
    client: httpx.AsyncClient,  # noqa: F811
) -> None:
    await _agent(client, "Release desk")
    other = await _agent(client, "Docs")
    taken = await client.post("/v1/omni-agents", json={"name": "Release desk"}, headers=AS_ALICE)
    assert taken.status_code == 409, taken.text
    assert "You already have an agent named 'Release desk'" in taken.text
    assert "project" not in taken.text.lower()
    renamed = await client.patch(
        f"/v1/omni-agents/{other['id']}", json={"name": "Release desk"}, headers=AS_ALICE
    )
    assert renamed.status_code == 409, renamed.text
    assert "project" not in renamed.text.lower()


async def test_restore_finds_a_free_name_when_every_variant_is_taken(
    client: httpx.AsyncClient,  # noqa: F811
) -> None:
    old = await _agent(client, "Desk")
    _ok(await client.delete(f"/v1/omni-agents/{old['id']}", headers=AS_ALICE))
    for name in ["Desk", "Desk (restored)", *(f"Desk (restored {n})" for n in range(2, 10))]:
        _ok(await client.post("/v1/omni-agents", json={"name": name}, headers=AS_ALICE))
    restored = _ok(await client.post(f"/v1/omni-agents/{old['id']}/restore", headers=AS_ALICE))
    assert restored["name"] == f"Desk ({old['id']})"
    assert restored["deleted_at"] is None


async def test_a_deleted_agents_paused_automation_shows_its_name(
    client: httpx.AsyncClient,  # noqa: F811
    db_uri: str,
) -> None:
    agent = await _agent(client, "Release desk")
    task_id = await _automation(client, db_uri, agent["id"])
    _ok(await client.delete(f"/v1/omni-agents/{agent['id']}", headers=AS_ALICE))
    task = _ok(await client.get(f"/v1/scheduled-tasks/{task_id}", headers=AS_ALICE))
    assert task["omni_agent"]["name"] == "Release desk"


async def test_purge_deletes_the_agent_and_what_archiving_covers_for_good(
    client: httpx.AsyncClient,  # noqa: F811
    db_uri: str,
) -> None:
    agent = await _agent(client, "Release desk")
    child = await _agent(client, "Hotfixes", created_by=agent["id"])
    session_id = _session(db_uri, agent["id"])
    SqlAlchemyPermissionStore(db_uri).grant(ALICE, session_id, LEVEL_OWNER)
    # Another person's thread with the agent, which the owner can't delete as a session,
    # even with an edit grant on it.
    bobs_session = _session(db_uri, agent["id"])
    SqlAlchemyPermissionStore(db_uri).grant(BOB, bobs_session, LEVEL_OWNER)
    SqlAlchemyPermissionStore(db_uri).grant(ALICE, bobs_session, LEVEL_EDIT)
    child_session = _session(db_uri, child["id"])
    task_id = await _automation(client, db_uri, agent["id"])
    ticket = await client.post(
        f"/v1/projects/{agent['id']}/tickets", json={"title": "Ship it"}, headers=AS_ALICE
    )
    assert ticket.status_code in (200, 201), ticket.text

    # A live agent is archived on the way, so its runners stop first.
    purged = _ok(await client.post(f"/v1/omni-agents/{agent['id']}/purge", headers=AS_ALICE))
    assert purged == {"id": agent["id"], "object": "omni_agent.deleted", "deleted": True}

    projects = SqlAlchemyProjectStore(db_uri)
    assert projects.get(agent["id"], user_id=ALICE) is None
    assert projects.get(child["id"], user_id=ALICE) is None
    conversations = SqlAlchemyConversationStore(db_uri)
    for gone in (session_id, bobs_session, child_session):
        assert conversations.get_conversation(gone) is None
    assert SqlAlchemyScheduledTaskStore(db_uri).get(task_id) is None
    assert _ok(await client.get("/v1/omni-agents/deleted", headers=AS_ALICE))["data"] == []
    restore = await client.post(f"/v1/omni-agents/{agent['id']}/restore", headers=AS_ALICE)
    assert restore.status_code == 404
    # Its name is free again, for an agent of the same name.
    again = await _agent(client, "Release desk")
    assert again["name"] == "Release desk"


async def test_purge_takes_an_archived_agent_and_refuses_a_child_or_a_manager(
    client: httpx.AsyncClient,  # noqa: F811
    db_uri: str,
) -> None:
    agent = await _agent(client, "Release desk")
    child = await _agent(client, "Hotfixes", created_by=agent["id"])
    _ok(await client.delete(f"/v1/omni-agents/{agent['id']}", headers=AS_ALICE))

    with_parent = await client.post(f"/v1/omni-agents/{child['id']}/purge", headers=AS_ALICE)
    assert with_parent.status_code == 400
    assert "Delete that one" in with_parent.text
    stranger = await client.post(f"/v1/omni-agents/{agent['id']}/purge", headers=AS_BOB)
    assert stranger.status_code == 404

    _ok(await client.post(f"/v1/omni-agents/{agent['id']}/purge", headers=AS_ALICE))
    assert SqlAlchemyProjectStore(db_uri).get(agent["id"], user_id=ALICE) is None
    omni = _ok(await client.get("/v1/omni-agents/omni", headers=AS_ALICE))
    refused = await client.post(f"/v1/omni-agents/{omni['id']}/purge", headers=AS_ALICE)
    assert refused.status_code == 400


def _say(db_uri: str, session_id: str, role: str = "user") -> None:
    content = [{"type": "input_text" if role == "user" else "output_text", "text": "hi"}]
    data = MessageData(role=role, content=content, **({} if role == "user" else {"agent": "a"}))
    SqlAlchemyConversationStore(db_uri).append(
        session_id, [NewConversationItem(response_id="turn-1", type="message", data=data)]
    )


async def _warm_agent(http: httpx.AsyncClient, db_uri: str) -> tuple[str, str]:
    agent = _ok(await http.post("/v1/omni-agents", json={"warm": True}, headers=AS_ALICE))
    assert agent["unnamed"] is True and agent["warm"] is True
    return agent["id"], _session(db_uri, agent["id"])


async def test_discard_warm_purges_an_agent_nobody_has_messaged(
    client: httpx.AsyncClient,  # noqa: F811
    db_uri: str,
) -> None:
    agent_id, session_id = await _warm_agent(client, db_uri)
    # The agent's own replies don't count as use.
    _say(db_uri, session_id, role="assistant")

    discarded = _ok(
        await client.post(f"/v1/omni-agents/{agent_id}/discard-warm", headers=AS_ALICE)
    )

    assert discarded == {"id": agent_id, "object": "omni_agent.discard_warm", "discarded": True}
    assert SqlAlchemyProjectStore(db_uri).get(agent_id, user_id=ALICE) is None
    assert SqlAlchemyConversationStore(db_uri).get_conversation(session_id) is None
    # Nothing is left in the person's deleted agents.
    assert _ok(await client.get("/v1/omni-agents/deleted", headers=AS_ALICE))["data"] == []


@pytest.mark.parametrize("used_by", ["message", "name", "claim", "not_warm"])
async def test_discard_warm_keeps_an_agent_once_it_is_used(
    client: httpx.AsyncClient,  # noqa: F811
    db_uri: str,
    used_by: str,
) -> None:
    agent_id, session_id = await _warm_agent(client, db_uri)
    if used_by == "not_warm":
        # A new agent sent the ordinary way, before its first turn names it.
        agent = _ok(await client.post("/v1/omni-agents", json={}, headers=AS_ALICE))
        agent_id, session_id = agent["id"], _session(db_uri, agent["id"])
    elif used_by == "claim":
        claimed = _ok(
            await client.post(f"/v1/omni-agents/{agent_id}/claim-warm", headers=AS_ALICE)
        )
        assert claimed["warm"] is False and claimed["unnamed"] is True
    elif used_by == "message":
        _say(db_uri, session_id)
    else:
        OmniAgentService(SqlAlchemyProjectStore(db_uri)).introduce(
            ALICE, agent_id, name="Release desk", icon="quill", description="Drafts notes"
        )

    kept = _ok(await client.post(f"/v1/omni-agents/{agent_id}/discard-warm", headers=AS_ALICE))

    assert kept["discarded"] is False
    listed = _ok(await client.get("/v1/omni-agents", headers=AS_ALICE))
    assert agent_id in _listed(listed)
    assert SqlAlchemyConversationStore(db_uri).get_conversation(session_id) is not None


async def test_discard_warm_restores_an_agent_messaged_while_it_was_archived(
    client: httpx.AsyncClient,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A send that lands between the first check and the archive keeps the agent."""
    agent_id, session_id = await _warm_agent(client, db_uri)
    archive = AgentDeletion.delete

    def archive_while_a_message_lands(self: AgentDeletion, *args: Any, **kwargs: Any) -> Any:
        _say(db_uri, session_id)
        return archive(self, *args, **kwargs)

    monkeypatch.setattr(AgentDeletion, "delete", archive_while_a_message_lands)

    kept = _ok(await client.post(f"/v1/omni-agents/{agent_id}/discard-warm", headers=AS_ALICE))

    assert kept["discarded"] is False
    assert agent_id in _listed(_ok(await client.get("/v1/omni-agents", headers=AS_ALICE)))
    assert SqlAlchemyConversationStore(db_uri).get_conversation(session_id) is not None


async def test_a_claim_racing_a_discard_is_refused_so_the_send_starts_over(
    client: httpx.AsyncClient,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Once a discard has begun, the page's claim fails, so no message goes into the agent."""
    agent_id, _ = await _warm_agent(client, db_uri)
    archive = AgentDeletion.delete

    def slow_archive(self: AgentDeletion, *args: Any, **kwargs: Any) -> Any:
        time.sleep(0.3)  # long enough for the claim below to arrive mid-discard
        return archive(self, *args, **kwargs)

    monkeypatch.setattr(AgentDeletion, "delete", slow_archive)

    async def claim_shortly() -> httpx.Response:
        await asyncio.sleep(0.1)
        return await client.post(f"/v1/omni-agents/{agent_id}/claim-warm", headers=AS_ALICE)

    discard, claim = await asyncio.gather(
        client.post(f"/v1/omni-agents/{agent_id}/discard-warm", headers=AS_ALICE),
        claim_shortly(),
    )

    assert _ok(discard)["discarded"] is True
    assert claim.status_code in (404, 409), claim.text
    assert agent_id not in _listed(_ok(await client.get("/v1/omni-agents", headers=AS_ALICE)))


async def test_discard_warm_is_only_for_the_owner(
    client: httpx.AsyncClient,  # noqa: F811
    db_uri: str,
) -> None:
    agent_id, _ = await _warm_agent(client, db_uri)
    stranger = await client.post(f"/v1/omni-agents/{agent_id}/discard-warm", headers=AS_BOB)
    assert stranger.status_code in (403, 404), stranger.text
    assert agent_id in _listed(_ok(await client.get("/v1/omni-agents", headers=AS_ALICE)))


def _age_warm_start(db_uri: str, agent_id: str, seconds: int) -> None:
    projects = SqlAlchemyProjectStore(db_uri)
    project = projects.get(agent_id, user_id=ALICE)
    assert project is not None
    block = dict(project.config["omni_agent"])
    block["warm_at"] = int(time.time()) - seconds
    projects.update(agent_id, user_id=ALICE, config={**project.config, "omni_agent": block})


async def test_listing_agents_cleans_up_warm_starts_a_page_left_behind(
    client: httpx.AsyncClient,  # noqa: F811
    db_uri: str,
) -> None:
    abandoned, _ = await _warm_agent(client, db_uri)
    sent, sent_session = await _warm_agent(client, db_uri)
    fresh, _ = await _warm_agent(client, db_uri)
    _say(db_uri, sent_session)
    for agent_id in (abandoned, sent):
        _age_warm_start(db_uri, agent_id, 7 * 60)

    _ok(await client.get("/v1/omni-agents", headers=AS_ALICE))

    listed = {
        agent["id"]: agent
        for agent in _ok(await client.get("/v1/omni-agents", headers=AS_ALICE))["data"]
    }
    assert abandoned not in listed
    assert SqlAlchemyProjectStore(db_uri).get(abandoned, user_id=ALICE) is None
    # One that got its message is kept and listed as an ordinary agent.
    assert listed[sent]["warm"] is False
    # A page still open keeps its warm start.
    assert listed[fresh]["warm"] is True


async def test_only_a_new_unnamed_agent_starts_warm(
    client: httpx.AsyncClient,  # noqa: F811
) -> None:
    named = await client.post(
        "/v1/omni-agents", json={"name": "Release desk", "warm": True}, headers=AS_ALICE
    )
    assert named.status_code in (400, 422), named.text


async def _listed_automations(http: httpx.AsyncClient) -> set[str]:
    listed = _ok(await http.get("/v1/scheduled-tasks", headers=AS_ALICE))
    return {task["id"] for task in listed["scheduled_tasks"]}


async def test_a_deleted_agents_automations_leave_the_list_and_never_run(
    client: httpx.AsyncClient,  # noqa: F811
    db_uri: str,
) -> None:
    agent = await _agent(client, "Release desk")
    other = await _agent(client, "Docs desk")
    task_ids = {await _automation(client, db_uri, agent["id"]) for _ in range(2)}
    kept = await _automation(client, db_uri, other["id"])
    assert task_ids | {kept} <= await _listed_automations(client)

    _ok(await client.delete(f"/v1/omni-agents/{agent['id']}", headers=AS_ALICE))

    listed = await _listed_automations(client)
    assert not task_ids & listed
    assert kept in listed
    page = _ok(
        await client.get(
            "/v1/scheduled-tasks/shared", params={"project_id": agent["id"]}, headers=AS_ALICE
        )
    )
    assert not task_ids & {task["id"] for task in page["scheduled_tasks"]}
    store = SqlAlchemyScheduledTaskStore(db_uri)
    for task_id in task_ids:
        task = store.get(task_id)
        assert task is not None and task.state == "paused"
        ran = await client.post(f"/v1/scheduled-tasks/{task_id}/run", headers=AS_ALICE)
        assert ran.status_code == 409, ran.text
        assert store.list_runs(task_id)[0] == []
    assert all(task.id not in task_ids for task in store.list_active_all_workspaces())

    _ok(await client.post(f"/v1/omni-agents/{agent['id']}/restore", headers=AS_ALICE))
    assert task_ids <= await _listed_automations(client)

    _ok(await client.post(f"/v1/omni-agents/{agent['id']}/purge", headers=AS_ALICE))
    assert not task_ids & await _listed_automations(client)
    assert all(store.get(task_id) is None for task_id in task_ids)
