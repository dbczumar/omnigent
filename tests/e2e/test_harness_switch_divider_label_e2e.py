"""Switching off a custom bundle names its harness on the divider, not the bundle's id.

A real server seeds its built-in agents. A session runs an uploaded bundle named
``omni_thread`` on the Claude SDK harness and is switched to the built-in Codex agent;
no turn runs, so no runner is needed.
"""

from __future__ import annotations

from pathlib import Path

import httpx

from omnigent.server.routes.sessions.routes_harness_switch import HARNESS_SWITCHED_EVENT_TYPE
from tests._helpers.live_server import isolated_local_server
from tests._helpers.session import post_session_bundle
from tests.server.helpers import build_agent_bundle


def test_switching_off_a_custom_bundle_names_its_harness(tmp_path: Path) -> None:
    with (
        isolated_local_server(tmp_path / "server") as base_url,
        httpx.Client(base_url=base_url, trust_env=False, timeout=60) as client,
    ):
        bundle = build_agent_bundle(
            name="omni_thread",
            executor={"type": "omnigent", "config": {"harness": "claude-sdk"}},
            include_llm=False,
        )
        created = post_session_bundle(client.post, "/v1/sessions", bundle)
        assert created.status_code == 201, created.text
        session_id = created.json()["session_id"]

        listed = client.get("/v1/agents", params={"limit": 1000})
        listed.raise_for_status()
        codex = next(a for a in listed.json()["data"] if a["name"] == "codex-native-ui")
        switched = client.post(
            f"/v1/sessions/{session_id}/switch-harness", json={"agent_id": codex["id"]}
        )
        assert switched.status_code == 200, switched.text
        assert switched.json()["previous_agent_name"] == "omni_thread"
        assert switched.json()["previous_harness_label"] == "Claude SDK"
        assert switched.json()["harness_label"] == "Codex"

        items = client.get(
            f"/v1/sessions/{session_id}/items",
            params={"limit": 200, "type": "resource_event"},
        )
        items.raise_for_status()
        events = [
            item.get("data") or item
            for item in items.json()["data"]
            if (item.get("data") or item).get("event_type") == HARNESS_SWITCHED_EVENT_TYPE
        ]
        assert len(events) == 1, events
        assert events[0]["resource"]["from_label"] == "Claude SDK"
        assert events[0]["resource"]["to_label"] == "Codex"
