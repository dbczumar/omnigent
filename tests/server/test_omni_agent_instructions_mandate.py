"""An Omni Agent's instructions are its board's mandate once the board is on.

Opening the agent's thread turns its board on and seeds the mandate from the
instructions. From then on the mandate is the one copy: editing the instructions
through the agent API writes the mandate, with its history, and is what the agent's
workers read at launch; a mandate edit from the board shows as the instructions.
An edit made while the board is off still reaches the mandate it comes back with.
"""

from __future__ import annotations

from typing import Any

import pytest

from omnigent.db.envelope import EnvelopeCipherUnavailableError
from omnigent.factory.beta.text_history import history
from omnigent.factory.instructions import AGENT_MANDATE_HEADING
from omnigent.factory.project_settings import factory_enabled, factory_settings
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from omnigent.server import omni_agents as omni_agents_module
from omnigent.server.omni_agents import OMNI_INSTRUCTIONS, agent_block
from omnigent.server.session_instructions import current_session_instructions
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    HEADERS,
    client_for,  # noqa: F401
)
from tests.server.test_omni_agent_scope import _session
from tests.server.test_omni_agent_sessions import _register
from tests.server.test_omni_agent_sharing import BOB, ERIN, _as
from tests.server.test_omni_agent_sharing import _shared_agent as _shared_with_others

pytestmark = pytest.mark.asyncio

SEED = "Keep releases moving."
EDITED = "## Rules\n- Cut releases on Tuesdays.\n- Never merge pull requests."


def _mandate(db_uri: str, project_id: str) -> str | None:
    project = SqlAlchemyProjectStore(db_uri).get(project_id, user_id=ALICE)
    assert project is not None and factory_enabled(project.config)
    return factory_settings(project.config).get("mandate")


def _worker_text(db_uri: str, project_id: str) -> str:
    """What a new worker (a role session) on the agent's board launches with."""
    headers = _session(db_uri, project_id, ALICE, role=True)
    conversation = SqlAlchemyConversationStore(db_uri).get_conversation(
        headers[ORCHESTRATION_SOURCE_HEADER]
    )
    assert conversation is not None
    text = current_session_instructions(conversation)
    assert text is not None
    return text


async def _active_agent(client: Any) -> str:
    created = await client.post(
        "/v1/omni-agents", json={"name": "Release desk", "instructions": SEED}, headers=HEADERS
    )
    assert created.status_code == 200, created.text
    agent_id = str(created.json()["id"])
    opened = await client.get(f"/v1/omni-agents/{agent_id}/thread", headers=HEADERS)
    assert opened.status_code == 200, opened.text
    return agent_id


async def test_editing_the_instructions_updates_what_workers_read(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        agent_id = await _active_agent(client)
        assert _mandate(db_uri, agent_id) == SEED
        assert f"<project_mandate>\n{SEED}\n</project_mandate>" in _worker_text(db_uri, agent_id)

        edited = await client.patch(
            f"/v1/omni-agents/{agent_id}", json={"instructions": EDITED}, headers=HEADERS
        )
        assert edited.status_code == 200, edited.text
        assert edited.json()["instructions"] == EDITED
        assert _mandate(db_uri, agent_id) == EDITED
        worker = _worker_text(db_uri, agent_id)
        assert AGENT_MANDATE_HEADING in worker
        assert f"<project_mandate>\n{EDITED}\n</project_mandate>" in worker
        assert SEED not in worker

        # The edit is in the mandate's history, as the person's.
        factory = client._transport.app.state.factory
        latest = history(factory, agent_id)[0].payload
        assert latest["text"] == EDITED
        assert (latest["by"]["via"], latest["by"]["user_id"]) == ("person", ALICE)

        # A name-only edit leaves the mandate as it is.
        renamed = await client.patch(
            f"/v1/omni-agents/{agent_id}", json={"name": "Releases"}, headers=HEADERS
        )
        assert renamed.status_code == 200, renamed.text
        assert renamed.json()["instructions"] == EDITED
        assert _mandate(db_uri, agent_id) == EDITED
        # The rename doesn't copy the sealed mandate into the plain agent block.
        project = SqlAlchemyProjectStore(db_uri).get(agent_id, user_id=ALICE)
        assert project is not None
        assert (agent_block(project) or {}).get("instructions") == SEED
    finally:
        for stop in unregister:
            stop()


async def test_a_mandate_edit_on_the_board_is_the_agents_instructions(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    agent_id = await _active_agent(client)
    saved = await client.patch(
        f"/v1/projects/{agent_id}/factory/settings", json={"mandate": EDITED}, headers=HEADERS
    )
    assert saved.status_code == 200, saved.text
    agent = await client.get(f"/v1/omni-agents/{agent_id}", headers=HEADERS)
    assert agent.status_code == 200, agent.text
    assert agent.json()["instructions"] == EDITED
    listed = await client.get("/v1/omni-agents", headers=HEADERS)
    assert listed.status_code == 200, listed.text
    [row] = [a for a in listed.json()["data"] if a["id"] == agent_id]
    assert row["instructions"] == EDITED


async def test_an_editor_cant_change_the_rules_through_the_agent_api(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    agent = await _shared_with_others(client)
    refused = await client.patch(
        f"/v1/omni-agents/{agent['id']}", json={"instructions": EDITED}, headers=_as(BOB)
    )
    # Changing the agent through its API takes a Manager.
    assert refused.status_code == 403, refused.text
    assert _mandate(db_uri, agent["id"]) == SEED


async def test_a_managers_instructions_edit_is_the_mandate(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    agent = await _shared_with_others(client)
    edited = await client.patch(
        f"/v1/omni-agents/{agent['id']}", json={"instructions": EDITED}, headers=_as(ERIN)
    )
    assert edited.status_code == 200, edited.text
    assert edited.json()["instructions"] == EDITED
    assert _mandate(db_uri, agent["id"]) == EDITED
    latest = history(client._transport.app.state.factory, agent["id"])[0].payload
    assert (latest["by"]["via"], latest["by"]["user_id"]) == ("person", ERIN)


async def test_resetting_omni_resets_its_mandate(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    omni = (await client.get("/v1/omni-agents/omni", headers=HEADERS)).json()
    opened = await client.get(f"/v1/omni-agents/{omni['id']}/thread", headers=HEADERS)
    assert opened.status_code == 200, opened.text
    edited = await client.patch(
        f"/v1/omni-agents/{omni['id']}", json={"instructions": EDITED}, headers=HEADERS
    )
    assert edited.status_code == 200, edited.text
    assert _mandate(db_uri, omni["id"]) == EDITED

    reset = await client.post("/v1/omni-agents/omni/reset", headers=HEADERS)
    assert reset.status_code == 200, reset.text
    assert reset.json()["instructions"] == OMNI_INSTRUCTIONS
    assert _mandate(db_uri, omni["id"]) == OMNI_INSTRUCTIONS.strip()


async def test_a_rejected_edit_leaves_the_mandate_alone(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    omni = (await client.get("/v1/omni-agents/omni", headers=HEADERS)).json()
    opened = await client.get(f"/v1/omni-agents/{omni['id']}/thread", headers=HEADERS)
    assert opened.status_code == 200, opened.text
    before = _mandate(db_uri, omni["id"])
    refused = await client.patch(
        f"/v1/omni-agents/{omni['id']}",
        json={"instructions": EDITED, "name": "Not Omni"},
        headers=HEADERS,
    )
    assert refused.status_code == 400, refused.text
    assert _mandate(db_uri, omni["id"]) == before


async def test_a_mandate_too_long_to_store_saves_nothing(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    agent_id = await _active_agent(client)
    # Within the request's character limit, but over the mandate's byte limit.
    too_long = "€" * 12_000
    refused = await client.patch(
        f"/v1/omni-agents/{agent_id}",
        json={"instructions": too_long, "monthly_limit_micros": 5_000_000},
        headers=HEADERS,
    )
    assert refused.status_code == 400, refused.text
    assert _mandate(db_uri, agent_id) == SEED
    agent = await client.get(f"/v1/omni-agents/{agent_id}", headers=HEADERS)
    assert agent.json()["monthly_limit_micros"] is None


async def test_an_unreadable_board_still_lists_the_agent(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = client_for("factory")
    agent_id = await _active_agent(client)

    def unavailable(config: Any) -> dict[str, Any]:
        raise EnvelopeCipherUnavailableError("no cipher")

    # Stands in for a key outage, which a test server can't otherwise cause.
    monkeypatch.setattr(omni_agents_module, "factory_settings", unavailable)
    listed = await client.get("/v1/omni-agents", headers=HEADERS)
    assert listed.status_code == 200, listed.text
    [row] = [a for a in listed.json()["data"] if a["id"] == agent_id]
    assert row["instructions"] == SEED


async def test_an_edit_made_while_the_board_is_off_carries_when_it_comes_back(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        agent_id = await _active_agent(client)
        off = await client.put(
            f"/v1/projects/{agent_id}/factory", json={"enabled": False}, headers=HEADERS
        )
        assert off.status_code == 200, off.text

        edited = await client.patch(
            f"/v1/omni-agents/{agent_id}", json={"instructions": EDITED}, headers=HEADERS
        )
        assert edited.status_code == 200, edited.text
        assert edited.json()["instructions"] == EDITED

        # Opening the thread turns the board back on with the edit, not the old mandate.
        reopened = await client.get(f"/v1/omni-agents/{agent_id}/thread", headers=HEADERS)
        assert reopened.status_code == 200, reopened.text
        assert _mandate(db_uri, agent_id) == EDITED
        assert await _instructions(client, agent_id) == EDITED
        worker = _worker_text(db_uri, agent_id)
        assert f"<project_mandate>\n{EDITED}\n</project_mandate>" in worker
        assert SEED not in worker
        factory = client._transport.app.state.factory
        assert history(factory, agent_id)[0].payload["text"] == EDITED
    finally:
        for stop in unregister:
            stop()


async def test_an_edit_before_the_board_first_starts_is_what_it_seeds(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    created = await client.post(
        "/v1/omni-agents", json={"name": "Release desk", "instructions": SEED}, headers=HEADERS
    )
    assert created.status_code == 200, created.text
    agent_id = str(created.json()["id"])
    edited = await client.patch(
        f"/v1/omni-agents/{agent_id}", json={"instructions": EDITED}, headers=HEADERS
    )
    assert edited.status_code == 200, edited.text
    opened = await client.get(f"/v1/omni-agents/{agent_id}/thread", headers=HEADERS)
    assert opened.status_code == 200, opened.text
    assert _mandate(db_uri, agent_id) == EDITED


async def _instructions(client: Any, agent_id: str) -> str:
    agent = await client.get(f"/v1/omni-agents/{agent_id}", headers=HEADERS)
    assert agent.status_code == 200, agent.text
    return str(agent.json()["instructions"])


async def test_resetting_omni_with_its_board_off_resets_the_mandate_it_comes_back_with(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    omni = (await client.get("/v1/omni-agents/omni", headers=HEADERS)).json()
    opened = await client.get(f"/v1/omni-agents/{omni['id']}/thread", headers=HEADERS)
    assert opened.status_code == 200, opened.text
    edited = await client.patch(
        f"/v1/omni-agents/{omni['id']}", json={"instructions": EDITED}, headers=HEADERS
    )
    assert edited.status_code == 200, edited.text
    off = await client.put(
        f"/v1/projects/{omni['id']}/factory", json={"enabled": False}, headers=HEADERS
    )
    assert off.status_code == 200, off.text

    reset = await client.post("/v1/omni-agents/omni/reset", headers=HEADERS)
    assert reset.status_code == 200, reset.text
    reopened = await client.get(f"/v1/omni-agents/{omni['id']}/thread", headers=HEADERS)
    assert reopened.status_code == 200, reopened.text
    assert _mandate(db_uri, omni["id"]) == OMNI_INSTRUCTIONS.strip()
    assert await _instructions(client, omni["id"]) == OMNI_INSTRUCTIONS
