"""E2E: a Manager changes an agent's worker harness the way its Settings page does,
and it saves; an Editor reads it but can't change it.

Starts a real ``omnigent server`` subprocess with Factory on and header auth, and
drives it over HTTP.
"""

from __future__ import annotations

import httpx

from tests.e2e.test_omni_agent_person_scope_e2e import factory_server  # noqa: F401
from tests.server.routes.test_factory_identity_sessions import ALICE
from tests.server.routes.test_factory_routes import BOB

EDITOR = "erin@example.com"


def _as(user: str) -> dict[str, str]:
    return {"X-Forwarded-Email": user}


async def test_a_managers_worker_harness_choice_saves_and_an_editor_only_reads_it(
    factory_server: tuple[httpx.AsyncClient, str],  # noqa: F811
) -> None:
    client, _ = factory_server
    created = await client.post("/v1/omni-agents", json={"name": "Build desk"}, headers=_as(ALICE))
    assert created.status_code == 200, created.text
    agent = created.json()
    opened = await client.get(f"/v1/omni-agents/{agent['id']}/thread", headers=_as(ALICE))
    assert opened.status_code == 200, opened.text
    shares = f"/v1/projects/{agent['project_id']}/factory/shares"
    for user, level in ((BOB, "manager"), (EDITOR, "editor")):
        granted = await client.put(f"{shares}/{user}", headers=_as(ALICE), json={"level": level})
        assert granted.status_code == 200, granted.text
    path = f"/v1/projects/{agent['project_id']}/worker-harness"

    shown = await client.get(path, headers=_as(BOB))
    assert shown.status_code == 200, shown.text
    assert (shown.json()["worker_harness"], shown.json()["is_default"]) == ("claude-native", True)
    assert {"claude-native", "codex-native"} <= {o["harness"] for o in shown.json()["options"]}

    refused = await client.put(path, json={"harness": "codex-native"}, headers=_as(EDITOR))
    assert refused.status_code == 403, refused.text

    saved = await client.put(path, json={"harness": "codex-native"}, headers=_as(BOB))
    assert saved.status_code == 200, saved.text
    assert (saved.json()["worker_harness"], saved.json()["is_default"]) == ("codex-native", False)

    # It's kept: the setting and the agent both read it back, for the Editor too.
    reread = await client.get(path, headers=_as(EDITOR))
    assert reread.status_code == 200, reread.text
    assert reread.json()["worker_harness"] == "codex-native"
    page = await client.get(f"/v1/omni-agents/{agent['id']}", headers=_as(EDITOR))
    assert (page.json()["worker_harness"], page.json()["access"]) == ("codex-native", "editor")
