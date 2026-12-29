"""An Omni Agent adds and changes its own role through a real server, and its owner
undoes both. Runs like the mandate history test: a real server, no LLM, and the agent's
session calling the Factory tool gateway the way its tool bridge does."""

from __future__ import annotations

import json
from typing import Any

from tests.e2e.test_omni_agent_mandate_history_e2e import (
    Server,
    _session_in,
    server,  # noqa: F401
)


def _tool(served: Server, session: dict[str, str], tool: str, **arguments: Any) -> str:
    """Call *tool* through the gateway; the shared helper's own ``name`` would clash."""
    response = served.http.post(
        "/v1/factory/mcp",
        headers=session,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": tool, "arguments": arguments},
        },
    )
    assert response.status_code == 200, response.text
    result = response.json()["result"]
    assert not result.get("isError"), result
    return str(result["content"][0]["text"])


def _retired(served: Server, session: dict[str, str], role_id: str) -> bool:
    listed = json.loads(_tool(served, session, "identity_list"))
    (role,) = [item for item in listed["data"] if item["id"] == role_id]
    return bool(role["retired"])


def test_the_agent_adds_a_role_and_its_owner_undoes_it(
    server: Server,  # noqa: F811
) -> None:
    created = server.http.post(
        "/v1/projects",
        json={
            "name": "Omni",
            "config": {"omni_agent": {"v": 1, "instructions": "Help with releases."}},
        },
    )
    assert created.status_code == 200, created.text
    agent = created.json()["id"]
    activated = server.http.post(f"/v1/omni-agents/{agent}/activate")
    assert activated.status_code == 200, activated.text
    history_path = f"/v1/projects/{agent}/factory/role-history"

    # The front lead adds a role and then changes it, with no one approving either.
    front = _session_in(server, agent)
    front_id = front["X-Omnigent-Session-Id"]
    role = json.loads(
        _tool(server, front, "identity_create", name="Writer", instructions="Write notes.")
    )
    _tool(server, front, "identity_update", identity_id=role["id"], instructions="Write docs.")

    # Each change is recorded: who made it, when, and the role before and after.
    history = server.http.get(history_path).json()
    assert history["kept"] is True
    edited, added, before = history["items"]
    assert (edited["text"], edited["via"], edited["session_id"]) == (
        "Write docs.",
        "session",
        front_id,
    )
    assert (added["name"], added["text"], added["present"]) == ("Writer", "Write notes.", True)
    assert (before["via"], before["present"]) == ("baseline", False)
    assert edited["at"] >= added["at"] > 0

    # The owner, a Manager, undoes the add: the role is retired, and that's recorded too.
    undone = server.http.post(history_path + "/restore", json={"revision_id": before["id"]})
    assert undone.status_code == 200, undone.text
    assert _retired(server, front, role["id"])
    newest = server.http.get(history_path).json()["items"][0]
    assert (newest["via"], newest["present"], newest["restored_from"]) == (
        "restore",
        False,
        before["id"],
    )

    # An ordinary Factory project's roles keep no history.
    ordinary = server.http.post(
        "/v1/projects", json={"name": "Payments", "config": {"host_type": "managed"}}
    )
    assert ordinary.status_code == 200, ordinary.text
    board = ordinary.json()["id"]
    enabled = server.http.put(f"/v1/projects/{board}/factory", json={"enabled": True})
    assert enabled.status_code == 200, enabled.text
    lead = _session_in(server, board)
    _tool(server, lead, "identity_create", name="Writer", instructions="Write notes.")
    assert server.http.get(f"/v1/projects/{board}/factory/role-history").json() == {
        "kept": False,
        "items": [],
    }
