"""E2E: an Omni Agent's instructions and its board's mandate are one text.

Drives a real ``omnigent server`` subprocess (Factory on, header auth) over HTTP:
creating an agent and opening its thread turns its board on with the instructions as
the mandate; editing the instructions writes the mandate its workers launch with; a
mandate edit on the board shows as the instructions; resetting Omni resets both;
an edit made while the board is off is the mandate once it's back on.
"""

from __future__ import annotations

import json
import os
from typing import Any

import httpx
import pytest

from omnigent.factory.project_settings import factory_enabled, factory_settings
from omnigent.server.omni_agents import OMNI_INSTRUCTIONS
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.e2e.test_omni_agent_person_scope_e2e import factory_server  # noqa: F401
from tests.server.routes.test_factory_identity_sessions import ALICE

pytestmark = pytest.mark.asyncio

AS_ALICE = {"X-Forwarded-Email": ALICE}
SEED = "Keep releases moving."
EDITED = "## Rules\n- Cut releases on Tuesdays."
BOARD_EDIT = "## Rules\n- Cut releases on Thursdays."
# Responses go here when set, outside the repository.
_EVIDENCE_DIR_ENV = "AGENT_INSTRUCTIONS_EVIDENCE_DIR"


def _mandate(db_uri: str, project_id: str) -> str | None:
    """The mandate as the server saved it, which every worker launches with."""
    project = SqlAlchemyProjectStore(db_uri).get(project_id, user_id=ALICE)
    assert project is not None and factory_enabled(project.config)
    return factory_settings(project.config).get("mandate")


async def _instructions(client: httpx.AsyncClient, agent_id: str) -> str:
    agent = await client.get(f"/v1/omni-agents/{agent_id}", headers=AS_ALICE)
    assert agent.status_code == 200, agent.text
    return str(agent.json()["instructions"])


async def test_instructions_and_mandate_stay_one_text(
    factory_server: tuple[httpx.AsyncClient, str],  # noqa: F811
) -> None:
    client, db_uri = factory_server
    steps: list[dict[str, Any]] = []
    created = await client.post(
        "/v1/omni-agents", json={"name": "Release desk", "instructions": SEED}, headers=AS_ALICE
    )
    assert created.status_code == 200, created.text
    agent_id = created.json()["id"]
    opened = await client.get(f"/v1/omni-agents/{agent_id}/thread", headers=AS_ALICE)
    assert opened.status_code == 200, opened.text
    assert _mandate(db_uri, agent_id) == SEED
    steps.append({"step": "Opening the thread seeds the mandate", "mandate": SEED})

    edited = await client.patch(
        f"/v1/omni-agents/{agent_id}", json={"instructions": EDITED}, headers=AS_ALICE
    )
    assert edited.status_code == 200, edited.text
    assert edited.json()["instructions"] == EDITED
    assert _mandate(db_uri, agent_id) == EDITED
    steps.append({"step": "Editing the instructions", "mandate": _mandate(db_uri, agent_id)})

    board = await client.patch(
        f"/v1/projects/{agent_id}/factory/settings",
        json={"mandate": BOARD_EDIT},
        headers=AS_ALICE,
    )
    assert board.status_code == 200, board.text
    assert await _instructions(client, agent_id) == BOARD_EDIT
    steps.append(
        {"step": "Editing the mandate", "instructions": await _instructions(client, agent_id)}
    )

    omni = (await client.get("/v1/omni-agents/omni", headers=AS_ALICE)).json()
    opened = await client.get(f"/v1/omni-agents/{omni['id']}/thread", headers=AS_ALICE)
    assert opened.status_code == 200, opened.text
    changed = await client.patch(
        f"/v1/omni-agents/{omni['id']}", json={"instructions": EDITED}, headers=AS_ALICE
    )
    assert changed.status_code == 200, changed.text
    reset = await client.post("/v1/omni-agents/omni/reset", headers=AS_ALICE)
    assert reset.status_code == 200, reset.text
    assert reset.json()["instructions"] == OMNI_INSTRUCTIONS
    assert _mandate(db_uri, omni["id"]) == OMNI_INSTRUCTIONS.strip()
    steps.append({"step": "Resetting Omni", "mandate_is_default": True})

    raw = os.environ.get(_EVIDENCE_DIR_ENV)
    if raw:
        os.makedirs(raw, exist_ok=True)
        with open(os.path.join(raw, "instructions_mandate_e2e.json"), "w") as handle:
            json.dump(steps, handle, indent=2)


async def test_an_edit_made_with_the_board_off_survives_turning_it_back_on(
    factory_server: tuple[httpx.AsyncClient, str],  # noqa: F811
) -> None:
    client, db_uri = factory_server
    created = await client.post(
        "/v1/omni-agents", json={"name": "Release desk", "instructions": SEED}, headers=AS_ALICE
    )
    assert created.status_code == 200, created.text
    agent_id = created.json()["id"]
    opened = await client.get(f"/v1/omni-agents/{agent_id}/thread", headers=AS_ALICE)
    assert opened.status_code == 200, opened.text
    assert _mandate(db_uri, agent_id) == SEED

    off = await client.put(
        f"/v1/projects/{agent_id}/factory", json={"enabled": False}, headers=AS_ALICE
    )
    assert off.status_code == 200, off.text
    edited = await client.patch(
        f"/v1/omni-agents/{agent_id}", json={"instructions": EDITED}, headers=AS_ALICE
    )
    assert edited.status_code == 200, edited.text
    assert edited.json()["instructions"] == EDITED

    reopened = await client.get(f"/v1/omni-agents/{agent_id}/thread", headers=AS_ALICE)
    assert reopened.status_code == 200, reopened.text
    assert _mandate(db_uri, agent_id) == EDITED
    assert await _instructions(client, agent_id) == EDITED
