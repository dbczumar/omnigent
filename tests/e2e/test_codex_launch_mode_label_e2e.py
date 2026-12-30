"""A Codex session names its mode from the start, before Codex reports it."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from omnigent.native.permission_modes import PERMISSION_LAUNCH_ARGS
from tests._helpers.live_server import isolated_local_server
from tests._helpers.native_session import create_native_session

_APPROVAL_MODE_LABEL = "omnigent.codex_native.approval_mode"


@pytest.mark.parametrize(
    ("launch_args", "expected"),
    [
        (PERMISSION_LAUNCH_ARGS["codex-native"]["approve-for-me"], "approve-for-me"),
        (PERMISSION_LAUNCH_ARGS["codex-native"]["full-access"], "full-access"),
        (["--sandbox", "workspace-write"], None),
    ],
)
def test_a_codex_create_labels_the_mode_its_launch_args_pin(
    tmp_path: Path, launch_args: list[str], expected: str | None
) -> None:
    with (
        isolated_local_server(tmp_path / "server") as base_url,
        httpx.Client(base_url=base_url, trust_env=False, timeout=30) as client,
    ):
        created = create_native_session(
            client,
            base_url,
            harness="codex",
            metadata={"terminal_launch_args": launch_args},
        )
        session = client.get(f"/v1/sessions/{created['session_id']}")
        assert session.status_code == 200, session.text
        body = session.json()
        assert body.get("terminal_launch_args") == launch_args
        assert (body.get("labels") or {}).get(_APPROVAL_MODE_LABEL) == expected


def test_a_codex_agent_session_labels_the_mode_its_launch_args_pin(tmp_path: Path) -> None:
    launch_args = PERMISSION_LAUNCH_ARGS["codex-native"]["approve-for-me"]
    with (
        isolated_local_server(tmp_path / "server") as base_url,
        httpx.Client(base_url=base_url, trust_env=False, timeout=30) as client,
    ):
        agents = client.get("/v1/agents", params={"limit": 1000})
        assert agents.status_code == 200, agents.text
        listed = agents.json()
        listed = listed.get("data", listed) if isinstance(listed, dict) else listed
        agent_id = next(str(a["id"]) for a in listed if a.get("name") == "codex-native-ui")
        created = client.post(
            "/v1/sessions", json={"agent_id": agent_id, "terminal_launch_args": launch_args}
        )
        assert created.status_code in (200, 201), created.text
        session = client.get(f"/v1/sessions/{created.json()['id']}")
        assert session.status_code == 200, session.text
        body = session.json()
        assert body.get("terminal_launch_args") == launch_args
        assert (body.get("labels") or {}).get(_APPROVAL_MODE_LABEL) == "approve-for-me"


def test_a_sandbox_bypass_gets_no_preset_label(tmp_path: Path) -> None:
    launch_args = PERMISSION_LAUNCH_ARGS["codex-native"]["approve-for-me"]
    with (
        isolated_local_server(tmp_path / "server") as base_url,
        httpx.Client(base_url=base_url, trust_env=False, timeout=30) as client,
    ):
        created = create_native_session(
            client,
            base_url,
            harness="codex",
            metadata={
                "terminal_launch_args": launch_args,
                "labels": {"omnigent.codex_native.bypass_sandbox": "1"},
            },
        )
        session = client.get(f"/v1/sessions/{created['session_id']}")
        assert session.status_code == 200, session.text
        labels = session.json().get("labels") or {}
        assert labels.get("omnigent.codex_native.bypass_sandbox") == "1"
        assert _APPROVAL_MODE_LABEL not in labels
