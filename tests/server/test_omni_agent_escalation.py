"""Tickets on an Omni Agent's board: always an agent assignee, plus a person to escalate to."""

from __future__ import annotations

import uuid
from typing import Any

import httpx

from omnigent.factory.identity_store import LEAD_IDENTITY_UUID
from omnigent.factory.project_settings import SqlAlchemyFactorySettingsStore
from omnigent.factory.share_provider import SqlProjectShareProvider
from omnigent.omni_agents.escalation import (
    ASSIGNEE_REQUIRED,
    ESCALATES_TO_LABEL,
    PERSON_ASSIGNEE_REFUSED,
)
from omnigent.server.auth import LEVEL_EDIT, LEVEL_MANAGE
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.server.test_omni_agent_automations_routes import (  # noqa: F401 — fixtures
    ALICE,
    AS_ALICE,
    AS_BOB,
    BOB,
    _agent,
    _share,
    app,
    client,
)

CAROL = "carol@example.com"


def _tickets(project_id: str) -> str:
    return f"/v1/projects/{project_id}/tickets"


def _label(ticket: dict[str, Any], key: str) -> dict[str, Any] | None:
    return next((label for label in ticket["labels"] if label["key"] == key), None)


async def _file(
    client: httpx.AsyncClient,  # noqa: F811
    project_id: str,
    labels: list[dict[str, str]] | None = None,
    headers: dict[str, str] = AS_ALICE,
) -> httpx.Response:
    body: dict[str, Any] = {"title": "Ship the fix"}
    if labels is not None:
        body["labels"] = labels
    return await client.post(_tickets(project_id), json=body, headers=headers)


async def _edit(
    client: httpx.AsyncClient,  # noqa: F811
    project_id: str,
    ticket_id: str,
    headers: dict[str, str] = AS_ALICE,
    **body: Any,
) -> httpx.Response:
    return await client.patch(f"{_tickets(project_id)}/{ticket_id}", json=body, headers=headers)


async def test_a_new_ticket_goes_to_the_lead_and_escalates_to_the_owner(
    client: httpx.AsyncClient,  # noqa: F811
    db_uri: str,
) -> None:
    agent_id = _agent(db_uri)
    filed = await _file(client, agent_id)
    assert filed.status_code == 200, filed.text
    ticket = filed.json()
    assignee = _label(ticket, "assignee")
    assert assignee is not None and assignee["identity_id"] == LEAD_IDENTITY_UUID
    assert _label(ticket, ESCALATES_TO_LABEL) == {"key": ESCALATES_TO_LABEL, "value": ALICE}
    assert ticket["escalation"] == {"person": ALICE, "has_access": True, "escalates_to": ALICE}

    listed = await client.get(_tickets(agent_id), headers=AS_ALICE)
    assert listed.status_code == 200, listed.text
    assert listed.json()["data"][0]["escalation"]["person"] == ALICE


async def test_a_ticket_cannot_go_to_a_person_or_lose_its_agent(
    client: httpx.AsyncClient,  # noqa: F811
    db_uri: str,
) -> None:
    agent_id = _agent(db_uri)
    refused = await _file(client, agent_id, [{"key": "assignee", "value": ALICE}])
    assert refused.status_code == 400, refused.text
    assert PERSON_ASSIGNEE_REFUSED in refused.text

    ticket_id = (await _file(client, agent_id)).json()["id"]
    to_person = await _edit(
        client, agent_id, ticket_id, add_labels=[{"key": "assignee", "value": ALICE}]
    )
    assert to_person.status_code == 400, to_person.text
    assert PERSON_ASSIGNEE_REFUSED in to_person.text
    unassigned = await _edit(client, agent_id, ticket_id, remove_labels=["assignee"])
    assert unassigned.status_code == 400, unassigned.text
    assert ASSIGNEE_REQUIRED in unassigned.text


async def test_the_owner_or_a_manager_changes_who_it_escalates_to(
    client: httpx.AsyncClient,  # noqa: F811
    db_uri: str,
) -> None:
    agent_id = _agent(db_uri)
    _share(db_uri, agent_id, LEVEL_EDIT)
    ticket_id = (await _file(client, agent_id)).json()["id"]

    to_bob = await _edit(
        client, agent_id, ticket_id, add_labels=[{"key": ESCALATES_TO_LABEL, "value": BOB}]
    )
    assert to_bob.status_code == 200, to_bob.text
    assert to_bob.json()["escalation"] == {"person": BOB, "has_access": True, "escalates_to": BOB}

    # Someone without access to the agent can't be named.
    to_carol = await _edit(
        client, agent_id, ticket_id, add_labels=[{"key": ESCALATES_TO_LABEL, "value": CAROL}]
    )
    assert to_carol.status_code == 400, to_carol.text

    # An Editor can file and edit tickets, but not pick who they escalate to.
    by_editor = await _edit(
        client,
        agent_id,
        ticket_id,
        headers=AS_BOB,
        add_labels=[{"key": ESCALATES_TO_LABEL, "value": ALICE}],
    )
    assert by_editor.status_code == 403, by_editor.text
    _share(db_uri, agent_id, LEVEL_MANAGE)
    by_manager = await _edit(
        client,
        agent_id,
        ticket_id,
        headers=AS_BOB,
        add_labels=[{"key": ESCALATES_TO_LABEL, "value": ALICE}],
    )
    assert by_manager.status_code == 200, by_manager.text
    assert by_manager.json()["escalation"]["person"] == ALICE

    # Each change is on the ticket's record, with who made it.
    events = await client.get(f"{_tickets(agent_id)}/{ticket_id}/events", headers=AS_ALICE)
    assert events.status_code == 200, events.text
    changes = [
        (event["user_id"], _label(event["payload"]["changes"], ESCALATES_TO_LABEL))
        for event in events.json()["data"]
        if event["kind"] == "updated" and "labels" in event["payload"]["changes"]
    ]
    assert [(actor, label["value"]) for actor, label in changes if label] == [
        (ALICE, BOB),
        (BOB, ALICE),
    ]


async def test_escalations_fall_back_to_the_owner_when_the_person_loses_access(
    client: httpx.AsyncClient,  # noqa: F811
    db_uri: str,
) -> None:
    agent_id = _agent(db_uri)
    _share(db_uri, agent_id, LEVEL_EDIT)
    filed = await _file(client, agent_id, [{"key": ESCALATES_TO_LABEL, "value": BOB}])
    assert filed.status_code == 200, filed.text
    ticket_id = filed.json()["id"]

    project = SqlAlchemyProjectStore(db_uri).get(agent_id, user_id=ALICE)
    assert project is not None
    SqlProjectShareProvider(db_uri).revoke(project, BOB, actor=ALICE)

    lost = {"person": BOB, "has_access": False, "escalates_to": ALICE}
    shown = await client.get(f"{_tickets(agent_id)}/{ticket_id}", headers=AS_ALICE)
    assert shown.status_code == 200, shown.text
    assert shown.json()["escalation"] == lost
    listed = await client.get(_tickets(agent_id), headers=AS_ALICE)
    assert listed.json()["data"][0]["escalation"] == lost

    # The owner picks someone new; until then the ticket keeps naming Bob.
    picked = await _edit(
        client, agent_id, ticket_id, add_labels=[{"key": ESCALATES_TO_LABEL, "value": ALICE}]
    )
    assert picked.status_code == 200, picked.text
    assert picked.json()["escalation"] == {
        "person": ALICE,
        "has_access": True,
        "escalates_to": ALICE,
    }


async def test_an_ordinary_project_keeps_its_assignment_rules(
    client: httpx.AsyncClient,  # noqa: F811
    db_uri: str,
) -> None:
    project_id = uuid.uuid4().hex
    SqlAlchemyProjectStore(db_uri).create(project_id, "Ordinary", ALICE)
    SqlAlchemyFactorySettingsStore(db_uri).update(
        project_id, actor_user_id=ALICE, changes={"enabled": True}
    )
    unassigned = await _file(client, project_id)
    assert unassigned.status_code == 200, unassigned.text
    assert _label(unassigned.json(), "assignee") is None
    assert "escalation" not in unassigned.json()

    to_person = await _file(client, project_id, [{"key": "assignee", "value": BOB}])
    assert to_person.status_code == 200, to_person.text
    assert _label(to_person.json(), "assignee") == {"key": "assignee", "value": BOB}


async def test_only_a_manager_names_someone_else_when_filing(
    client: httpx.AsyncClient,  # noqa: F811
    db_uri: str,
) -> None:
    agent_id = _agent(db_uri)
    _share(db_uri, agent_id, LEVEL_EDIT)
    by_editor = await _file(
        client, agent_id, [{"key": ESCALATES_TO_LABEL, "value": BOB}], headers=AS_BOB
    )
    assert by_editor.status_code == 403, by_editor.text
    # An Editor may still file one that escalates to the owner, however it's spelled.
    to_owner = await _file(
        client, agent_id, [{"key": ESCALATES_TO_LABEL, "value": ALICE.upper()}], headers=AS_BOB
    )
    assert to_owner.status_code == 200, to_owner.text
    assert to_owner.json()["escalation"]["escalates_to"] == ALICE
    defaulted = await _file(client, agent_id, headers=AS_BOB)
    assert defaulted.status_code == 200, defaulted.text
    assert defaulted.json()["escalation"]["person"] == ALICE


async def test_searches_and_filtered_lists_show_the_escalation(
    client: httpx.AsyncClient,  # noqa: F811
    db_uri: str,
) -> None:
    agent_id = _agent(db_uri)
    await _file(client, agent_id)
    expected = {"person": ALICE, "has_access": True, "escalates_to": ALICE}

    searched = await client.get(
        f"{_tickets(agent_id)}/search", params={"q": "Ship"}, headers=AS_ALICE
    )
    assert searched.status_code == 200, searched.text
    assert [hit["escalation"] for hit in searched.json()["data"]] == [expected]

    filtered = await client.get(
        _tickets(agent_id), params={"owner": ALICE, "kind": ""}, headers=AS_ALICE
    )
    assert filtered.status_code == 200, filtered.text
    assert [hit["escalation"] for hit in filtered.json()["data"]] == [expected]

    stage_id = (await client.get(_tickets(agent_id), headers=AS_ALICE)).json()["data"][0][
        "stage_id"
    ]
    by_priority = await client.get(
        _tickets(agent_id), params={"order": "priority", "stage_id": stage_id}, headers=AS_ALICE
    )
    assert by_priority.status_code == 200, by_priority.text
    assert [hit["escalation"] for hit in by_priority.json()["data"]] == [expected]

    finished = await client.get(
        _tickets(agent_id), params={"completed_since": 0}, headers=AS_ALICE
    )
    assert finished.status_code == 200, finished.text
    assert all(hit["escalation"] == expected for hit in finished.json()["data"])
