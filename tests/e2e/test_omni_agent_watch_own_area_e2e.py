"""E2E: a new event in a watched source becomes a task on the agent that watches it.

An incident agent's PagerDuty watch is an automation aimed at the agent's own project. When
a new incident matches it, the run files that incident as a task on the agent's board, and
the scripted check runs as the agent with the real server and runner. The run is fired by
Run now, as the other automation e2e tests do, since a watch only polls its source every
few minutes. The window allows for the host session to start and its servers to connect.

Run in CI only; it collects locally with ``pytest --collect-only``.
"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest

from tests._helpers.polling import poll_until
from tests.e2e.conftest import configure_mock_llm
from tests.e2e.test_omni_agent_automation_outcomes_e2e import (
    _agent_setup,
    _ok,
    _run_now,
    _with_server_and_host,
)

_SERVICE = "Checkout"
_INCIDENT = "Checkout latency above 2s"
_MATCHING_CHECK = f"One new incident matches.\nMATCH: PagerDuty P1A2B3C {_INCIDENT}"
_HANDLED = (
    "Looked into it.\n"
    f"TASK: Investigate: {_INCIDENT}\n"
    "PRIORITY: high\n"
    "Latency rose after the last rollout; the rollback is still open."
)
#: How long a run has to start, connect and file its task, as the other trigger e2e tests allow.
_TASK_WITHIN_S = 600.0


def _create_pagerduty_watch(
    client: httpx.Client,
    *,
    marker: str,
    agent_id: str,
    host_id: str,
    workspace: Path,
    omni_agent_id: str,
) -> str:
    created = _ok(
        client.post(
            "/v1/scheduled-tasks",
            json={
                "name": f"Incidents {marker}",
                "agent_id": agent_id,
                "host_id": host_id,
                "workspace": str(workspace),
                "omni_agent_id": omni_agent_id,
                "trigger_template": {
                    "source": "pagerduty",
                    "event": "triggered",
                    "scope": _SERVICE,
                    "scope_operator": "contains",
                    # The marker routes this automation's prompts to its scripted replies.
                    "instructions": f"automation run {marker}: investigate the incident.",
                },
            },
        )
    )
    assert created["omni_agent_id"] == omni_agent_id, created
    assert "This automation watches PagerDuty" in created["prompt"], created["prompt"][:300]
    return str(created["id"])


def _open_tasks(client: httpx.Client, omni_agent_id: str) -> list[dict[str, Any]]:
    return _ok(client.get(f"/v1/projects/{omni_agent_id}/tickets", params={"limit": 50}))["data"]


@pytest.mark.timeout(900)
def test_a_new_incident_in_a_watched_service_becomes_a_task_on_the_agent(
    tmp_path: Path, mock_llm_server_url: str
) -> None:
    def body(client: httpx.Client, host_id: str, tmp: Path, mock_llm_url: str) -> None:
        agent_id, workspace, omni_agent_id, _ = _agent_setup(client, host_id, tmp, mock_llm_url)
        marker = f"pagerduty-{uuid.uuid4().hex[:10]}"
        task_id = _create_pagerduty_watch(
            client,
            marker=marker,
            agent_id=agent_id,
            host_id=host_id,
            workspace=workspace,
            omni_agent_id=omni_agent_id,
        )
        configure_mock_llm(
            mock_llm_url, [{"text": _MATCHING_CHECK}, {"text": _HANDLED}], match=marker
        )

        _run_now(client, task_id)

        def filed() -> bool:
            return any(
                task["title"] == f"Investigate: {_INCIDENT}"
                for task in _open_tasks(client, omni_agent_id)
            )

        poll_until(filed, timeout_s=_TASK_WITHIN_S, interval_s=2.0)
        # The incident's own run is the one that filed the task, on the agent's board.
        tasks = _open_tasks(client, omni_agent_id)
        assert [task["title"] for task in tasks] == [f"Investigate: {_INCIDENT}"], tasks

    _with_server_and_host(tmp_path, mock_llm_server_url, body)
