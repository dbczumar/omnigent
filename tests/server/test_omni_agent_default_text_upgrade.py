"""An Omni made before its default text changed gets today's opening when its owner opens it.

Only the earlier default opening is replaced, in the description, the instructions and the
mandate; anything added after it stays. An edited mandate, a peek, another person and a
created agent are left alone.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from omnigent.factory.project_settings import factory_settings
from omnigent.server.omni_agents import (
    INSTRUCTIONS_MAX_CHARS,
    OMNI_AGENT_CONFIG_KEY,
    OMNI_DESCRIPTION,
    OMNI_DESCRIPTION_BEFORE,
    OMNI_INSTRUCTIONS,
    OMNI_INSTRUCTIONS_BEFORE,
    OmniAgentService,
    agent_block,
    upgraded_omni_instructions,
)
from omnigent.server.omni_default_text import upgrade_omni_mandate
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    HEADERS,
    client_for,  # noqa: F401
)

pytestmark = pytest.mark.asyncio

JOB = "\n\n## Jobs\n- Keep my pull requests moving. Reply in threads as me."


def _project(db_uri: str, project_id: str) -> Any:
    project = SqlAlchemyProjectStore(db_uri).get(project_id, user_id=ALICE)
    assert project is not None
    return project


def _mandate(db_uri: str, project_id: str) -> str | None:
    return factory_settings(_project(db_uri, project_id).config).get("mandate")


async def _omni_from_before(client: Any, db_uri: str, mandate: str) -> str:
    """Alice's Omni as an earlier server left it: the old description and instructions,
    and *mandate* on its board."""
    omni = (await client.get("/v1/omni-agents/omni", headers=HEADERS)).json()
    opened = await client.get(f"/v1/omni-agents/{omni['id']}/thread", headers=HEADERS)
    assert opened.status_code == 200, opened.text
    factory = client._transport.app.state.factory
    factory.settings.update(omni["id"], actor_user_id=ALICE, changes={"mandate": mandate})
    project = _project(db_uri, omni["id"])
    block = {
        **(agent_block(project) or {}),
        "description": OMNI_DESCRIPTION_BEFORE,
        "instructions": OMNI_INSTRUCTIONS_BEFORE,
    }
    SqlAlchemyProjectStore(db_uri).update(
        omni["id"], user_id=ALICE, config={**project.config, OMNI_AGENT_CONFIG_KEY: block}
    )
    assert _mandate(db_uri, omni["id"]) == mandate
    return str(omni["id"])


async def test_only_the_old_opening_is_replaced() -> None:
    assert upgraded_omni_instructions(OMNI_INSTRUCTIONS_BEFORE + JOB) == OMNI_INSTRUCTIONS + JOB
    assert upgraded_omni_instructions(f"  {OMNI_INSTRUCTIONS_BEFORE}\n") == OMNI_INSTRUCTIONS
    assert upgraded_omni_instructions("Be brief.\n" + OMNI_INSTRUCTIONS_BEFORE) is None
    assert upgraded_omni_instructions(OMNI_INSTRUCTIONS) is None
    assert len(OMNI_INSTRUCTIONS) < 1_200


async def test_opening_an_omni_from_before_gives_it_todays_text_and_keeps_its_jobs(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    omni_id = await _omni_from_before(client, db_uri, OMNI_INSTRUCTIONS_BEFORE + JOB)

    # A hover card's peek changes nothing.
    peek = await client.get(f"/v1/omni-agents/{omni_id}/thread?peek=true", headers=HEADERS)
    assert peek.status_code == 200, peek.text
    assert _mandate(db_uri, omni_id) == OMNI_INSTRUCTIONS_BEFORE + JOB

    opened = await client.get(f"/v1/omni-agents/{omni_id}/thread", headers=HEADERS)
    assert opened.status_code == 200, opened.text
    assert _mandate(db_uri, omni_id) == OMNI_INSTRUCTIONS + JOB
    block = agent_block(_project(db_uri, omni_id)) or {}
    assert block["description"] == OMNI_DESCRIPTION
    assert block["instructions"] == OMNI_INSTRUCTIONS
    agent = (await client.get(f"/v1/omni-agents/{omni_id}", headers=HEADERS)).json()
    assert agent["instructions"] == OMNI_INSTRUCTIONS + JOB
    assert agent["description"] == OMNI_DESCRIPTION

    # Opening it again is a no-op.
    again = await client.get(f"/v1/omni-agents/{omni_id}/thread", headers=HEADERS)
    assert again.status_code == 200, again.text
    assert _mandate(db_uri, omni_id) == OMNI_INSTRUCTIONS + JOB


async def test_a_mandate_the_person_rewrote_is_left_alone(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    rewritten = "Be brief.\n" + OMNI_INSTRUCTIONS_BEFORE
    omni_id = await _omni_from_before(client, db_uri, rewritten)

    opened = await client.get(f"/v1/omni-agents/{omni_id}/thread", headers=HEADERS)
    assert opened.status_code == 200, opened.text
    assert _mandate(db_uri, omni_id) == rewritten


async def test_an_edit_saved_after_the_read_wins_over_the_upgrade(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    omni_id = await _omni_from_before(client, db_uri, OMNI_INSTRUCTIONS_BEFORE + JOB)
    app = client._transport.app
    agent = OmniAgentService(app.state.factory.project_store).get(ALICE, omni_id)
    assert agent is not None and agent.instructions == OMNI_INSTRUCTIONS_BEFORE + JOB

    edited = OMNI_INSTRUCTIONS_BEFORE + "\n\n## Jobs\n- Triage my inbox."
    app.state.factory.settings.update(omni_id, actor_user_id=ALICE, changes={"mandate": edited})
    await upgrade_omni_mandate(app, ALICE, agent)
    assert _mandate(db_uri, omni_id) == edited

    # Someone else's view of it never writes.
    await upgrade_omni_mandate(app, "bob@example.com", replace(agent, instructions=edited))
    assert _mandate(db_uri, omni_id) == edited


async def test_a_created_agent_with_the_old_text_is_left_alone(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    created = await client.post(
        "/v1/omni-agents",
        json={
            "name": "Desk",
            "description": OMNI_DESCRIPTION_BEFORE,
            "instructions": OMNI_INSTRUCTIONS_BEFORE + JOB,
        },
        headers=HEADERS,
    )
    assert created.status_code == 200, created.text
    agent_id = str(created.json()["id"])
    opened = await client.get(f"/v1/omni-agents/{agent_id}/thread", headers=HEADERS)
    assert opened.status_code == 200, opened.text
    assert _mandate(db_uri, agent_id) == (OMNI_INSTRUCTIONS_BEFORE + JOB).strip()
    assert (agent_block(_project(db_uri, agent_id)) or {})[
        "description"
    ] == OMNI_DESCRIPTION_BEFORE


async def test_a_failed_upgrade_still_opens_the_thread(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = client_for("factory")
    omni_id = await _omni_from_before(client, db_uri, OMNI_INSTRUCTIONS_BEFORE + JOB)

    # Stands in for a store error, which can't be produced through the API.
    def failing_update(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("store unavailable")

    monkeypatch.setattr(OmniAgentService, "update", failing_update)
    opened = await client.get(f"/v1/omni-agents/{omni_id}/thread", headers=HEADERS)
    assert opened.status_code == 200, opened.text
    assert (agent_block(_project(db_uri, omni_id)) or {})["description"] == OMNI_DESCRIPTION_BEFORE


async def test_text_that_would_no_longer_fit_is_left_alone(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    long_job = "\n\n## Jobs\n- " + "x" * (INSTRUCTIONS_MAX_CHARS - len(OMNI_INSTRUCTIONS) + 10)
    omni_id = await _omni_from_before(client, db_uri, OMNI_INSTRUCTIONS_BEFORE + long_job)
    project = _project(db_uri, omni_id)
    block = {**(agent_block(project) or {}), "instructions": OMNI_INSTRUCTIONS_BEFORE + long_job}
    SqlAlchemyProjectStore(db_uri).update(
        omni_id, user_id=ALICE, config={**project.config, OMNI_AGENT_CONFIG_KEY: block}
    )

    opened = await client.get(f"/v1/omni-agents/{omni_id}/thread", headers=HEADERS)
    assert opened.status_code == 200, opened.text
    block = agent_block(_project(db_uri, omni_id)) or {}
    assert block["instructions"] == OMNI_INSTRUCTIONS_BEFORE + long_job
    assert block["description"] == OMNI_DESCRIPTION
    # The mandate's cap is larger, so it still takes today's opening.
    assert _mandate(db_uri, omni_id) == OMNI_INSTRUCTIONS + long_job
