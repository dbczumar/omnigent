"""agent_list in a grantee's Omni: agents shared as Editor or Manager, never Viewer-only."""

from __future__ import annotations

from typing import Any

import pytest

from omnigent.omni_agents.guidance import AGENT_LIST_TOOL_NAME, TASK_TOOL_NAME
from tests._helpers.omni_guidance import assert_lives_in
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    client_for,  # noqa: F401
)
from tests.server.routes.test_factory_routes import BOB
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_scope import _session
from tests.server.test_omni_agent_sessions import _agent_project, _register

pytestmark = pytest.mark.asyncio


def _as(user: str) -> dict[str, str]:
    return {"X-Forwarded-Email": user}


async def _alices(client: Any, name: str, level: str | None) -> str:
    """An active agent of Alice's, shared with Bob at *level* unless it's ``None``."""
    created = await client.post(
        "/v1/omni-agents", json={"name": name, "instructions": "Work."}, headers=_as(ALICE)
    )
    assert created.status_code == 200, created.text
    agent = created.json()
    opened = await client.get(f"/v1/omni-agents/{agent['id']}/thread", headers=_as(ALICE))
    assert opened.status_code == 200, opened.text
    if level is not None:
        granted = await client.put(
            f"/v1/projects/{agent['project_id']}/factory/shares/{BOB}",
            headers=_as(ALICE),
            json={"level": level},
        )
        assert granted.status_code == 200, granted.text
    return str(agent["id"])


async def test_a_grantees_omni_lists_agents_they_can_give_work_to(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        editor = await _alices(client, "Deploys", "editor")
        manager = await _alices(client, "Billing", "manager")
        viewer = await _alices(client, "Audit log", "viewer")
        unshared = await _alices(client, "Private", None)
        bobs_omni = _agent_project(db_uri, owner=BOB)
        activated = await client.post(f"/v1/omni-agents/{bobs_omni}/activate", headers=_as(BOB))
        assert activated.status_code == 200, activated.text
        made = await client.post(
            "/v1/omni-agents", json={"name": "Bob's notes", "instructions": "x"}, headers=_as(BOB)
        )
        assert made.status_code == 200, made.text
        own = made.json()["id"]
        chat = _session(db_uri, bobs_omni, BOB)

        failed, listed = await _call(client, chat, AGENT_LIST_TOOL_NAME)
        assert not failed, listed
        access = {row["id"]: row["access"] for row in listed["data"]}
        assert access[own] == "owner"
        assert access[editor] == "editor" and access[manager] == "manager"
        assert viewer not in access and unshared not in access and bobs_omni not in access

        revoked = await _alices(client, "Payroll", "editor")
        project = (await client.get(f"/v1/omni-agents/{revoked}", headers=_as(ALICE))).json()
        dropped = await client.delete(
            f"/v1/projects/{project['project_id']}/factory/shares/{BOB}", headers=_as(ALICE)
        )
        assert dropped.status_code in (200, 204), dropped.text
        failed, listed = await _call(client, chat, AGENT_LIST_TOOL_NAME)
        assert not failed, listed
        assert revoked not in {row["id"] for row in listed["data"]}

        for hidden in (viewer, unshared, revoked):
            failed, refused = await _call(client, chat, AGENT_LIST_TOOL_NAME, agent_id=hidden)
            assert failed and "not found" in str(refused).lower(), refused
            failed, refused = await _call(
                client, chat, TASK_TOOL_NAME, title="Do it", handed_to=hidden
            )
            assert failed, refused
    finally:
        for stop in unregister:
            stop()


def test_guidance_counts_shared_agents_and_keeps_the_thread_the_persons() -> None:
    assert_lives_in(
        "skill:omni-hand-off",
        f"`{AGENT_LIST_TOOL_NAME}` includes agents shared with the person",
        "the thread is still the person's own",
    )


def test_guidance_retries_a_refused_hand_off_and_never_hands_it_back() -> None:
    """A refused hand-off is retried once and kept on Omni's own board, not given to the person."""
    assert_lives_in(
        "skill:omni-hand-off",
        "A refused hand-off, or missing task tools, gets one retry",
        "keep the task on your own board",
        "Never ask the person to route it.",
    )
