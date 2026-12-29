"""E2E: in a shared agent's threads only its Managers change the harness.

Starts a real ``omnigent server`` subprocess with Factory on and header auth, and
drives it over HTTP. A Manager switches their thread with the agent to Codex; an
Editor's switch of their own thread is refused; a thread outside any agent stays
its owner's to switch. The agent's roles follow the same rule.
"""

from __future__ import annotations

from typing import Any

import httpx

from tests.e2e.test_omni_agent_person_scope_e2e import factory_server  # noqa: F401
from tests.server.routes.test_factory_identity_sessions import ALICE
from tests.server.routes.test_factory_routes import BOB

EDITOR = "erin@example.com"
_THREAD_LABEL = "omni_agent_thread"


def _as(user: str) -> dict[str, str]:
    return {"X-Forwarded-Email": user}


async def _builtin(client: httpx.AsyncClient, name: str) -> str:
    listed = await client.get("/v1/agents", params={"limit": 1000}, headers=_as(ALICE))
    listed.raise_for_status()
    return next(a["id"] for a in listed.json()["data"] if a["name"] == name)


async def _thread(
    client: httpx.AsyncClient, user: str, agent_id: str | None, project_id: str | None
) -> str:
    body: dict[str, Any] = {"agent_id": agent_id, "initial_items": []}
    if project_id is not None:
        body["project_id"] = project_id
        body["labels"] = {_THREAD_LABEL: project_id}
    created = await client.post("/v1/sessions", json=body, headers=_as(user))
    assert created.status_code == 201, created.text
    return str(created.json()["id"])


async def test_only_a_shared_agents_managers_switch_the_harness_in_its_threads(
    factory_server: tuple[httpx.AsyncClient, str],  # noqa: F811
) -> None:
    client, _ = factory_server
    claude = await _builtin(client, "claude-native-ui")
    codex = await _builtin(client, "codex-native-ui")
    created = await client.post("/v1/omni-agents", json={"name": "Ops desk"}, headers=_as(ALICE))
    assert created.status_code == 200, created.text
    agent = created.json()
    opened = await client.get(f"/v1/omni-agents/{agent['id']}/thread", headers=_as(ALICE))
    assert opened.status_code == 200, opened.text
    shares = f"/v1/projects/{agent['project_id']}/factory/shares"
    for user, level in ((BOB, "manager"), (EDITOR, "editor")):
        granted = await client.put(f"{shares}/{user}", headers=_as(ALICE), json={"level": level})
        assert granted.status_code == 200, granted.text

    def switch(session_id: str, user: str) -> Any:
        return client.post(
            f"/v1/sessions/{session_id}/switch-harness",
            json={"agent_id": codex},
            headers=_as(user),
        )

    editors = await _thread(client, EDITOR, claude, agent["project_id"])
    refused = await switch(editors, EDITOR)
    assert refused.status_code == 403, refused.text
    assert "Managers" in refused.text, refused.text
    shown = await client.get(f"/v1/sessions/{editors}", headers=_as(EDITOR))
    assert shown.json()["agent_id"] == claude

    managers = await _thread(client, BOB, claude, agent["project_id"])
    switched = await switch(managers, BOB)
    assert switched.status_code == 200, switched.text
    assert switched.json()["harness_label"] == "Codex"
    owners = await _thread(client, ALICE, claude, agent["project_id"])
    assert (await switch(owners, ALICE)).status_code == 200
    # Each thread stays its starter's: a Manager can't switch the Editor's.
    assert (await switch(editors, BOB)).status_code in (403, 404)

    # The Editor's own chat outside any agent is still theirs to switch.
    own = await _thread(client, EDITOR, claude, None)
    freed = await switch(own, EDITOR)
    assert freed.status_code == 200, freed.text

    # The agent's roles: a Manager changes the harness, an Editor can't.
    roles = f"/v1/projects/{agent['project_id']}/identities"
    listed = await client.get(roles, headers=_as(ALICE))
    assert listed.status_code == 200, listed.text
    lead = next(role for role in listed.json()["data"] if role["is_lead"])
    harness = {"session_overrides": {"harness": "codex-native"}}
    editor_edit = await client.patch(f"{roles}/{lead['id']}", json=harness, headers=_as(EDITOR))
    assert editor_edit.status_code == 403, editor_edit.text
    manager_edit = await client.patch(f"{roles}/{lead['id']}", json=harness, headers=_as(BOB))
    assert manager_edit.status_code == 200, manager_edit.text
    assert manager_edit.json()["effective_harness"] == "codex-native", manager_edit.text
    owner_view = await client.get(f"{roles}/{lead['id']}", headers=_as(ALICE))
    assert owner_view.json()["session_overrides"]["harness"] == "codex-native"
