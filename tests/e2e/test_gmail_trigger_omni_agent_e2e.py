"""E2E: a Gmail trigger automation aimed at an Omni Agent.

A real server, a real host daemon and the mock LLM behind them. The automation is made the way
an agent makes one from chat: ``POST /v1/scheduled-tasks`` with a Gmail ``trigger_template`` and
the agent as ``omni_agent_id``, so the server writes the Gmail check prompt. The mock LLM stands in
for the Gmail source: each check's reply says what the search found. A check that finds a
matching email lists it on a ``MATCH:`` line and that email gets one run of its own as the agent;
a check whose email doesn't match lists nothing and starts nothing.

Run::

    uv run --no-sync pytest tests/e2e/test_gmail_trigger_omni_agent_e2e.py -v
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest

from tests._helpers.polling import poll_until
from tests.e2e.conftest import configure_mock_llm
from tests.e2e.test_omni_agent_automation_outcomes_e2e import (
    _UNFINISHED,
    _agent_setup,
    _items_mentioning,
    _ok,
    _run_now,
    _runs,
    _with_server_and_host,
)

_SUBJECT = "Invoice 4417 is overdue"
_MESSAGE_ID = "18f0a1b2c3d4e5f6"
_MATCHING_CHECK = f"One new email matches.\nMATCH: Gmail {_MESSAGE_ID} {_SUBJECT}"
_HANDLED = "Drafted a reply.\nOUTCOME: Drafted a reply about the overdue invoice."
_NOT_MATCHING_CHECK = "One new email, from someone else.\nOUTCOME: No new email matched."


def _create_gmail_trigger(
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
                "name": f"Billing email {marker}",
                "agent_id": agent_id,
                "host_id": host_id,
                "workspace": str(workspace),
                "omni_agent_id": omni_agent_id,
                "trigger_template": {
                    "source": "gmail",
                    "event": "received",
                    "scope": "INBOX",
                    "scope_operator": "in",
                    "conditions": [
                        {"field": "from", "operator": "contains", "value": "billing@example.com"}
                    ],
                    # The marker routes this automation's prompts to its scripted replies.
                    "instructions": f"automation run {marker}: check the invoice.",
                },
            },
        )
    )
    assert created["omni_agent_id"] == omni_agent_id, created
    assert "This automation watches Gmail" in created["prompt"], created["prompt"][:300]
    return str(created["id"])


def _settled(client: httpx.Client, task_id: str, count: int) -> list[dict[str, Any]]:
    """The automation's runs once *count* of them have settled with a recorded outcome."""
    runs: list[dict[str, Any]] = []

    def recorded() -> bool:
        runs[:] = _runs(client, task_id)
        return len(runs) >= count and all(
            run["status"] not in _UNFINISHED and run.get("agent_outcome") for run in runs
        )

    poll_until(recorded, timeout_s=600, interval_s=2.0)
    return runs


@pytest.mark.timeout(900)
def test_a_matching_email_starts_one_run_as_the_agent(
    tmp_path: Path, mock_llm_server_url: str
) -> None:
    def body(client: httpx.Client, host_id: str, tmp: Path, mock_llm_url: str) -> None:
        agent_id, workspace, omni_agent_id, _ = _agent_setup(client, host_id, tmp, mock_llm_url)
        marker = f"gmail-{uuid.uuid4().hex[:10]}"
        task_id = _create_gmail_trigger(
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
        runs = _settled(client, task_id, 2)
        assert len(runs) == 2, runs
        by_outcome = {run["agent_outcome"]: run for run in runs}
        check = by_outcome["Found 1 item; it runs on its own."]
        # The item was finished in one line, so it leaves its own task, already Done.
        (handled,) = [run for run in runs if run["id"] != check["id"]]
        assert handled["agent_outcome"].startswith("Made a task: "), handled
        assert handled["agent_ticket"] is not None, handled

        # The check ran as the agent with the Gmail search, and the email's run was told to
        # handle only that email, named by its ID and subject.
        session = _ok(client.get(f"/v1/sessions/{check['conversation_id']}"))
        assert session["project_id"] == omni_agent_id, session
        assert _items_mentioning(client, check["conversation_id"], "users.messages.list")
        item_prompts = [
            json.dumps(item)
            for item in _items_mentioning(
                client, check["conversation_id"], "this run handles only this one"
            )
            if item.get("type") == "message"
        ]
        assert len(item_prompts) == 1, item_prompts
        assert f"Gmail {_MESSAGE_ID} {_SUBJECT}" in item_prompts[0], item_prompts[0]
        # Run lines carry the ID and subject the check listed, and nothing else of the email.
        assert all("billing@example.com" not in json.dumps(run) for run in runs), runs

    _with_server_and_host(tmp_path, mock_llm_server_url, body)


@pytest.mark.timeout(900)
def test_an_email_that_does_not_match_starts_nothing(
    tmp_path: Path, mock_llm_server_url: str
) -> None:
    def body(client: httpx.Client, host_id: str, tmp: Path, mock_llm_url: str) -> None:
        agent_id, workspace, omni_agent_id, _ = _agent_setup(client, host_id, tmp, mock_llm_url)
        marker = f"gmail-{uuid.uuid4().hex[:10]}"
        task_id = _create_gmail_trigger(
            client,
            marker=marker,
            agent_id=agent_id,
            host_id=host_id,
            workspace=workspace,
            omni_agent_id=omni_agent_id,
        )
        configure_mock_llm(mock_llm_url, [{"text": _NOT_MATCHING_CHECK}], match=marker)

        _run_now(client, task_id)
        runs = _settled(client, task_id, 1)
        assert [run["agent_outcome"] for run in runs] == ["No new email matched. No task"], runs
        assert runs[0]["agent_ticket"] is None, runs
        tickets = _ok(client.get(f"/v1/projects/{omni_agent_id}/tickets", params={"limit": 50}))
        assert tickets["data"] == [], tickets
        assert (
            _items_mentioning(client, runs[0]["conversation_id"], "this run handles only this one")
            == []
        )

    _with_server_and_host(tmp_path, mock_llm_server_url, body)
