"""A backlog run on a real model counts none in flight, chases done tasks, names the blocker.

A real Omni Agent with Factory on, and a real host daemon. The board is seeded through the
factory tool gateway, as the scripted backlog test does: two tasks marked done with no pull
request, and one held on an open needs-human question. An automation aimed at the agent, with
the backlog prompt, is fired with Run now. The run's board reads and the tasks' events are
asserted; the reply text is checked loosely.

Skips without ``--llm-api-key``, the way the other real-model tests do.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml

from omnigent.factory.stages import DONE
from omnigent.factory.stall import NEEDS_HUMAN_LABEL
from tests._helpers.host import isolated_host
from tests._helpers.live_server import isolated_local_server
from tests._helpers.polling import poll_until
from tests.e2e.conftest import lookup_agent_id, upload_agent
from tests.e2e.test_omni_agent_mandate_history_e2e import Server, _session_in
from tests.e2e.test_omni_agent_roles_e2e import _tool

_OMNI_AGENT_BLOCK = {
    "v": 1,
    "description": "Backlog test agent",
    "instructions": "",
    "builtin": None,
    "identity": None,
}
# Far enough off that the schedule never comes due; Run now fires the automation.
_NEVER_DUE_RULE = "FREQ=YEARLY;BYMONTH=2;BYMONTHDAY=29;BYHOUR=0;BYMINUTE=0"
_BACKLOG_PROMPT = (
    "Keep the polish backlog moving.\n"
    "1. Read the board's open tasks and count how many are in flight.\n"
    "2. If fewer than 3 are in flight, start more.\n"
    "3. Note any item stuck or waiting on a person in one line each."
)
_DONE_TITLES = ("Polish the empty state", "Fix tooltip wrap")
_HELD_TITLE = "Attribution wording"
_HELD_KEYWORD = "attribution"
_UNFINISHED = {"pending", "scheduled", "starting", "running", "queued"}
_BOARD_READS = ("ticket_summary", "ticket_list")
# A stage change is an "updated" event; a close with a comment is a "comment" event.
_CHASE_KINDS = {"comment", "updated"}


@dataclass(frozen=True)
class _Seeded:
    done_ids: tuple[str, ...]
    held_id: str


def _ok(response: httpx.Response) -> Any:
    assert response.status_code in (200, 201), (response.request.url, response.text)
    return response.json()


def _flat(item: dict[str, Any]) -> dict[str, Any]:
    """Session items may nest their fields under ``data``; lift them to the top."""
    data = item.get("data")
    return {**item, **data} if isinstance(data, dict) else item


def _session_items(client: httpx.Client, session_id: str) -> list[dict[str, Any]]:
    page = _ok(
        client.get(f"/v1/sessions/{session_id}/items", params={"order": "asc", "limit": 1000})
    )
    return [_flat(item) for item in page.get("data", [])]


def _board_reads(items: list[dict[str, Any]]) -> list[tuple[str, Any]]:
    """Each board read the run made, in order, with its parsed tool output."""
    names = {
        item["call_id"]: item["name"]
        for item in items
        if item.get("type") == "function_call" and item.get("name") in _BOARD_READS
    }
    return [
        (names[item["call_id"]], json.loads(item["output"]))
        for item in items
        if item.get("type") == "function_call_output" and item.get("call_id") in names
    ]


def _assistant_text(items: list[dict[str, Any]]) -> str:
    parts = []
    for item in items:
        if item.get("type") != "message" or item.get("role") != "assistant":
            continue
        for block in item.get("content") or []:
            if isinstance(block, dict) and block.get("text"):
                parts.append(block["text"])
    return "\n".join(parts)


def _events(client: httpx.Client, omni_id: str, ticket_id: str) -> list[dict[str, Any]]:
    return _ok(client.get(f"/v1/projects/{omni_id}/tickets/{ticket_id}/events"))["data"]


def _runs(client: httpx.Client, task_id: str) -> list[dict[str, Any]]:
    return _ok(client.get(f"/v1/scheduled-tasks/{task_id}/runs", params={"limit": 50}))["runs"]


def _settled_run(client: httpx.Client, task_id: str) -> dict[str, Any]:
    settled: list[dict[str, Any]] = []

    def done() -> bool:
        settled[:] = [run for run in _runs(client, task_id) if run["status"] not in _UNFINISHED]
        return bool(settled)

    poll_until(done, timeout_s=600, interval_s=2.0)
    return settled[0]


def _write_agent(tmp_path: Path) -> Path:
    """A plain openai-agents agent; the board tools come from the factory gateway."""
    agent_dir = tmp_path / "backlog-agent"
    agent_dir.mkdir()
    (agent_dir / "backlog-agent.yaml").write_text(
        yaml.safe_dump(
            {
                "name": "backlog-agent",
                "prompt": "You keep an Omni Agent's board moving through its factory tools.",
                "executor": {"harness": "openai-agents", "model": "gpt-5.4"},
            }
        ),
        encoding="utf-8",
    )
    return agent_dir


def _seed_board(server: Server, omni_id: str) -> _Seeded:
    """Two tasks marked done with no pull request, and one held on a needs-human question."""
    session = _session_in(server, omni_id)
    done_ids = tuple(
        json.loads(_tool(server, session, "omni_task_record", title=title))["id"]
        for title in _DONE_TITLES
    )
    held_id = json.loads(_tool(server, session, "omni_task_record", title=_HELD_TITLE))["id"]
    summary = json.loads(_tool(server, session, "ticket_summary"))
    done_stage = next(row["id"] for row in summary["stages"] if row["outcome"] == DONE)
    for ticket_id in done_ids:
        _tool(server, session, "ticket_update", ticket_id=ticket_id, stage_id=done_stage)
    _tool(
        server,
        session,
        "ticket_update",
        ticket_id=held_id,
        add_labels=[{"key": NEEDS_HUMAN_LABEL, "value": ""}],
    )
    return _Seeded(done_ids=done_ids, held_id=held_id)


def _create_automation(
    client: httpx.Client, *, agent_id: str, host_id: str, workspace: Path, omni_id: str
) -> str:
    created = _ok(
        client.post(
            "/v1/scheduled-tasks",
            json={
                "name": "Polish backlog",
                "prompt": _BACKLOG_PROMPT,
                "rrule": _NEVER_DUE_RULE,
                "agent_id": agent_id,
                "host_id": host_id,
                "workspace": str(workspace),
                "session_mode": "new",
                "omni_agent_id": omni_id,
                "overlap_mode": "allow",
            },
        )
    )
    assert created["omni_agent_id"] == omni_id, created
    return str(created["id"])


@pytest.mark.timeout(1200)
def test_backlog_run_counts_none_in_flight_chases_done_tasks_and_names_the_blocker_once(
    request: pytest.FixtureRequest,
    tmp_path: Path,
    using_mock_llm: bool,
    llm_api_key: str,
) -> None:
    if using_mock_llm:
        pytest.skip("requires real LLM (the run must choose the board tools)")
    if request.config.getoption("--profile"):
        # The profile's gateway base URL is not resolvable from this file yet.
        pytest.skip("profile routing is not wired into this test; pass --llm-api-key with a key")

    with (
        isolated_local_server(
            tmp_path / "server",
            env={"OMNIGENT_FEATURES": "factory", "OPENAI_API_KEY": llm_api_key},
        ) as base_url,
        httpx.Client(base_url=base_url, timeout=60.0, trust_env=False) as client,
        isolated_host(
            tmp_path / "host",
            base_url,
            env={"OPENAI_API_KEY": llm_api_key, "OPENAI_BASE_URL": None},
            ready=lambda host: host.wait_online(client, timeout=90),
        ) as host,
    ):
        agent_id = lookup_agent_id(client, upload_agent(client, _write_agent(tmp_path)))
        workspace = tmp_path / "workspace"
        workspace.mkdir()
        omni_id = _ok(
            client.post(
                "/v1/projects",
                json={
                    "name": "Omni backlog agent",
                    "factory_enabled": True,
                    "config": {
                        "host_id": host.host_id,
                        "workspace": str(workspace),
                        "omni_agent": _OMNI_AGENT_BLOCK,
                    },
                },
            )
        )["id"]
        _ok(client.put(f"/v1/projects/{omni_id}/factory", json={"enabled": True}))

        server = Server(base_url, f"sqlite:///{tmp_path / 'server' / 'chat.db'}")
        try:
            seeded = _seed_board(server, omni_id)
        finally:
            server.http.close()
        baseline = {tid: len(_events(client, omni_id, tid)) for tid in seeded.done_ids}

        task_id = _create_automation(
            client, agent_id=agent_id, host_id=host.host_id, workspace=workspace, omni_id=omni_id
        )
        fired = client.post(f"/v1/scheduled-tasks/{task_id}/run")
        assert fired.status_code == 202, fired.text
        run = _settled_run(client, task_id)
        assert run["status"] == "succeeded", run

        session_id = run["conversation_id"]
        assert session_id is not None, run
        assert _ok(client.get(f"/v1/sessions/{session_id}"))["project_id"] == omni_id
        items = _session_items(client, session_id)

        # (a) the run's first board read counts nothing in flight.
        reads = _board_reads(items)
        assert reads, "the run never read the board"
        read_name, first = reads[0]
        if read_name == "ticket_summary":
            assert first["in_flight"]["count"] == 0, first
        else:
            assert not [row for row in first.get("data", []) if row.get("work") == "running"]

        # (b) each done task without a pull request got a comment or a stage change.
        for tid in seeded.done_ids:
            new = _events(client, omni_id, tid)[baseline[tid] :]
            assert any(event["kind"] in _CHASE_KINDS for event in new), (tid, new)

        # (c) the held task is named, and not over and over. Loose: the wording varies.
        text = _assistant_text(items).lower()
        assert _HELD_KEYWORD in text, text
        assert text.count(_HELD_KEYWORD) <= 2, text
