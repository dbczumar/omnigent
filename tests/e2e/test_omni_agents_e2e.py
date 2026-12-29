"""Real-server E2E: agents, the built-in Omni, and one thread per person.

Starts a real ``omnigent`` server subprocess and host daemon, then drives the
``/v1/omni-agents`` API the way the web UI does: list (Omni appears on first
read), create an agent, start chats in its project with the thread label the
composer sets, and read the thread back.
"""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import httpx
import pytest
import yaml

from tests._helpers.host import isolated_host
from tests._helpers.live_server import isolated_local_server
from tests.server.helpers import build_agent_bundle

_THREAD_LABEL = "omni_agent_thread"


@dataclass(frozen=True)
class _Env:
    client: httpx.Client
    host_id: str
    agent_id: str
    workspace: Path


@pytest.fixture(scope="module")
def env(tmp_path_factory: pytest.TempPathFactory) -> Iterator[_Env]:
    root = tmp_path_factory.mktemp("omni_agents_e2e")
    workspace = root / "workspace"
    workspace.mkdir()
    agent_yaml = root / "agent.yaml"
    agent_yaml.write_text(
        yaml.safe_dump(
            {
                "name": "omni-agents-e2e",
                "prompt": "You are a terse assistant.",
                "executor": {"harness": "claude-sdk", "model": "claude-sonnet-4-20250514"},
            }
        ),
        encoding="utf-8",
    )
    with (
        isolated_local_server(root / "server", extra_args=["--agent", str(agent_yaml)]) as url,
        httpx.Client(base_url=url, trust_env=False, timeout=60.0) as client,
        isolated_host(root / "host", url) as host,
    ):
        host.wait_online(client, timeout=45.0, poll_interval=0.2, require_readiness=False)
        resp = client.get("/v1/agents")
        assert resp.status_code == 200, resp.text
        agent_id = next(a["id"] for a in resp.json()["data"] if a["name"] == "omni-agents-e2e")
        yield _Env(client=client, host_id=host.host_id, agent_id=agent_id, workspace=workspace)


def _start_chat(env: _Env, project_id: str, labels: dict[str, str]) -> str:
    resp = env.client.post(
        "/v1/sessions",
        json={
            "agent_id": env.agent_id,
            "host_id": env.host_id,
            "workspace": str(env.workspace),
            "project_id": project_id,
            "labels": labels,
            "initial_items": [],
        },
    )
    assert resp.status_code == 201, resp.text
    return str(resp.json()["id"])


def test_omni_first_then_created_agent_with_one_thread(env: _Env) -> None:
    client = env.client

    listed = client.get("/v1/omni-agents")
    assert listed.status_code == 200, listed.text
    omni = listed.json()["data"][0]
    assert (omni["name"], omni["builtin"], omni["icon"]) == ("Omni", "omni", "starfish")

    created = client.post(
        "/v1/omni-agents",
        json={"name": "Researcher", "description": "digs", "instructions": "Be thorough."},
    )
    assert created.status_code == 200, created.text
    agent = created.json()
    names = [a["name"] for a in client.get("/v1/omni-agents").json()["data"]]
    assert names == ["Omni", "Researcher"]

    # The composer resolves the agent's project by name; the sidebar hides it by the flag.
    projects = {p["name"]: p for p in client.get("/v1/sessions/projects").json()}
    assert projects["Researcher"]["omni_agent_id"] == agent["id"]
    assert projects["Omni"]["omni_agent_id"] == omni["id"]

    thread_url = f"/v1/omni-agents/{agent['id']}/thread"
    assert client.get(thread_url).json()["conversation_id"] is None

    first = _start_chat(env, agent["project_id"], {_THREAD_LABEL: agent["id"]})
    time.sleep(1.1)  # custom-lint: disable=sleep-then-assert -- SQLite created_at is per-second
    second = _start_chat(env, agent["project_id"], {_THREAD_LABEL: agent["id"]})

    thread = client.get(thread_url)
    assert thread.status_code == 200, thread.text
    assert thread.json()["conversation_id"] == first
    # Reading the thread never archives a chat the person has open.
    assert client.get(f"/v1/sessions/{second}").json()["archived"] is False

    # Claiming another chat keeps the existing thread and archives the newcomer.
    third = _start_chat(env, agent["project_id"], {})
    claim = client.put(thread_url, json={"conversation_id": third})
    assert claim.status_code == 200, claim.text
    assert (claim.json()["conversation_id"], claim.json()["claimed"]) == (first, False)
    assert client.get(f"/v1/sessions/{third}").json()["archived"] is True


def test_reset_omni_archives_its_thread(env: _Env) -> None:
    client = env.client
    omni = client.get("/v1/omni-agents/omni").json()
    chat = _start_chat(env, omni["project_id"], {_THREAD_LABEL: omni["id"]})
    assert client.get(f"/v1/omni-agents/{omni['id']}/thread").json()["conversation_id"] == chat

    reset = client.post("/v1/omni-agents/omni/reset")
    assert reset.status_code == 200, reset.text
    assert client.get(f"/v1/omni-agents/{omni['id']}/thread").json()["conversation_id"] is None
    assert client.get(f"/v1/sessions/{chat}").json()["archived"] is True


def test_agent_omni_made_nests_under_it_until_promoted(env: _Env) -> None:
    client = env.client
    omni = client.get("/v1/omni-agents/omni").json()
    made = client.post(
        "/v1/omni-agents",
        json={
            "name": "Deploys",
            "instructions": "Cut a release on Tuesdays.",
            "created_by": omni["id"],
        },
    )
    assert made.status_code == 200, made.text
    deploys = made.json()
    assert deploys["announcement"].endswith("under Omni in your Agents list.")

    def row() -> dict:
        listed = client.get("/v1/omni-agents").json()["data"]
        return next(a for a in listed if a["id"] == deploys["id"])

    assert (row()["parent_id"], row()["is_new"]) == (omni["id"], True)

    # Opening it starts a thread and clears "new"; it stays under Omni.
    thread_url = f"/v1/omni-agents/{deploys['id']}/thread"
    assert client.get(thread_url).json()["conversation_id"] is None
    chat = _start_chat(env, deploys["project_id"], {_THREAD_LABEL: deploys["id"]})
    assert (row()["parent_id"], row()["is_new"]) == (omni["id"], False)

    promoted = client.post(f"/v1/omni-agents/{deploys['id']}/promote")
    assert promoted.status_code == 200, promoted.text
    after = row()
    assert (after["parent_id"], after["promoted"], after["created_by"]) == (None, True, omni["id"])
    # Nothing else changes: same owner, instructions and thread, still hidden from Projects.
    assert (after["owner"], after["instructions"]) == (
        deploys["owner"],
        "Cut a release on Tuesdays.",
    )
    assert client.get(thread_url).json()["conversation_id"] == chat
    assert client.get(f"/v1/sessions/{chat}").json()["archived"] is False
    projects = client.get("/v1/sessions/projects").json()
    flagged = [p for p in projects if p.get("id") == deploys["id"]]
    assert flagged and all(p.get("omni_agent_id") == deploys["id"] for p in flagged)


def test_rename_on_settings_page_reaches_chat_header_and_agents_list(env: _Env) -> None:
    """The Settings page saves through PATCH; the chat header and Agents list read it back.

    The chat header shows the thread's project name from ``/v1/sessions/projects`` and
    the sidebar's Agents list reads ``/v1/omni-agents``; both must show the new name,
    and the person's thread must stay the same chat.
    """
    client = env.client
    created = client.post(
        "/v1/omni-agents", json={"name": "Settings rename e2e", "description": "before"}
    )
    assert created.status_code == 200, created.text
    agent = created.json()
    thread_id = _start_chat(env, agent["project_id"], {_THREAD_LABEL: agent["id"]})
    claimed = client.put(
        f"/v1/omni-agents/{agent['id']}/thread", json={"conversation_id": thread_id}
    )
    assert claimed.status_code == 200, claimed.text

    page = client.get(f"/v1/omni-agents/{agent['id']}")
    assert page.status_code == 200, page.text
    assert page.json()["access"] == "owner"
    assert page.json()["identity"] == page.json()["owner"]

    saved = client.patch(
        f"/v1/omni-agents/{agent['id']}",
        json={"name": "Settings renamed e2e", "description": "after"},
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["name"] == "Settings renamed e2e"

    listed = {a["id"]: a for a in client.get("/v1/omni-agents").json()["data"]}
    assert listed[agent["id"]]["name"] == "Settings renamed e2e"
    assert listed[agent["id"]]["description"] == "after"

    rows = [
        p
        for p in client.get("/v1/sessions/projects").json()
        if p.get("omni_agent_id") == agent["id"]
    ]
    assert [p["name"] for p in rows] == ["Settings renamed e2e"]

    thread = client.get(f"/v1/omni-agents/{agent['id']}/thread")
    assert thread.json()["conversation_id"] == thread_id
    session = client.get(f"/v1/sessions/{thread_id}")
    assert session.status_code == 200, session.text
    assert session.json().get("project_id") == agent["project_id"]


def test_opening_a_chat_keeps_the_persons_time_zone_for_todays_date(env: _Env) -> None:
    """The browser's time zone is kept on the person's thread, so each turn's date is theirs."""
    client = env.client
    created = client.post("/v1/omni-agents", json={"name": "Planner"})
    assert created.status_code == 200, created.text
    agent = created.json()
    chat = _start_chat(env, agent["project_id"], {_THREAD_LABEL: agent["id"]})
    thread_url = f"/v1/omni-agents/{agent['id']}/thread"

    def zone() -> str | None:
        return client.get(f"/v1/sessions/{chat}").json()["labels"].get("omni-timezone")

    assert client.get(thread_url).json()["conversation_id"] == chat
    assert zone() is None
    opened = client.get(thread_url, headers={"X-Omnigent-Timezone": "America/New_York"})
    assert opened.status_code == 200, opened.text
    assert zone() == "America/New_York"
    # An invalid zone never replaces the person's; a new valid one does.
    client.get(thread_url, headers={"X-Omnigent-Timezone": "Not/AZone"})
    assert zone() == "America/New_York"
    client.get(thread_url, headers={"X-Omnigent-Timezone": "Asia/Tokyo"})
    assert zone() == "Asia/Tokyo"


def test_a_new_chat_keeps_the_persons_time_zone_for_its_first_message(env: _Env) -> None:
    """A new chat's first message goes out before any reopen, so its zone is kept at creation."""
    client = env.client
    created = client.post("/v1/omni-agents", json={"name": "Scheduler"})
    assert created.status_code == 200, created.text
    agent = created.json()

    def start(labels: dict[str, str], zone: str) -> str:
        resp = client.post(
            "/v1/sessions",
            headers={"X-Omnigent-Timezone": zone},
            json={
                "agent_id": env.agent_id,
                "host_id": env.host_id,
                "workspace": str(env.workspace),
                "project_id": agent["project_id"],
                "labels": labels,
                "initial_items": [],
            },
        )
        assert resp.status_code == 201, resp.text
        return str(
            client.get(f"/v1/sessions/{resp.json()['id']}").json()["labels"].get("omni-timezone")
        )

    assert start({_THREAD_LABEL: agent["id"]}, "Pacific/Kiritimati") == "Pacific/Kiritimati"
    # An unknown zone is never kept, and a chat that is not an agent's thread keeps none.
    assert start({_THREAD_LABEL: agent["id"]}, "Not/AZone") == "None"
    assert start({}, "Pacific/Kiritimati") == "None"


def test_a_new_chat_from_an_uploaded_agent_keeps_the_persons_time_zone(env: _Env) -> None:
    """A chat started with an unsaved agent is created from its bundle, and keeps the zone too."""
    client = env.client
    created = client.post("/v1/omni-agents", json={"name": "Drafter"})
    assert created.status_code == 200, created.text
    agent = created.json()
    metadata = {
        "host_id": env.host_id,
        "workspace": str(env.workspace),
        "project_id": agent["project_id"],
        "labels": {_THREAD_LABEL: agent["id"]},
    }
    resp = client.post(
        "/v1/sessions",
        headers={"X-Omnigent-Timezone": "Pacific/Kiritimati"},
        data={"metadata": json.dumps(metadata)},
        files={"bundle": ("agent.tar.gz", build_agent_bundle(name="drafter"), "application/gzip")},
    )
    assert resp.status_code == 201, resp.text
    session = client.get(f"/v1/sessions/{resp.json()['session_id']}").json()
    assert session["labels"].get("omni-timezone") == "Pacific/Kiritimati"
