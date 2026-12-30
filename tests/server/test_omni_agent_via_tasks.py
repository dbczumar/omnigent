"""An agent's Tasks panel also lists the work of the agents it made, marked "via" them."""

from __future__ import annotations

from typing import Any

import pytest

from omnigent.factory import global_tasks
from omnigent.factory.project_settings import SqlAlchemyFactorySettingsStore
from omnigent.factory.share_provider import SqlProjectShareProvider
from omnigent.omni_agents import OMNI_AGENT_CONFIG_KEY
from omnigent.omni_agents.guidance import AGENT_CREATE_TOOL_NAME
from omnigent.server.auth import LEVEL_EDIT
from omnigent.server.omni_agents import OmniAgentService
from omnigent.stores.project_store.access import MAX_LEVELS_BATCH
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    HEADERS,
    client_for,  # noqa: F401
)
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_create import BOB, CAROL, _as, _omni_with_team, _plain_board
from tests.server.test_omni_agent_scope import _session
from tests.server.test_omni_agent_sessions import _agent_project, _register

pytestmark = pytest.mark.asyncio


async def _file(client: Any, project_id: str, title: str) -> str:
    created = await client.post(
        f"/v1/projects/{project_id}/tickets", json={"title": title}, headers=HEADERS
    )
    assert created.status_code == 200, created.text
    return created.json()["id"]


async def _tasks(client: Any, project_id: str, headers: dict[str, str]) -> dict[str, Any]:
    listed = await client.get(
        "/v1/factory/tasks", params={"show": "all", "project": project_id}, headers=headers
    )
    assert listed.status_code == 200, listed.text
    return listed.json()


async def test_a_created_agents_tasks_show_on_its_creators_board_via_it(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that a creator's Tasks panel lists its created agents' tasks "via" them, and only
    to people who can see the created agent."""
    client = client_for("factory")
    unregister = _register(client)
    try:
        omni_id = await _omni_with_team(client, db_uri)
        failed, made = await _call(
            client, _session(db_uri, omni_id, ALICE), AGENT_CREATE_TOOL_NAME, name="Deploys"
        )
        assert not failed, made
    finally:
        for undo in unregister:
            undo()
    unrelated_id = (
        OmniAgentService(SqlAlchemyProjectStore(db_uri)).create(ALICE, name="Research").id
    )
    activated = await client.post(f"/v1/omni-agents/{unrelated_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text

    own = await _file(client, omni_id, "Answer the release question")
    handed = await _file(client, made["id"], "Deploy the spring release")
    unrelated = await _file(client, unrelated_id, "Research the vendor options")

    body = await _tasks(client, omni_id, HEADERS)
    via = {row["id"]: row["via"] for row in body["data"]}
    icons = {row["id"]: row["agent_icon"] for row in body["data"]}
    stored = OmniAgentService(SqlAlchemyProjectStore(db_uri)).get(ALICE, unrelated_id)
    assert stored is not None and icons[unrelated] == stored.icon != "starfish"
    # Research is Alice's own agent, so its work is hers and in her central list too.
    assert via == {own: None, handed: "Deploys", unrelated: "Research"}
    # Filing from the panel stays on the creator's own board.
    assert [entry["id"] for entry in body["projects"]] == [omni_id]

    # The created agent's own panel lists its work without a "via".
    deploys = await _tasks(client, made["id"], HEADERS)
    assert {row["id"]: row["via"] for row in deploys["data"]} == {handed: None}

    # Omni's Editor can't see the private Deploys, so its work stays hidden from them.
    carol = await _tasks(client, omni_id, _as(CAROL))
    assert [row["id"] for row in carol["data"]] == [own]


async def test_only_the_creators_own_agents_count_as_made_by_it(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that a project claiming a creator in its config, but owned by someone else or
    by itself, isn't shown "via" on that creator's board."""
    client = client_for("factory")
    omni_id = await _omni_with_team(client, db_uri)
    store = SqlAlchemyProjectStore(db_uri)
    bobs = OmniAgentService(store).create(BOB, name="Look-alike")
    activated = await client.post(f"/v1/omni-agents/{bobs.id}/activate", headers=_as(BOB))
    assert activated.status_code == 200, activated.text
    project = store.get(bobs.id, user_id=BOB)
    assert project is not None
    config = dict(project.config)
    config[OMNI_AGENT_CONFIG_KEY] = {**config[OMNI_AGENT_CONFIG_KEY], "created_by": omni_id}
    project = store.update(bobs.id, user_id=BOB, config=config)
    assert project is not None
    SqlProjectShareProvider(db_uri).grant(project, ALICE, LEVEL_EDIT, actor=BOB)
    created = await client.post(
        f"/v1/projects/{bobs.id}/tickets", json={"title": "Bob's request"}, headers=_as(BOB)
    )
    assert created.status_code == 200, created.text

    # An agent naming itself as its creator isn't "via" itself either.
    omni = store.get(omni_id, user_id=ALICE)
    assert omni is not None
    own_config = dict(omni.config)
    own_config[OMNI_AGENT_CONFIG_KEY] = {
        **own_config[OMNI_AGENT_CONFIG_KEY],
        "created_by": omni_id,
    }
    assert store.update(omni_id, user_id=ALICE, config=own_config) is not None
    own = await _file(client, omni_id, "Answer the release question")

    body = await _tasks(client, omni_id, HEADERS)
    assert {row["id"]: row["via"] for row in body["data"]} == {own: None}
    assert [entry["id"] for entry in body["projects"]] == [omni_id]


async def test_global_tasks_name_the_agent_or_role_doing_each_task(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that a task on an agent's board reads as that agent's, Omni marked built-in,
    and a project task assigned to a role shows the role's name rather than its stored id."""
    client = client_for("factory")
    omni_id = _agent_project(db_uri)
    activated = await client.post(f"/v1/omni-agents/{omni_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    board = _plain_board(db_uri)
    role = await client.post(
        f"/v1/projects/{board}/identities",
        json={"name": "Reviewer", "instructions": "Review changes."},
        headers=HEADERS,
    )
    assert role.status_code == 200, role.text
    for_omni = await _file(client, omni_id, "Answer the release question")
    for_role = await client.post(
        f"/v1/projects/{board}/tickets",
        json={"title": "Review change", "labels": [{"key": "assignee", "value": "Reviewer"}]},
        headers=HEADERS,
    )
    assert for_role.status_code == 200, for_role.text

    listed = await client.get("/v1/factory/tasks", params={"show": "all"}, headers=HEADERS)
    assert listed.status_code == 200, listed.text
    body = listed.json()
    rows = {row["id"]: row for row in body["data"]}
    omni_row = rows[for_omni]
    assert (
        omni_row["agent"],
        omni_row["agent_id"],
        omni_row["agent_builtin"],
        omni_row["agent_icon"],
    ) == ("Omni", omni_id, "omni", "starfish")
    role_row = rows[for_role.json()["id"]]
    assert (role_row["agent"], role_row["agent_id"]) == ("Reviewer", None)
    assert [(entry["id"], entry["builtin"], entry["icon"]) for entry in body["agents"]] == [
        (omni_id, "omni", "starfish")
    ]
    assert role_row["agent_icon"] is None
    assert {entry["id"] for entry in body["projects"]} >= {omni_id, board}


async def test_omnis_panel_flags_truncation_when_its_owners_other_boards_fill_the_read(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Guards that asks waiting on other boards can fall out of the read only visibly."""
    client = client_for("factory")
    omni_id = _agent_project(db_uri)
    activated = await client.post(f"/v1/omni-agents/{omni_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    board = _plain_board(db_uri)
    await _file(client, board, "Release notes")
    await _file(client, board, "Changelog")
    monkeypatch.setattr(global_tasks, "TASKS_READ_MAX", 2)

    assert (await _tasks(client, omni_id, HEADERS))["truncated"] is True
    monkeypatch.setattr(global_tasks, "TASKS_READ_MAX", 3)
    assert (await _tasks(client, omni_id, HEADERS))["truncated"] is False


async def test_an_owners_agents_past_their_first_200_projects_still_list_their_tasks(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that an owner's newest agents, made after more than a batch of projects, still
    list their tasks on the Tasks page and in their creator's panel "via" them."""
    client = client_for("factory")
    store = SqlAlchemyProjectStore(db_uri)
    # Low ids keep these first in the owner's list even when they share a created_at.
    for index in range(MAX_LEVELS_BATCH + 1):
        store.create(f"{index:032x}", name=f"Older board {index}", user_id=ALICE, config={})
    service = OmniAgentService(store)
    parent = service.create(ALICE, name="Release lead")
    child = service.create(ALICE, name="Release helper")
    for agent in (parent, child):
        activated = await client.post(f"/v1/omni-agents/{agent.id}/activate", headers=HEADERS)
        assert activated.status_code == 200, activated.text
    project = store.get(child.id, user_id=ALICE)
    assert project is not None
    config = dict(project.config)
    config[OMNI_AGENT_CONFIG_KEY] = {**config[OMNI_AGENT_CONFIG_KEY], "created_by": parent.id}
    assert store.update(child.id, user_id=ALICE, config=config) is not None
    own = await _file(client, parent.id, "Plan the spring release")
    handed = await _file(client, child.id, "Tag the spring release")

    mine = await client.get("/v1/factory/tasks", params={"show": "mine"}, headers=HEADERS)
    assert mine.status_code == 200, mine.text
    assert {own, handed} <= {row["id"] for row in mine.json()["data"]}

    for task_filter in ("mine", "all"):
        panel = await client.get(
            "/v1/factory/tasks",
            params={"project": parent.id, "filter": task_filter},
            headers=HEADERS,
        )
        assert panel.status_code == 200, panel.text
        body = panel.json()
        assert {row["id"]: row["via"] for row in body["data"]} == {
            own: None,
            handed: "Release helper",
        }
        assert [entry["id"] for entry in body["projects"]] == [parent.id]


async def test_a_board_shared_past_the_first_shared_page_lists_its_tasks_when_asked_for(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that the board a Tasks request names is read even when it's shared with the
    caller after more boards than one shared page holds."""
    client = client_for("factory")
    store = SqlAlchemyProjectStore(db_uri)
    shares = SqlProjectShareProvider(db_uri)
    settings = SqlAlchemyFactorySettingsStore(db_uri)
    # Shared pages run in project id order, so low ids fill the first one.
    for index in range(MAX_LEVELS_BATCH + 1):
        board = store.create(f"{index:032x}", name=f"Bob's board {index}", user_id=BOB, config={})
        settings.update(board.id, actor_user_id=BOB, changes={"enabled": True})
        shares.grant(board, ALICE, LEVEL_EDIT, actor=BOB)
    last = store.create("f" * 32, name="Bob's release board", user_id=BOB, config={})
    settings.update(last.id, actor_user_id=BOB, changes={"enabled": True})
    shares.grant(last, ALICE, LEVEL_EDIT, actor=BOB)
    created = await client.post(
        f"/v1/projects/{last.id}/tickets", json={"title": "Ship the release"}, headers=_as(BOB)
    )
    assert created.status_code == 200, created.text

    body = await _tasks(client, last.id, HEADERS)
    assert [row["id"] for row in body["data"]] == [created.json()["id"]]
