"""E2E: an automation's task and a chat's task each come back from the Tasks list with
their source.

A real server, a real host daemon and the mock LLM behind them. A PagerDuty trigger
automation aimed at an Omni Agent is fired with Run now: its check lists one incident, and
that incident's run ends with a ``TASK:`` line, so the server files the task. Its row in
``/v1/factory/tasks`` names PagerDuty, the incident's link and words, and the automation.
In the agent's chat, a person's message is recorded as a task through the Factory tool
gateway, the way the chat's tool bridge calls it, and its row names the chat and quotes the
person. The ``source`` filter lists each on its own.

Run::

    uv run --no-sync pytest tests/e2e/test_omni_task_sources_e2e.py -v
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest

from omnigent.entities.conversation import MessageData, NewConversationItem
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from tests._helpers.polling import poll_until
from tests.e2e.conftest import configure_mock_llm
from tests.e2e.test_omni_agent_automation_outcomes_e2e import (
    _agent_setup,
    _create_automation,
    _ok,
    _run_now,
    _runs,
    _with_server_and_host,
)
from tests.e2e.test_omni_agent_mandate_history_e2e import Server, _session_in
from tests.e2e.test_omni_agent_roles_e2e import _tool

_INCIDENT_LINK = "https://pd.example.com/incidents/Q1"
_CHECK_REPLY = f"One new incident.\nMATCH: {_INCIDENT_LINK} Database replica lag"
_TASK_REPLY = "Needs a fix.\nTASK: Fix the replica lag\nThe replica is 10 minutes behind."
_PERSONS_ASK = "Please rotate the staging API key today."


@pytest.mark.timeout(900)
def test_an_automations_task_and_a_chats_task_list_with_their_sources(
    tmp_path: Path, mock_llm_server_url: str
) -> None:
    _with_server_and_host(tmp_path, mock_llm_server_url, _both_sources)


def _tasks(client: httpx.Client, board: str, **params: str) -> list[dict[str, Any]]:
    listed = _ok(
        client.get("/v1/factory/tasks", params={"show": "all", "project": board, **params})
    )
    return listed["data"]


def _both_sources(
    http_client: httpx.Client, host_id: str, tmp_path: Path, mock_llm_url: str
) -> None:
    agent_id, workspace, omni_agent_id, suffix = _agent_setup(
        http_client, host_id, tmp_path, mock_llm_url
    )
    marker = f"sources-{uuid.uuid4().hex[:10]}"
    name = f"Incident watch {suffix}"
    task_id = _create_automation(
        http_client,
        name=name,
        prompt=(
            "This automation watches PagerDuty and starts one Omnigent session per new "
            f"item.\nautomation run {marker}: handle new incidents."
        ),
        agent_id=agent_id,
        host_id=host_id,
        workspace=workspace,
        omni_agent_id=omni_agent_id,
        session_mode="continue",
    )
    configure_mock_llm(mock_llm_url, [{"text": _CHECK_REPLY}, {"text": _TASK_REPLY}], match=marker)

    _run_now(http_client, task_id)
    filed: list[dict[str, Any]] = []

    def task_filed() -> bool:
        filed[:] = [run for run in _runs(http_client, task_id) if run.get("agent_ticket")]
        return bool(filed)

    poll_until(task_filed, timeout_s=600, interval_s=2.0)
    automation_ticket = filed[0]["agent_ticket"]["id"]

    rows = {row["id"]: row for row in _tasks(http_client, omni_agent_id)}
    source = rows[automation_ticket]["source"]
    assert source is not None, rows[automation_ticket]
    assert isinstance(source.pop("when"), int), source
    assert source == {
        "kind": "pagerduty",
        "name": "PagerDuty",
        "where": None,
        "who": None,
        "url": _INCIDENT_LINK,
        "quote": "Database replica lag",
        "automation": {"id": task_id, "name": name},
    }, source

    # A person asks in the agent's chat, and the chat records it.
    served = Server(http_client.base_url.__str__().rstrip("/"), _db_uri(tmp_path))
    try:
        chat = _session_in(served, omni_agent_id)
        SqlAlchemyConversationStore(served.db_uri).append(
            chat["X-Omnigent-Session-Id"],
            [
                NewConversationItem(
                    type="message",
                    response_id=f"turn-{uuid.uuid4().hex}",
                    data=MessageData(
                        role="user",
                        content=[{"type": "input_text", "text": _PERSONS_ASK}],
                        user_authored=True,
                    ),
                )
            ],
        )
        recorded = json.loads(
            _tool(served, chat, "omni_task_record", title="Rotate the staging API key")
        )
    finally:
        served.http.close()

    rows = {row["id"]: row for row in _tasks(http_client, omni_agent_id)}
    chat_source = rows[recorded["id"]]["source"]
    assert chat_source is not None, rows[recorded["id"]]
    assert (chat_source["kind"], chat_source["name"], chat_source["quote"]) == (
        "chat",
        "Chat",
        _PERSONS_ASK,
    ), chat_source
    assert chat_source["automation"] is None and chat_source["url"] is None, chat_source

    assert [row["id"] for row in _tasks(http_client, omni_agent_id, source="pagerduty")] == [
        automation_ticket
    ]
    assert [row["id"] for row in _tasks(http_client, omni_agent_id, source="chat")] == [
        recorded["id"]
    ]


def _db_uri(tmp_path: Path) -> str:
    """The database ``isolated_local_server`` gives the server under ``tmp_path/server``."""
    return f"sqlite:///{tmp_path / 'server' / 'chat.db'}"
