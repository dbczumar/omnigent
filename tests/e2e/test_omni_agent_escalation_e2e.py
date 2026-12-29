"""E2E: tickets on an Omni Agent's board go to an agent and escalate to a person.

Starts a real ``omnigent server`` subprocess with Factory on and header auth, in a
scrubbed environment, and drives it over HTTP as the agent's owner, Alice, and Bob,
who it's shared with. It proves:

- a task the agent's chat records, and a ticket Alice files, go to the agent's Lead
  and escalate to Alice;
- assigning a ticket to a person, or leaving it unassigned, is refused;
- Alice can make a ticket escalate to Bob, and an Editor can't change it back;
- once Bob loses access, the ticket says so and escalations go to Alice again.
"""

from __future__ import annotations

from typing import Any

import httpx

from omnigent.factory.identity_store import BACK_OFFICE_IDENTITY_UUID
from omnigent.factory.share_provider import SqlProjectShareProvider
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.e2e.test_omni_agent_person_scope_e2e import factory_server  # noqa: F401 — fixture
from tests.server.routes.test_factory_identity_sessions import ALICE
from tests.server.routes.test_factory_routes import BOB
from tests.server.test_omni_agent_scope import _session, _shared_agent, _task

AS_ALICE = {"X-Forwarded-Email": ALICE}
AS_BOB = {"X-Forwarded-Email": BOB}


def _escalates_to(value: str) -> dict[str, Any]:
    return {"add_labels": [{"key": "escalates-to", "value": value}]}


async def test_agent_tickets_go_to_the_lead_and_escalate_to_a_person_with_access(
    factory_server: tuple[httpx.AsyncClient, str],  # noqa: F811
) -> None:
    client, db_uri = factory_server
    project_id = await _shared_agent(client, db_uri)
    tickets = f"/v1/projects/{project_id}/tickets"

    # A task the agent's chat records goes to its back office and escalates to its owner.
    recorded = await _task(client, _session(db_uri, project_id, ALICE), "Rotate the signing key")
    shown = await client.get(f"{tickets}/{recorded}", headers=AS_ALICE)
    assert shown.status_code == 200, shown.text
    assignee = next(label for label in shown.json()["labels"] if label["key"] == "assignee")
    assert assignee["identity_id"] == BACK_OFFICE_IDENTITY_UUID
    assert shown.json()["escalation"] == {
        "person": ALICE,
        "has_access": True,
        "escalates_to": ALICE,
    }

    filed = await client.post(tickets, json={"title": "Ship the fix"}, headers=AS_ALICE)
    assert filed.status_code == 200, filed.text
    ticket = filed.json()["id"]
    assert filed.json()["escalation"]["person"] == ALICE

    # People aren't assignees, and a ticket never goes without its agent.
    to_person = await client.patch(
        f"{tickets}/{ticket}",
        json={"add_labels": [{"key": "assignee", "value": BOB}]},
        headers=AS_ALICE,
    )
    assert to_person.status_code == 400, to_person.text
    unassigned = await client.patch(
        f"{tickets}/{ticket}", json={"remove_labels": ["assignee"]}, headers=AS_ALICE
    )
    assert unassigned.status_code == 400, unassigned.text

    # Alice makes it escalate to Bob; Bob, an Editor, can't hand it back.
    to_bob = await client.patch(f"{tickets}/{ticket}", json=_escalates_to(BOB), headers=AS_ALICE)
    assert to_bob.status_code == 200, to_bob.text
    assert to_bob.json()["escalation"]["escalates_to"] == BOB
    by_editor = await client.patch(
        f"{tickets}/{ticket}", json=_escalates_to(ALICE), headers=AS_BOB
    )
    assert by_editor.status_code == 403, by_editor.text

    # Bob loses access: the ticket still names him, but escalations go to Alice.
    project = SqlAlchemyProjectStore(db_uri).get(project_id, user_id=ALICE)
    assert project is not None
    SqlProjectShareProvider(db_uri).revoke(project, BOB, actor=ALICE)
    board = await client.get(tickets, headers=AS_ALICE)
    assert board.status_code == 200, board.text
    lost = next(item for item in board.json()["data"] if item["id"] == ticket)
    assert lost["escalation"] == {"person": BOB, "has_access": False, "escalates_to": ALICE}
