"""E2E: each created agent's chats run in a folder of its own on the host.

Claude Code reads rules and skills from the folder a chat runs in, so agents whose
chats all ran in the person's last folder shared whatever one of them wrote there.
This boots a real ``omnigent server`` with Factory on and a real host daemon, creates
two agents one after the other, and starts a chat with each on the host without
naming a folder, as an agent's chat does. Each chat must land in its own folder,
made on the host, so a rule written in the first agent's folder can't reach the
second agent's chat.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml

from tests._helpers.host import isolated_host
from tests._helpers.live_server import isolated_local_server

pytestmark = [pytest.mark.skipif(sys.platform == "win32", reason="POSIX paths")]


def _agent_yaml(path: Path) -> Path:
    path.write_text(
        yaml.safe_dump(
            {
                "name": "folder-agent",
                "prompt": "You are a terse test assistant.",
                "executor": {
                    "harness": "openai-agents",
                    "model": "folder-model",
                    "profile": "",
                    "auth": {
                        "type": "api_key",
                        "api_key": "unused-key",
                        "base_url": "http://127.0.0.1:9/v1",
                    },
                },
            }
        )
    )
    return path


def _ok(response: httpx.Response) -> Any:
    assert response.status_code in (200, 201), (response.request.url, response.text)
    return response.json()


def _claude_rules_above(folder: Path, home: Path) -> list[Path]:
    """The CLAUDE.md files Claude Code would load for a chat in *folder*, up to *home*."""
    found = []
    for directory in [folder, *folder.parents]:
        if (directory / "CLAUDE.md").exists():
            found.append(directory / "CLAUDE.md")
        if directory == home:
            break
    return found


def test_two_new_agents_each_chat_in_their_own_folder(tmp_path: Path) -> None:
    agent = _agent_yaml(tmp_path / "agent.yaml")
    with (
        isolated_local_server(
            tmp_path / "server",
            env={"OMNIGENT_FEATURES": "factory"},
            extra_args=["--agent", str(agent)],
        ) as base_url,
        isolated_host(tmp_path / "host", base_url) as host,
        httpx.Client(base_url=base_url, timeout=60, trust_env=False) as client,
    ):
        host.wait_online(client, timeout=180)
        agent_id = next(
            row["id"]
            for row in _ok(client.get("/v1/agents"))["data"]
            if row["name"] == "folder-agent"
        )

        def chat_with(name: str) -> tuple[dict[str, Any], Path]:
            made = _ok(client.post("/v1/omni-agents", json={"name": name}))
            config = _ok(client.get(f"/v1/projects/{made['id']}"))["config"]
            assert config["workspace"].startswith("~/omni-agents/")
            session = _ok(
                client.post(
                    "/v1/sessions",
                    json={"agent_id": agent_id, "project_id": made["id"], "host_id": host.host_id},
                )
            )
            folder = Path(session["workspace"])
            assert folder == host.home.resolve() / config["workspace"].removeprefix("~/")
            assert folder.is_dir()
            return made, folder

        triage, triage_folder = chat_with("On-call triage")
        # What the first agent's chat writes as its standing rules.
        (triage_folder / "CLAUDE.md").write_text("# alert-triage\nPage the on-call first.\n")
        notes, notes_folder = chat_with("Release notes")

        assert triage_folder != notes_folder
        assert triage_folder.parent == notes_folder.parent
        assert _claude_rules_above(notes_folder, host.home.resolve()) == []

        # A second chat with the first agent comes back to its folder and its rules.
        again = _ok(
            client.post(
                "/v1/sessions",
                json={"agent_id": agent_id, "project_id": triage["id"], "host_id": host.host_id},
            )
        )
        assert Path(again["workspace"]) == triage_folder
        # A folder the person picks still wins.
        picked = tmp_path / "picked"
        picked.mkdir()
        chosen = _ok(
            client.post(
                "/v1/sessions",
                json={
                    "agent_id": agent_id,
                    "project_id": notes["id"],
                    "host_id": host.host_id,
                    "workspace": str(picked),
                },
            )
        )
        assert Path(chosen["workspace"]) == picked.resolve()


def _claude_memory_folder(home: Path, folder: Path) -> Path:
    """Where Claude Code keeps its auto-memory for chats in *folder*."""
    return home / ".claude" / "projects" / str(folder).replace("/", "-") / "memory"


def test_an_agent_chat_sent_to_the_host_home_runs_in_the_agents_folder(tmp_path: Path) -> None:
    agent = _agent_yaml(tmp_path / "agent.yaml")
    with (
        isolated_local_server(
            tmp_path / "server",
            env={"OMNIGENT_FEATURES": "factory"},
            extra_args=["--agent", str(agent)],
        ) as base_url,
        isolated_host(tmp_path / "host", base_url) as host,
        httpx.Client(base_url=base_url, timeout=60, trust_env=False) as client,
    ):
        host.wait_online(client, timeout=180)
        home = host.home.resolve()
        agent_id = next(
            row["id"]
            for row in _ok(client.get("/v1/agents"))["data"]
            if row["name"] == "folder-agent"
        )

        def chat_in_home(project_id: str) -> Path:
            session = _ok(
                client.post(
                    "/v1/sessions",
                    json={
                        "agent_id": agent_id,
                        "project_id": project_id,
                        "host_id": host.host_id,
                        "workspace": str(home),
                    },
                )
            )
            return Path(session["workspace"])

        triage = _ok(client.post("/v1/omni-agents", json={"name": "On-call triage"}))
        triage_folder = chat_in_home(triage["id"])
        assert (
            triage_folder
            == home
            / "omni-agents"
            / Path(_ok(client.get(f"/v1/projects/{triage['id']}"))["config"]["workspace"]).name
        )
        assert triage_folder.is_dir()
        # What the first agent's harness keeps for its folder: rules and auto-memory.
        (triage_folder / "CLAUDE.md").write_text("# alert-triage\nPage the on-call first.\n")
        memory = _claude_memory_folder(home, triage_folder)
        memory.mkdir(parents=True)
        (memory / "MEMORY.md").write_text("I triage on-call alerts.\n")

        reading = _ok(client.post("/v1/omni-agents", json={"name": "Reading list"}))
        reading_folder = chat_in_home(reading["id"])
        assert reading_folder.parent == home / "omni-agents"
        assert reading_folder != triage_folder
        assert _claude_rules_above(reading_folder, home) == []
        assert not _claude_memory_folder(home, reading_folder).exists()

        # Only agents are moved: an ordinary project's chat may still run in the home.
        plain = _ok(client.post("/v1/projects", json={"name": "Plain project"}))
        assert chat_in_home(plain["id"]) == home
