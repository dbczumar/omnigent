"""An agent can't set a task's project link by hand, through a project PATCH or a new ticket.

The link is written only by scaling a task up, so the project's ``omni_task`` config and a
ticket's ``project`` label stay the server's to set. A person's PATCH of the config is
unchanged.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from omnigent.omni_agents.task_projects import LABEL_SET_REFUSED, TASK_PROJECT_CONFIG_KEY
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


def _other_project(db_uri: str) -> str:
    project = SqlAlchemyProjectStore(db_uri).create(
        uuid.uuid4().hex, name="Other", user_id=ALICE, config={}
    )
    return project.id


def _link(board: str, ticket_id: str) -> dict[str, Any]:
    return {"board": board, "ticket_id": ticket_id}


async def test_an_agent_session_cannot_patch_the_task_link(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    board = _plain_board(db_uri)
    other = _other_project(db_uri)
    agent = _session(db_uri, board, ALICE)
    patched = await client.patch(
        f"/v1/projects/{other}",
        headers=agent,
        json={"config": {TASK_PROJECT_CONFIG_KEY: _link(board, "t1")}},
    )
    assert patched.status_code == 403, patched.text
    stored = SqlAlchemyProjectStore(db_uri).get(other, user_id=ALICE)
    assert stored is not None and TASK_PROJECT_CONFIG_KEY not in stored.config


async def test_an_agent_session_cannot_create_a_project_with_a_task_link(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    board = _plain_board(db_uri)
    agent = _session(db_uri, board, ALICE)
    created = await client.post(
        "/v1/projects",
        headers=agent,
        json={"name": "Forged", "config": {TASK_PROJECT_CONFIG_KEY: _link(board, "t1")}},
    )
    assert created.status_code == 403, created.text
    names = [p.name for p in SqlAlchemyProjectStore(db_uri).list(user_id=ALICE)]
    assert "Forged" not in names


async def test_a_person_can_still_patch_the_task_link(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    board = _plain_board(db_uri)
    other = _other_project(db_uri)
    patched = await client.patch(
        f"/v1/projects/{other}",
        headers=HEADERS,
        json={"config": {TASK_PROJECT_CONFIG_KEY: _link(board, "t1")}},
    )
    assert patched.status_code == 200, patched.text
    stored = SqlAlchemyProjectStore(db_uri).get(other, user_id=ALICE)
    assert stored is not None
    assert stored.config[TASK_PROJECT_CONFIG_KEY] == _link(board, "t1")


async def test_an_agent_ticket_cannot_be_filed_with_a_project_label(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        board = _plain_board(db_uri)
        # The project names some other task, so the label doesn't match this ticket's link.
        other = _other_project(db_uri)
        SqlAlchemyProjectStore(db_uri).update(
            other, user_id=ALICE, config={TASK_PROJECT_CONFIG_KEY: _link(board, "elsewhere")}
        )
        failed, text = await _call(
            client,
            _session(db_uri, board, ALICE),
            "ticket_create",
            parse_json=False,
            title="Sneak a link in",
            labels=[{"key": "project", "value": other}],
        )
        assert failed and text == LABEL_SET_REFUSED, text
    finally:
        for stop in unregister:
            stop()
