"""A standing job's task worker reads without asking, and still asks before it writes.

Runs through the real server app: a scheduled run's chat records the task, the server
starts its worker in the asking mode, and the runner's launch read of the worker's allow
rules gets the read-only ones.
"""

from __future__ import annotations

from typing import Any

import pytest

from omnigent.errors import OmnigentError
from omnigent.factory.ticket_workers import TICKET_WORKER_LABEL_KEY, _asking_mode
from omnigent.factory.worker_reads import READ_ONLY_CLAUDE_RULES
from omnigent.omni_agents import standing_approvals as sa
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from omnigent.stores.conversation_store import SCHEDULED_TASK_RUN_LABEL_KEY
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    HEADERS,
    client_for,  # noqa: F401
)
from tests.server.test_omni_agent_scope import _session, _task
from tests.server.test_omni_agent_sessions import _register
from tests.server.test_standing_approvals import _setup

#: What a review of a pull request reads, as the worker calls it.
_REVIEW_READS = (
    "Bash(gh pr view:*)",
    "Bash(gh pr diff:*)",
    "mcp__github__github_read_api_call",
)


async def _worker_for(client: Any, db_uri: str, agent_id: str, *, scheduled: bool) -> Any:
    """The worker of a task Alice's chat recorded; *scheduled* makes that chat a job's run."""
    chat = _session(db_uri, agent_id, ALICE)
    conversations = SqlAlchemyConversationStore(db_uri)
    if scheduled:
        conversations.set_labels(
            chat[ORCHESTRATION_SOURCE_HEADER], {SCHEDULED_TASK_RUN_LABEL_KEY: "run_1"}
        )
    ticket_id = await _task(client, chat, "Review the payments PR")
    worker = _session(db_uri, agent_id, ALICE, role=True)[ORCHESTRATION_SOURCE_HEADER]
    conversations.set_labels(worker, {TICKET_WORKER_LABEL_KEY: ticket_id})
    conversation = conversations.get_conversation(worker)
    assert conversation is not None
    return conversation, ticket_id


async def _launch_rules(client: Any, session_id: str) -> tuple[str, ...]:
    read = await client.get(f"/v1/sessions/{session_id}/standing-approvals", headers=HEADERS)
    assert read.status_code == 200, read.text
    return sa.claude_allow_rules(read.json()["data"])


@pytest.mark.asyncio
async def test_a_standing_jobs_review_worker_reads_the_pr_without_asking(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        factory = client._transport.app.state.factory
        agent_id = await _setup(client, db_uri)
        worker, ticket_id = await _worker_for(client, db_uri, agent_id, scheduled=True)

        # Still the asking mode: what no one watched being filed never writes on its own.
        project = factory.project(agent_id, refresh_gate=False)
        ticket = factory.tickets.get_ticket(agent_id, ticket_id)
        assert _asking_mode(factory, project, ticket) == "default"

        rules = await _launch_rules(client, worker.id)
        assert set(_REVIEW_READS) <= set(rules)
        assert set(rules) == set(READ_ONLY_CLAUDE_RULES)
        # Nothing that comments, pushes, merges or writes a file.
        for rule in rules:
            assert not any(word in rule for word in ("comment", "push", "merge", "write"))
    finally:
        for undo in unregister:
            undo()


@pytest.mark.asyncio
async def test_a_task_a_person_watched_being_filed_gets_no_read_rules(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        agent_id = await _setup(client, db_uri)
        worker, _ticket_id = await _worker_for(client, db_uri, agent_id, scheduled=False)

        assert not set(READ_ONLY_CLAUDE_RULES) & set(await _launch_rules(client, worker.id))
    finally:
        for undo in unregister:
            undo()


def test_only_the_servers_read_rules_are_applied() -> None:
    applied = sa.claude_allow_rules(
        [
            {"harness": "claude", "rule": {"type": "read", "rule": "Bash(gh pr view:*)"}},
            {"harness": "claude", "rule": {"type": "read", "rule": "Bash(gh pr comment:*)"}},
            {"harness": "claude", "rule": {"type": "read", "rule": "Bash(git log:*)"}},
            {"harness": "codex", "rule": {"type": "read", "rule": "Bash(gh pr view:*)"}},
        ]
    )
    assert applied == ("Bash(gh pr view:*)",)
    with pytest.raises(OmnigentError):
        sa.normalized_rule("claude", {"type": "read", "rule": "Bash"})
    assert sa.rule_label({"type": "read", "rule": "Bash(gh pr diff:*)"}) == (
        "Read with `Bash(gh pr diff:*)`"
    )
