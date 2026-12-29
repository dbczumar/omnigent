"""An Omni Agent edits one bullet of its mandate, and hears when the mandate is too long.

Runs a real ``omnigent server`` subprocess, as the mandate history e2e does, and calls
the Factory tool gateway the way an agent session's tool bridge does.
"""

from __future__ import annotations

import json

from omnigent.omni_agents.mandate_edits import MANDATE_TARGET_BYTES, MANDATE_TARGET_TOKENS
from tests.e2e.test_omni_agent_mandate_history_e2e import (
    Server,
    _mandate,
    _session_in,
    _tool,
    server,  # noqa: F401
)

RULES = "## Rules\n- Ship weekly.\n- Ask Alice before deploys.\n- Keep PRs small."


def test_the_agent_edits_one_bullet_and_is_told_when_over_target(
    server: Server,  # noqa: F811
) -> None:
    created = server.http.post(
        "/v1/projects",
        json={"name": "Omni", "config": {"omni_agent": {"v": 1, "instructions": RULES}}},
    )
    assert created.status_code == 200, created.text
    agent = created.json()["id"]
    activated = server.http.post(f"/v1/omni-agents/{agent}/activate")
    assert activated.status_code == 200, activated.text
    front = _session_in(server, agent)

    # A bullet edit changes only that bullet.
    receipt = json.loads(
        _tool(
            server,
            front,
            "omni_mandate_edit",
            operation="replace_bullet",
            bullet="Ask Alice",
            text="Ask Bob before deploys.",
        )
    )
    assert _mandate(server, agent) == RULES.replace("Alice", "Bob")
    assert receipt["saved"] is True
    assert receipt["over_target"] is False and "note" not in receipt
    assert receipt["target_tokens"] == MANDATE_TARGET_TOKENS
    assert "applies now" in receipt["result"]

    # Each edit is kept in the mandate's history, so a Manager can undo it.
    history = server.http.get(f"/v1/projects/{agent}/factory/mandate-history").json()
    assert history["items"][0]["text"] == RULES.replace("Alice", "Bob")

    # Pushed past the target, the write says so, and still saves.
    long_rule = "Always " + "check the release calendar and the on-call rota " * 130
    assert len(long_rule) > MANDATE_TARGET_BYTES
    receipt = json.loads(
        _tool(
            server,
            front,
            "omni_mandate_edit",
            operation="add_bullet",
            section="Rules",
            text=long_rule,
        )
    )
    assert receipt["saved"] is True and receipt["over_target"] is True
    assert "over its 1,500-token target" in receipt["note"]
    assert receipt["mandate_bytes"] == len(_mandate(server, agent).encode())

    # The same rule again is refused: the agent sharpens the one already there.
    response = server.http.post(
        "/v1/factory/mcp",
        headers=front,
        json={
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": "omni_mandate_edit",
                "arguments": {"operation": "add_bullet", "section": "Rules", "text": long_rule},
            },
        },
    )
    result = response.json()["result"]
    assert result["isError"] is True
    assert "already there" in result["content"][0]["text"]
