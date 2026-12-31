"""E2E: a sweep files a task for each item it lists, even when its cost budget stops it.

A real server, a real host daemon and the mock LLM behind them; no real source is read. A
watch aimed at an Omni Agent finishes a run, so the agent's board gets its sweep. The sweep
is fired with Run now and replies the way a person with GitHub and a calendar connected
would see it: two review requests and one invite waiting on a reply. Each item becomes a
task on the board before its own run starts. A sweep whose reply says it hit its cost budget
is recorded as failed, its outcome saying what it filed, and its items still get tasks.

Run::

    uv run --no-sync pytest tests/e2e/test_omni_agent_sweep_files_first_e2e.py -v
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from omnigent.omni_agents.sweep import sweep_task_id
from tests._helpers.host import isolated_host
from tests._helpers.live_server import isolated_local_server
from tests._helpers.polling import poll_until
from tests.e2e.conftest import configure_mock_llm, lookup_agent_id, reset_mock_llm, upload_agent

_UNFINISHED = {"pending", "scheduled", "starting", "running", "queued"}
_OMNI_AGENT_BLOCK = {
    "v": 1,
    "description": "Test agent",
    "instructions": "",
    "builtin": None,
    "identity": None,
}
# Far enough off that the schedule never comes due during the test; Run now fires each one.
_NEVER_DUE_RULE = "FREQ=YEARLY;BYMONTH=2;BYMONTHDAY=29;BYHOUR=0;BYMINUTE=0"
# Only the sweep's brief carries this, so its run and the item runs in its session draw
# from the sweep's queue.
_SWEEP_MARKER = "This is your sweep of every source your owner connected"
_REVIEW_ONE = "https://github.com/example-org/widgets/pull/4417 review requested: Fix the retry"
_REVIEW_TWO = "https://github.com/example-org/widgets/pull/4420 review requested: Add metrics"
_INVITE = "Uploader design review invite on Friday, waiting on your reply"
_LISTED = f"MATCH: {_REVIEW_ONE}\nMATCH: {_REVIEW_TWO}\nMATCH: {_INVITE}"
# What the cost-budget policy has the agent relay once a run's spend reaches its cap.
_BUDGET_LINE = (
    "You've hit the $1.00 cost budget. High-cost models (opus) are blocked over budget — "
    "switch to a cheaper model to continue."
)
_ITEM_REPLIES = [{"text": "OUTCOME: Read it; nothing more to add."}] * 3


def _write_agent(tmp_path: Path) -> Path:
    """A plain openai-agents agent; the mock LLM answers for it."""
    agent_dir = tmp_path / "omni-agent"
    agent_dir.mkdir()
    (agent_dir / "omni-agent.yaml").write_text(
        "name: omni-agent\n"
        "executor:\n"
        "  harness: openai-agents\n"
        "  model: gpt-4o\n"
        "prompt: You are a terse test assistant.\n"
    )
    return agent_dir


def _ok(response: httpx.Response) -> Any:
    assert response.status_code in (200, 201), (response.request.url, response.text)
    return response.json()


def _run_now(client: httpx.Client, task_id: str) -> None:
    response = client.post(f"/v1/scheduled-tasks/{task_id}/run")
    assert response.status_code == 202, (response.request.url, response.text)


def _runs(client: httpx.Client, task_id: str) -> list[dict[str, Any]]:
    return _ok(client.get(f"/v1/scheduled-tasks/{task_id}/runs", params={"limit": 50}))["runs"]


def _board(client: httpx.Client, agent_id: str) -> list[dict[str, Any]]:
    return _ok(client.get(f"/v1/projects/{agent_id}/tickets", params={"limit": 50}))["data"]


def _with_server_and_host(
    tmp_path: Path, mock_llm_server_url: str, body: Callable[[httpx.Client, str, Path, str], None]
) -> None:
    with (
        isolated_local_server(
            tmp_path / "server", env={"OMNIGENT_FEATURES": "factory"}
        ) as base_url,
        httpx.Client(base_url=base_url, timeout=60.0, trust_env=False) as http_client,
    ):
        with isolated_host(
            tmp_path / "host",
            base_url,
            env={"OPENAI_BASE_URL": f"{mock_llm_server_url}/v1", "OPENAI_API_KEY": "mock-key"},
            ready=lambda host: host.wait_online(http_client, timeout=90),
        ) as host:
            body(http_client, host.host_id, tmp_path, mock_llm_server_url)


def _board_with_sweep(
    http_client: httpx.Client, host_id: str, tmp_path: Path, mock_llm_url: str
) -> tuple[str, str]:
    """An Omni Agent whose watch has finished a run, so its board has its sweep: both ids."""
    agent_id = lookup_agent_id(http_client, upload_agent(http_client, _write_agent(tmp_path)))
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    reset_mock_llm(mock_llm_url)
    suffix = uuid.uuid4().hex[:8]
    project = _ok(
        http_client.post(
            "/v1/projects",
            json={
                "name": f"Omni agent {suffix}",
                "factory_enabled": True,
                "config": {
                    "host_id": host_id,
                    "workspace": str(workspace),
                    "omni_agent": _OMNI_AGENT_BLOCK,
                },
            },
        )
    )
    omni_agent_id = project["id"]
    _ok(http_client.put(f"/v1/projects/{omni_agent_id}/factory", json={"enabled": True}))

    marker = f"watch-{uuid.uuid4().hex[:10]}"
    watch = _ok(
        http_client.post(
            "/v1/scheduled-tasks",
            json={
                "name": f"Review watch {suffix}",
                "prompt": f"automation run {marker}: any reviews waiting on me?",
                "rrule": _NEVER_DUE_RULE,
                "agent_id": agent_id,
                "host_id": host_id,
                "workspace": str(workspace),
                "session_mode": "new",
                "omni_agent_id": omni_agent_id,
                "overlap_mode": "allow",
            },
        )
    )["id"]
    configure_mock_llm(mock_llm_url, [{"text": "OUTCOME: Nothing new."}], match=marker)
    _run_now(http_client, watch)
    sweep_id = sweep_task_id(omni_agent_id)

    def swept() -> bool:
        response = http_client.get(f"/v1/scheduled-tasks/{sweep_id}")
        return response.status_code == 200

    poll_until(swept, timeout_s=300, interval_s=2.0)
    sweep = _ok(http_client.get(f"/v1/scheduled-tasks/{sweep_id}"))
    assert sweep["max_cost_usd"] == 1.0, sweep
    # Its 15-minute schedule would otherwise fire mid-test and take a scripted reply.
    _ok(http_client.patch(f"/v1/scheduled-tasks/{sweep_id}", json={"rrule": "FREQ=YEARLY"}))
    return omni_agent_id, sweep_id


def _sweep_run(http_client: httpx.Client, sweep_id: str) -> dict[str, Any]:
    """The sweep's own run (the oldest) once it has an outcome and its three items have run."""
    runs: list[dict[str, Any]] = []

    def recorded() -> bool:
        runs[:] = _runs(http_client, sweep_id)
        return len(runs) == 4 and all(
            run["status"] not in _UNFINISHED and run.get("agent_outcome") for run in runs
        )

    poll_until(recorded, timeout_s=600, interval_s=2.0)
    return runs[-1]  # newest first


def _assert_three_linked_tasks(http_client: httpx.Client, agent_id: str) -> None:
    board = _board(http_client, agent_id)
    assert sorted(ticket["title"] for ticket in board) == sorted(
        [_REVIEW_ONE, _REVIEW_TWO, _INVITE]
    ), board
    links = {
        label["value"]
        for ticket in board
        for label in ticket["labels"]
        if label["key"] == "source_link"
    }
    assert links == {
        "https://github.com/example-org/widgets/pull/4417",
        "https://github.com/example-org/widgets/pull/4420",
    }, board


def _files_each_item(
    http_client: httpx.Client, host_id: str, tmp_path: Path, mock_llm_url: str
) -> None:
    agent_id, sweep_id = _board_with_sweep(http_client, host_id, tmp_path, mock_llm_url)
    configure_mock_llm(
        mock_llm_url,
        [{"text": f"Three new items.\n{_LISTED}"}, *_ITEM_REPLIES],
        match=_SWEEP_MARKER,
    )
    _run_now(http_client, sweep_id)
    run = _sweep_run(http_client, sweep_id)
    assert run["status"] == "succeeded", run
    assert run["agent_outcome"] == "Found 3 items and filed a task for each; each runs on its own."
    _assert_three_linked_tasks(http_client, agent_id)


def _budget_stop_still_files(
    http_client: httpx.Client, host_id: str, tmp_path: Path, mock_llm_url: str
) -> None:
    agent_id, sweep_id = _board_with_sweep(http_client, host_id, tmp_path, mock_llm_url)
    configure_mock_llm(
        mock_llm_url, [{"text": f"{_LISTED}\n{_BUDGET_LINE}"}, *_ITEM_REPLIES], match=_SWEEP_MARKER
    )
    _run_now(http_client, sweep_id)
    run = _sweep_run(http_client, sweep_id)
    outcome = (
        "Stopped at its $1.00 cost budget. "
        "Found 3 items and filed a task for each; each runs on its own."
    )
    assert run["status"] == "failed", run
    assert run["error_code"] == "cost_budget_reached", run
    assert run["agent_outcome"] == outcome, run
    _assert_three_linked_tasks(http_client, agent_id)


def _under_budget_reply_files_both(
    http_client: httpx.Client, host_id: str, tmp_path: Path, mock_llm_url: str
) -> None:
    """A sweep under its budget that ends on two dash-summarised MATCH lines and no outcome
    line, with item runs that never report a task, still leaves both on the board."""
    agent_id, sweep_id = _board_with_sweep(http_client, host_id, tmp_path, mock_llm_url)
    reply = (
        "Checked GitHub and the calendar. Two pull requests wait on your review.\n"
        "MATCH: https://github.com/example-org/widgets/pull/4417 — Fix the retry backoff\n"
        "MATCH: https://github.com/example-org/widgets/pull/4420 — Add upload metrics"
    )
    item_reply = {"text": "Read the diff; it's a small change to the backoff."}
    configure_mock_llm(
        mock_llm_url, [{"text": reply}, item_reply, item_reply], match=_SWEEP_MARKER
    )
    _run_now(http_client, sweep_id)
    sweep_run: list[dict[str, Any]] = []

    def recorded() -> bool:
        runs = [run for run in _runs(http_client, sweep_id) if run.get("agent_outcome")]
        sweep_run[:] = [run for run in runs if run["agent_outcome"].startswith("Found")]
        return bool(sweep_run)

    poll_until(recorded, timeout_s=600, interval_s=2.0)
    (run,) = sweep_run
    assert run["status"] == "succeeded", run
    assert run["agent_outcome"] == "Found 2 items and filed a task for each; each runs on its own."
    board = _board(http_client, agent_id)
    links = {
        label["value"]
        for ticket in board
        for label in ticket["labels"]
        if label["key"] == "source_link"
    }
    assert links == {
        "https://github.com/example-org/widgets/pull/4417",
        "https://github.com/example-org/widgets/pull/4420",
    }, board
    assert len(board) == 2, board


@pytest.mark.timeout(900)
def test_one_sweep_run_files_a_task_for_each_review_and_invite(
    tmp_path: Path, mock_llm_server_url: str
) -> None:
    _with_server_and_host(tmp_path, mock_llm_server_url, _files_each_item)


@pytest.mark.timeout(900)
def test_a_sweep_its_budget_stopped_is_not_succeeded_and_still_files_its_items(
    tmp_path: Path, mock_llm_server_url: str
) -> None:
    _with_server_and_host(tmp_path, mock_llm_server_url, _budget_stop_still_files)


@pytest.mark.timeout(900)
def test_a_sweep_under_budget_files_each_dash_summarised_match(
    tmp_path: Path, mock_llm_server_url: str
) -> None:
    _with_server_and_host(tmp_path, mock_llm_server_url, _under_budget_reply_files_both)
