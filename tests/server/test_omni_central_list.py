"""Omni's Tasks panel is the central list: the Tasks page's Mine, each item "via" its agent."""

from __future__ import annotations

from typing import Any

import pytest

from omnigent.factory.share_provider import SqlProjectShareProvider
from omnigent.server.auth import LEVEL_EDIT
from omnigent.server.omni_agents import OmniAgentService
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    HEADERS,
    client_for,  # noqa: F401
)
from tests.server.test_omni_agent_create import BOB, _as, _plain_board
from tests.server.test_omni_agent_sessions import _agent_project

pytestmark = pytest.mark.asyncio


async def _file(client: Any, project_id: str, title: str, headers: dict[str, str]) -> str:
    created = await client.post(
        f"/v1/projects/{project_id}/tickets", json={"title": title}, headers=headers
    )
    assert created.status_code == 200, created.text
    return created.json()["id"]


async def _rows(client: Any, params: dict[str, str]) -> dict[str, dict[str, Any]]:
    listed = await client.get("/v1/factory/tasks", params=params, headers=HEADERS)
    assert listed.status_code == 200, listed.text
    return {row["id"]: row for row in listed.json()["data"]}


async def _activate(client: Any, project_id: str, headers: dict[str, str]) -> None:
    activated = await client.post(f"/v1/omni-agents/{project_id}/activate", headers=headers)
    assert activated.status_code == 200, activated.text


async def test_omnis_panel_is_the_tasks_page_mine_with_each_item_via_its_agent(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that Omni's panel and the Tasks page's Mine return the same set, under every
    filter the panel can send, and that a shared agent's question for the owner is in it."""
    client = client_for("factory")
    omni_id = _agent_project(db_uri)
    await _activate(client, omni_id, HEADERS)
    board = _plain_board(db_uri)
    store = SqlAlchemyProjectStore(db_uri)
    shared = OmniAgentService(store).create(BOB, name="Authoring PRs")
    await _activate(client, shared.id, _as(BOB))
    project = store.get(shared.id, user_id=BOB)
    assert project is not None
    SqlProjectShareProvider(db_uri).grant(project, ALICE, LEVEL_EDIT, actor=BOB)

    own = await _file(client, omni_id, "Plan the offsite", HEADERS)
    led = await _file(client, board, "Ship the release notes", HEADERS)
    requested = await _file(client, shared.id, "Review the vendored patch", HEADERS)
    bobs = await _file(client, shared.id, "Bob's own cleanup", _as(BOB))
    raised = await client.patch(
        f"/v1/projects/{shared.id}/tickets/{requested}",
        json={"add_labels": [{"key": "needs-human", "value": "Split it in two?"}]},
        headers=_as(BOB),
    )
    assert raised.status_code == 200, raised.text

    mine = await _rows(client, {"show": "mine", "done_days": "7"})
    assert set(mine) == {own, led, requested}
    for task_filter in ("all", "mine"):
        panel = await _rows(client, {"project": omni_id, "filter": task_filter, "done_days": "7"})
        assert set(panel) == set(mine), task_filter
    assert bobs not in panel
    # Each item says where the work is happening; Omni's own say nothing.
    assert {key: row["via"] for key, row in panel.items()} == {
        own: None,
        led: "Release board",
        requested: "Authoring PRs",
    }
    # The shared agent's question waits on Alice, so it's in Omni's Waiting on you.
    assert panel[requested]["needs_you"] is True
    assert panel[requested]["needs_human"] == "Split it in two?"
