"""E2E: everyone who can see a shared project reads the lead its owner named.

Runs against a real ``omnigent server`` subprocess with Factory on, in a scrubbed
environment. Alice names Carol as her Release board's lead in its settings and shares the
board with Bob as an Editor. Bob's reads of the board, alone and in his project list, name
Carol as its lead, and carry none of Alice's other settings.
"""

from __future__ import annotations

import httpx

from omnigent.factory.share_provider import SqlProjectShareProvider
from omnigent.server.auth import LEVEL_EDIT
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.e2e.test_omni_agent_person_scope_e2e import factory_server  # noqa: F401 — fixture
from tests.server.routes.test_factory_identity_sessions import ALICE
from tests.server.routes.test_factory_routes import BOB
from tests.server.test_omni_agent_create import _plain_board

AS_ALICE = {"X-Forwarded-Email": ALICE}
AS_BOB = {"X-Forwarded-Email": BOB}
CAROL = "carol@example.com"


async def test_an_editor_of_a_shared_project_sees_the_lead_its_owner_named(
    factory_server: tuple[httpx.AsyncClient, str],  # noqa: F811
) -> None:
    client, db_uri = factory_server
    board = _plain_board(db_uri)
    own = await client.get(f"/v1/projects/{board}", headers=AS_ALICE)
    assert own.status_code == 200, own.text
    config = {**own.json()["config"], "lead": CAROL, "model": "owner-default-model"}
    saved = await client.patch(f"/v1/projects/{board}", json={"config": config}, headers=AS_ALICE)
    assert saved.status_code == 200, saved.text
    assert saved.json()["config"]["lead"] == CAROL

    project = SqlAlchemyProjectStore(db_uri).get(board, user_id=ALICE)
    assert project is not None
    SqlProjectShareProvider(db_uri).grant(project, BOB, LEVEL_EDIT, actor=ALICE)

    read = await client.get(f"/v1/projects/{board}", headers=AS_BOB)
    assert read.status_code == 200, read.text
    body = read.json()
    assert body["shared"] is True and body["owner_id"] == ALICE
    # The named lead, not the owner, and none of the owner's session defaults.
    assert body["config"] == {"lead": CAROL}

    listed = await client.get("/v1/projects", headers=AS_BOB)
    assert listed.status_code == 200, listed.text
    shared = [entry for entry in listed.json()["shared_projects"] if entry["id"] == board]
    assert shared and shared[0]["config"] == {"lead": CAROL}

    # Clearing the lead puts the owner back for everyone.
    del config["lead"]
    cleared = await client.patch(
        f"/v1/projects/{board}", json={"config": config}, headers=AS_ALICE
    )
    assert cleared.status_code == 200, cleared.text
    again = await client.get(f"/v1/projects/{board}", headers=AS_BOB)
    assert again.json()["config"] == {} and again.json()["owner_id"] == ALICE
