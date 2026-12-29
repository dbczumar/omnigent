"""A task's row and its brief read the agent's latest update, which a person's comment keeps."""

from __future__ import annotations

from typing import Any

import pytest

from omnigent.server.omni_agents import OmniAgentService
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    HEADERS,
    client_for,  # noqa: F401
)
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_create import _plain_board
from tests.server.test_omni_agent_scope import _session
from tests.server.test_omni_agent_sessions import _register

pytestmark = pytest.mark.asyncio


async def _ticket(client: Any, project_id: str, ticket_id: str) -> dict[str, Any]:
    read = await client.get(f"/v1/projects/{project_id}/tickets/{ticket_id}", headers=HEADERS)
    assert read.status_code == 200, read.text
    return read.json()


async def _comment(client: Any, project_id: str, ticket_id: str, text: str) -> None:
    posted = await client.post(
        f"/v1/projects/{project_id}/tickets/{ticket_id}/comments",
        json={"text": text},
        headers=HEADERS,
    )
    assert posted.status_code == 200, posted.text


async def test_answering_an_agents_question_keeps_the_tasks_latest_update(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        await _answer_and_reply(client, db_uri)
    finally:
        for undo in unregister:
            undo()


async def _answer_and_reply(client: Any, db_uri: str) -> None:
    agent_id = OmniAgentService(SqlAlchemyProjectStore(db_uri)).create(ALICE, name="Demo").id
    activated = await client.post(f"/v1/omni-agents/{agent_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    created = await client.post(
        f"/v1/projects/{agent_id}/tickets", json={"title": "Pick the demo color"}, headers=HEADERS
    )
    assert created.status_code == 200, created.text
    task = created.json()["id"]
    agent = _session(db_uri, agent_id, ALICE, role=True)
    failed, out = await _call(
        client,
        agent,
        "ticket_comment",
        ticket_id=task,
        text="Drafted both colors; waiting on your pick.",
        audience="human",
    )
    assert not failed, out
    assert (await _ticket(client, agent_id, task))["latest_update"] == (
        "Drafted both colors; waiting on your pick."
    )

    await _comment(client, agent_id, task, "Blue")

    # The row and the brief both read this, so neither shows the answer as the update.
    assert (await _ticket(client, agent_id, task))["latest_update"] == (
        "Drafted both colors; waiting on your pick."
    )
    listed = await client.get(
        "/v1/factory/tasks", params={"show": "all", "project": agent_id}, headers=HEADERS
    )
    assert listed.status_code == 200, listed.text
    (row,) = [row for row in listed.json()["data"] if row["id"] == task]
    assert row["latest_update"] == "Drafted both colors; waiting on your pick."

    # The agent's reply is the next update.
    failed, out = await _call(
        client,
        agent,
        "ticket_comment",
        ticket_id=task,
        text="Got it: the demo color is blue.",
        audience="human",
    )
    assert not failed, out
    assert (await _ticket(client, agent_id, task))["latest_update"] == (
        "Got it: the demo color is blue."
    )


async def test_a_persons_comment_on_an_ordinary_board_is_still_its_latest_update(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    board = _plain_board(db_uri)
    created = await client.post(
        f"/v1/projects/{board}/tickets", json={"title": "Prepare release"}, headers=HEADERS
    )
    assert created.status_code == 200, created.text
    ticket = created.json()["id"]

    await _comment(client, board, ticket, "Ship it Tuesday.")

    assert (await _ticket(client, board, ticket))["latest_update"] == "Ship it Tuesday."
