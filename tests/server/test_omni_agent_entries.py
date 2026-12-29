"""Agent entries: each agent's owner and Managers, and no activity results.

Runs through the real server app. Alice owns the agent and shares it (Bob an Editor,
Carol a Viewer, Erin a Manager); Dave has no access.
"""

from __future__ import annotations

from typing import Any

import pytest

from omnigent.omni_agents import entries
from omnigent.omni_agents.guidance import AGENT_CREATE_TOOL_NAME, AGENT_LIST_TOOL_NAME
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    HEADERS,
    client_for,  # noqa: F401
)
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_create import BOB as TEAM_MANAGER
from tests.server.test_omni_agent_create import _omni_with_team
from tests.server.test_omni_agent_scope import _session
from tests.server.test_omni_agent_sessions import _register
from tests.server.test_omni_agent_sharing import BOB, CAROL, DAVE, ERIN, _as, _shared_agent


@pytest.fixture(autouse=True)
def _fresh_managers() -> Any:
    entries.clear_managers_cache()
    yield
    entries.clear_managers_cache()


async def finish_with_prs(client: Any, project_id: str, title: str, prs: list[str]) -> None:
    """File a ticket on the board as its owner, link *prs* to it, and move it to Done."""
    root = f"/v1/projects/{project_id}/tickets"
    filed = await client.post(root, json={"title": title}, headers=HEADERS)
    assert filed.status_code == 200, filed.text
    done = await client.patch(
        f"{root}/{filed.json()['id']}",
        json={
            "stage_id": "done",
            "comment": "Shipped.",
            "outputs": [{"type": "pull_request", "url": url} for url in prs],
        },
        headers=HEADERS,
    )
    assert done.status_code == 200, done.text


@pytest.mark.asyncio
async def test_an_entry_names_owner_and_managers_but_no_results_of_finished_work(
    client_for: Any,  # noqa: F811
) -> None:
    client = client_for("factory")
    agent = await _shared_agent(client)
    pid = agent["project_id"]
    await finish_with_prs(
        client,
        pid,
        "Cut the release",
        ["https://github.com/acme/app/pull/1", "https://github.com/acme/app/pull/2"],
    )
    await finish_with_prs(
        client, pid, "Fix the flaky test", ["https://github.com/acme/app/pull/3"]
    )
    await finish_with_prs(client, pid, "Write the notes", [])

    for user in (ALICE, BOB, CAROL, ERIN):
        listed = await client.get("/v1/omni-agents", headers=_as(user))
        assert listed.status_code == 200, listed.text
        [entry] = [row for row in listed.json()["data"] if row["id"] == agent["id"]]
        assert entry["owner"] == ALICE
        assert entry["managers"] == [ERIN]
        assert entry["description"] == agent["description"]
        assert "activity" not in entry

    stranger = (await client.get("/v1/omni-agents", headers=_as(DAVE))).json()["data"]
    assert agent["id"] not in {row["id"] for row in stranger}


@pytest.mark.asyncio
async def test_agent_list_returns_each_agents_owner_and_managers_without_results(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        omni_id = await _omni_with_team(client, db_uri)
        front_lead = _session(db_uri, omni_id, ALICE)
        failed, made = await _call(
            client, front_lead, AGENT_CREATE_TOOL_NAME, name="Deploys", description="Ships"
        )
        assert not failed, made
        await finish_with_prs(
            client, made["id"], "Ship it", ["https://github.com/acme/app/pull/4"]
        )

        failed, listed = await _call(client, front_lead, AGENT_LIST_TOOL_NAME)
        assert not failed, listed
        [row] = [row for row in listed["data"] if row["id"] == made["id"]]
        assert (row["name"], row["description"], row["owner"]) == ("Deploys", "Ships", ALICE)
        assert row["managers"] == [TEAM_MANAGER]
        assert "activity" not in row
    finally:
        for undo in unregister:
            undo()
