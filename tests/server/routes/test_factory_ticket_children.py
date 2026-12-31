"""A parent ticket orders children from other projects, through the API and the tools."""

from __future__ import annotations

import uuid
from typing import Any

import httpx
import pytest

from omnigent.factory.identity_store import LEAD_IDENTITY_UUID, SqlAlchemyProjectIdentityStore
from omnigent.factory.project_settings import SqlAlchemyFactorySettingsStore
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from omnigent.server.auth import LEVEL_EDIT, LEVEL_READ
from omnigent.stores.conversation_store import PROJECT_IDENTITY_LABEL_KEY
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from tests.server.routes.test_factory_identity_sessions import (
    _agent_in,
    client_for,  # noqa: F401
)
from tests.server.routes.test_factory_routes import ALICE, AS_ALICE, AS_BOB, _share
from tests.server.test_factory_tools import _call, _with_tools

pytestmark = pytest.mark.asyncio


async def _project(client: httpx.AsyncClient, db_uri: str, name: str) -> str:
    created = await client.post("/v1/projects", headers=AS_ALICE, json={"name": name})
    assert created.status_code == 200, created.text
    project_id = created.json()["id"]
    SqlAlchemyFactorySettingsStore(db_uri).update(
        project_id, actor_user_id=ALICE, changes={"enabled": True}
    )
    return project_id


async def _ticket(client: httpx.AsyncClient, project_id: str, title: str) -> str:
    created = await client.post(
        f"/v1/projects/{project_id}/tickets", headers=AS_ALICE, json={"title": title}
    )
    assert created.status_code == 200, created.text
    return created.json()["id"]


def _make_lead(db_uri: str, project_id: str, agent: dict[str, str]) -> None:
    session_id = agent[ORCHESTRATION_SOURCE_HEADER]
    SqlAlchemyConversationStore(db_uri).set_labels(
        session_id, {PROJECT_IDENTITY_LABEL_KEY: LEAD_IDENTITY_UUID}
    )
    assert SqlAlchemyProjectIdentityStore(db_uri).set_active_session(
        project_id, LEAD_IDENTITY_UUID, session_id
    )


def _order(family: dict[str, Any]) -> list[tuple[str, str]]:
    return [(link["project_id"], link["ticket_id"]) for link in family["children"]]


def _titles(family: dict[str, Any]) -> list[str | None]:
    return [link["ticket"] and link["ticket"]["title"] for link in family["children"]]


async def test_a_parent_orders_children_from_two_other_projects(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OMNIGENT_LOCAL_SINGLE_USER", "0")
    client = client_for("factory")
    _with_tools(client, db_uri)
    home = await _project(client, db_uri, "Home")
    east = await _project(client, db_uri, "East")
    west = await _project(client, db_uri, "West")
    parent = await _ticket(client, home, "Ship sharing")
    e1, e2 = await _ticket(client, east, "Fix merged"), await _ticket(client, east, "Released")
    w1 = await _ticket(client, west, "Confirmed")
    children = f"/v1/projects/{home}/tickets/{parent}/children"

    # Through the API: add three children across two projects, then move one to the front.
    for child_project, child in ((east, e1), (west, w1), (east, e2)):
        placed = await client.put(
            children,
            headers=AS_ALICE,
            json={"child_ticket_id": child, "child_project_id": child_project},
        )
        assert placed.status_code == 200, placed.text
    moved = await client.put(
        children,
        headers=AS_ALICE,
        json={"child_ticket_id": e2, "child_project_id": east, "position": 0},
    )
    assert moved.status_code == 200, moved.text
    assert _order(moved.json()) == [(east, e2), (east, e1), (west, w1)]

    read = (await client.get(children, headers=AS_ALICE)).json()
    assert _order(read) == [(east, e2), (east, e1), (west, w1)]
    assert _titles(read) == ["Released", "Fix merged", "Confirmed"]
    assert read["children"][0]["ticket"]["is_complete"] is False
    ticket = (await client.get(f"/v1/projects/{home}/tickets/{parent}", headers=AS_ALICE)).json()
    assert ticket["parent"] is None and _order(ticket) == _order(read)
    child = (await client.get(f"/v1/projects/{east}/tickets/{e1}", headers=AS_ALICE)).json()
    assert child["parent"]["project_id"] == home and child["parent"]["ticket_id"] == parent
    assert child["parent"]["ticket"]["title"] == "Ship sharing"
    events = (
        await client.get(f"/v1/projects/{east}/tickets/{e1}/events", headers=AS_ALICE)
    ).json()
    assert {"project_id": home, "ticket_id": parent} in [
        event["payload"].get("changes", {}).get("parent") for event in events["data"]
    ]

    # Someone who reads only the parent's project sees the order but not the other tickets.
    _share(db_uri, home, LEVEL_EDIT)
    as_bob = (await client.get(children, headers=AS_BOB)).json()
    assert _order(as_bob) == _order(read)
    assert _titles(as_bob) == [None, None, None]
    # Adding a child needs access to the child's project too.
    refused = await client.put(
        children, headers=AS_BOB, json={"child_ticket_id": w1, "child_project_id": west}
    )
    assert refused.status_code == 404, refused.text
    _share(db_uri, east, LEVEL_READ)
    assert _titles((await client.get(children, headers=AS_BOB)).json()) == [
        "Released",
        "Fix merged",
        None,
    ]
    refused = await client.put(
        children,
        headers=AS_BOB,
        json={"child_ticket_id": e1, "child_project_id": east, "position": 0},
    )
    assert refused.status_code == 403, refused.text

    # Through the tools: an agent reaches another project only once that project lists
    # the agent's home among its board readers, and then sees only each link's state.
    agent = _agent_in(db_uri, home)
    failed, family = await _call(client, agent, "ticket_children", ticket_id=parent)
    assert not failed, family
    assert _order(family) == _order(read) and _titles(family) == [None, None, None]
    place_w1 = {
        "ticket_id": parent,
        "child_ticket_id": w1,
        "child_project_id": west,
        "position": 0,
    }
    failed, output = await _call(client, agent, "ticket_child_place", **place_w1)
    assert failed and "board readers" in output, output
    settings = SqlAlchemyFactorySettingsStore(db_uri)
    for other in (east, west):
        settings.update(other, actor_user_id=ALICE, changes={"board_readers": [home]})
    failed, family = await _call(client, agent, "ticket_children", ticket_id=parent)
    assert not failed, family
    states = [link["ticket"] for link in family["children"]]
    assert all(state and "title" not in state for state in states), family
    assert [state["is_complete"] for state in states] == [False, False, False]
    # Writing on another project takes what filing there takes: the home project's Lead.
    failed, output = await _call(client, agent, "ticket_child_place", **place_w1)
    assert failed and "lead" in output.lower(), output
    _make_lead(db_uri, home, agent)
    failed, family = await _call(client, agent, "ticket_child_place", **place_w1)
    assert not failed, family
    assert _order(family) == [(west, w1), (east, e2), (east, e1)]
    failed, got = await _call(client, agent, "ticket_get", ticket_id=parent)
    assert not failed and _order(got) == [(west, w1), (east, e2), (east, e1)], got

    # Removing a child takes it out of the order and clears its link back.
    failed, family = await _call(
        client,
        agent,
        "ticket_child_remove",
        ticket_id=parent,
        child_ticket_id=e2,
        child_project_id=east,
    )
    assert not failed and _order(family) == [(west, w1), (east, e1)], family
    removed = await client.delete(
        f"{children}/{w1}", headers=AS_ALICE, params={"child_project_id": west}
    )
    assert removed.status_code == 200 and _order(removed.json()) == [(east, e1)], removed.text
    left = (await client.get(f"/v1/projects/{west}/tickets/{w1}", headers=AS_ALICE)).json()
    assert left["parent"] is None
    assert _order((await client.get(children, headers=AS_ALICE)).json()) == [(east, e1)]


async def test_placement_refusals_read_as_invalid_input(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    project = await _project(client, db_uri, "Home")
    parent, child = (
        await _ticket(client, project, "Parent"),
        await _ticket(client, project, "Child"),
    )
    url = f"/v1/projects/{project}/tickets/{parent}/children"

    assert (
        await client.put(url, headers=AS_ALICE, json={"child_ticket_id": child})
    ).status_code == 200
    cycle = await client.put(
        f"/v1/projects/{project}/tickets/{child}/children",
        headers=AS_ALICE,
        json={"child_ticket_id": parent},
    )
    assert cycle.status_code == 400 and "descendant" in cycle.text, cycle.text
    itself = await client.put(url, headers=AS_ALICE, json={"child_ticket_id": parent})
    assert itself.status_code == 400 and "own child" in itself.text, itself.text
    negative = await client.put(
        url, headers=AS_ALICE, json={"child_ticket_id": child, "position": -1}
    )
    assert negative.status_code == 422, negative.text
    missing = await client.delete(f"{url}/{parent}", headers=AS_ALICE)
    assert missing.status_code == 400 and "isn't one of" in missing.text, missing.text


async def test_a_ticket_filed_under_a_parent_is_its_child_from_the_start(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    project = await _project(client, db_uri, "Home")
    parent = await _ticket(client, project, "Parent")
    filed = await client.post(
        f"/v1/projects/{project}/tickets",
        headers=AS_ALICE,
        json={"title": "Child", "parent_ticket_id": parent},
    )
    assert filed.status_code == 200, filed.text
    family = (
        await client.get(f"/v1/projects/{project}/tickets/{parent}/children", headers=AS_ALICE)
    ).json()
    assert _order(family) == [(project, filed.json()["id"])]

    orphan = await client.post(
        f"/v1/projects/{project}/tickets",
        headers=AS_ALICE,
        json={"title": "Orphan", "parent_ticket_id": uuid.uuid4().hex},
    )
    assert orphan.status_code == 404, orphan.text
