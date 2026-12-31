"""A standing job's task worker reads without asking, and still asks before it writes.

Runs through the real server app: a scheduled run's chat records the task, the server
starts its worker in the asking mode, the runner's launch read of the worker's allow rules
gets the shell-free read tools, and the server answers the worker's prompt for a plain
shell read, but not for one that redirects, pipes or chains.
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

import pytest

from omnigent.errors import OmnigentError
from omnigent.factory.ticket_workers import (
    _ENDED,
    _REPLACED,
    _WORKING,
    TICKET_WORKER_LABEL_KEY,
    _asking_mode,
)
from omnigent.factory.worker_reads import READ_ONLY_CLAUDE_RULES, is_read_only_command
from omnigent.mcp_selection import FACTORY_MCP_SERVICE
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
_REVIEW_COMMANDS = ("gh pr view 12 --json title,body", "gh pr diff 12", "git status")
#: Reads that write a file, run something else or open a browser on the way.
_NOT_JUST_READS = (
    "git status > out.txt",
    "git status >> out.txt",
    "gh pr diff 12 | tee out.txt",
    "gh pr diff 12 2> err.txt",
    "gh pr view 12 && gh pr merge 12",
    "gh pr view 12; rm -rf x",
    "gh pr view $(cat x)",
    "gh pr view `cat x`",
    "gh pr view 12 --web",
    "gh repo view -w",
    "git status\nrm x",
    "gh pr comment 12 --body hi",
    "git log --output=x",
    "GH_PAGER=x gh pr view 12",
    "git -c core.fsmonitor=x status",
    "gh pr view 12 -cw",
    "gh pr view 12 -w=true",
    "gh pr list -dw",
    "gh pr view 12 --web=true",
    "git blame --contents=/etc/passwd HEAD -- README.md",
    "git blame --contents /etc/passwd HEAD -- README.md",
    "git blame --ignore-revs-file=/etc/passwd README.md",
    "git statusx",
    "gh pr viewer 12",
    "git\tstatus",
    "gh pr view 12\r",
    "git status\x00",
    "gh pr view\u00a012",
    "",
)


async def _prompt(client: Any, session_id: str, command: str) -> Any:
    return await client.post(
        f"/v1/sessions/{session_id}/hooks/permission-request",
        json={"tool_name": "Bash", "tool_input": {"command": command}},
        headers=HEADERS,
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
        assert rules == (
            "mcp__github__github_read_api_call",
            "mcp__github__github_get_api_info",
            "mcp__github__github_get_service_info",
        )
        # No shell rule: a prefix match would let a read redirect into a file.
        assert not any(rule.startswith("Bash") for rule in rules)

        # The worker's prompt for each plain read is answered by the server.
        for command in _REVIEW_COMMANDS:
            answered = await _prompt(client, worker.id, command)
            assert answered.status_code == 200, answered.text
            decision = answered.json()["hookSpecificOutput"]["decision"]
            assert decision == {"behavior": "allow"}, command
        # A read that writes a file through the shell waits on a person.
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(_prompt(client, worker.id, "git status > out.txt"), 1.0)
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
        # Its prompts are a person's to answer.
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(_prompt(client, worker.id, "gh pr view 12"), 1.0)
    finally:
        for undo in unregister:
            undo()


@pytest.mark.asyncio
async def test_a_worker_whose_task_cannot_be_found_gets_nothing_unasked(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        agent_id = await _setup(client, db_uri)
        worker = _session(db_uri, agent_id, ALICE, role=True)[ORCHESTRATION_SOURCE_HEADER]
        SqlAlchemyConversationStore(db_uri).set_labels(worker, {TICKET_WORKER_LABEL_KEY: "f" * 32})

        assert not set(READ_ONLY_CLAUDE_RULES) & set(await _launch_rules(client, worker))
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(_prompt(client, worker, "gh pr view 12"), 1.0)
    finally:
        for undo in unregister:
            undo()


def _factory_tool(name: str) -> str:
    return f"mcp__omnigent__{FACTORY_MCP_SERVICE}__{name}"


async def _tool_prompt(client: Any, session_id: str, name: str, tool_input: dict) -> Any:
    return await client.post(
        f"/v1/sessions/{session_id}/hooks/permission-request",
        json={"tool_name": _factory_tool(name), "tool_input": tool_input},
        headers=HEADERS,
    )


@pytest.mark.asyncio
async def test_a_standing_jobs_worker_keeps_its_own_ticket_up_without_asking(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        agent_id = await _setup(client, db_uri)
        worker, ticket_id = await _worker_for(client, db_uri, agent_id, scheduled=True)
        own = (
            ("ticket_comment", {"ticket_id": ticket_id, "text": "Reading the diff."}),
            ("ticket_update", {"ticket_id": ticket_id, "comment": "Done reading."}),
            (
                "ticket_update",
                {"ticket_id": ticket_id, "comment": "For the owner.", "audience": "human"},
            ),
            ("ticket_link_session", {"ticket_id": ticket_id, "session_id": worker.id}),
            ("ticket_link_session", {"ticket_id": ticket_id}),
            (
                "ticket_update",
                {"ticket_id": ticket_id, "add_labels": [{"key": "category", "value": "Code"}]},
            ),
        )
        for name, tool_input in own:
            # A prompt held for a person would hang here.
            answered = await asyncio.wait_for(
                _tool_prompt(client, worker.id, name, tool_input), 5.0
            )
            assert answered.status_code == 200, answered.text
            decision = answered.json()["hookSpecificOutput"]["decision"]
            assert decision == {"behavior": "allow"}, name

        # Another ticket on the board, or anything past bookkeeping, waits on a person.
        chat = _session(db_uri, agent_id, ALICE)
        other = await _task(client, chat, "Rotate the keys")
        waits = (
            ("ticket_update", {"ticket_id": other, "comment": "Moving it."}),
            ("ticket_comment", {"ticket_id": other, "text": "Hi."}),
            ("ticket_link_session", {"ticket_id": other}),
            ("ticket_comment", {"text": "No ticket named."}),
            ("ticket_update", {"ticket_id": ticket_id, "remove_labels": ["needs-human"]}),
            ("ticket_update", {"ticket_id": ticket_id, "add_labels": [{"key": "approved"}]}),
            (
                "ticket_update",
                {
                    "ticket_id": ticket_id,
                    "add_labels": [{"key": "category", "value": "Code"}, {"key": "approved"}],
                },
            ),
            (
                "ticket_update",
                {
                    "ticket_id": ticket_id,
                    "stage_id": "done",
                    "add_labels": [{"key": "category", "value": "Code"}],
                },
            ),
            ("ticket_update", {"ticket_id": ticket_id, "add_labels": "category"}),
            (
                "ticket_update",
                {"ticket_id": ticket_id, "add_labels": [{"key": "category", "value": " "}]},
            ),
            (
                "ticket_update",
                {"ticket_id": ticket_id, "add_labels": [{"key": "category", "value": "x" * 41}]},
            ),
            ("ticket_update", {"ticket_id": ticket_id, "title": "Something else"}),
            ("ticket_update", {"ticket_id": ticket_id, "stage_id": "done"}),
            ("ticket_update", {"ticket_id": ticket_id, "comment": "Done.", "final": True}),
            ("ticket_update", {"ticket_id": ticket_id, "comment": "Done.", "final": 0}),
            ("ticket_comment", {"ticket_id": ticket_id, "text": "All done.", "final": True}),
            ("ticket_link_session", {"ticket_id": ticket_id, "session_id": "a-persons-chat"}),
            ("omni_agent_create", {"name": "Code Review"}),
            ("ticket_create", {"title": "More work"}),
        )
        for name, tool_input in waits:
            with pytest.raises(asyncio.TimeoutError):
                await asyncio.wait_for(_tool_prompt(client, worker.id, name, tool_input), 1.0)

        # A category a person already chose isn't the worker's to change unasked.
        named = await client.patch(
            f"/v1/projects/{agent_id}/tickets/{ticket_id}",
            json={"add_labels": [{"key": "category", "value": "Payments"}]},
            headers=HEADERS,
        )
        assert named.status_code == 200, named.text
        recategorize = {
            "ticket_id": ticket_id,
            "add_labels": [{"key": "category", "value": "Code"}],
        }
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(
                _tool_prompt(client, worker.id, "ticket_update", recategorize), 1.0
            )
    finally:
        for undo in unregister:
            undo()


@pytest.mark.asyncio
async def test_a_worker_on_a_task_a_person_watched_asks_before_writing_its_ticket(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        agent_id = await _setup(client, db_uri)
        worker, ticket_id = await _worker_for(client, db_uri, agent_id, scheduled=False)
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(
                _tool_prompt(client, worker.id, "ticket_comment", {"ticket_id": ticket_id}),
                1.0,
            )
    finally:
        for undo in unregister:
            undo()


@pytest.mark.parametrize("command", _NOT_JUST_READS)
def test_a_read_with_shell_syntax_or_a_writing_option_is_not_a_read(command: str) -> None:
    assert not is_read_only_command(command)


def test_a_read_outside_the_sandbox_is_left_to_a_person() -> None:
    from omnigent.factory.worker_reads import answers_read_prompt

    # The command check comes before any lookup, so no factory or session is needed.
    tool_input = {"command": "gh pr diff 12", "dangerouslyDisableSandbox": True}
    assert not answers_read_prompt(None, None, "Bash", tool_input)  # type: ignore[arg-type]


@pytest.mark.parametrize("command", _REVIEW_COMMANDS)
def test_a_plain_read_is_a_read(command: str) -> None:
    assert is_read_only_command(command)


def test_only_the_servers_read_rules_are_applied() -> None:
    read = "mcp__github__github_read_api_call"
    applied = sa.claude_allow_rules(
        [
            {"harness": "claude", "rule": {"type": "read", "rule": read}},
            {"harness": "claude", "rule": {"type": "read", "rule": "Bash(gh pr view:*)"}},
            {
                "harness": "claude",
                "rule": {"type": "read", "rule": "mcp__github__github_write_api_call"},
            },
            {"harness": "codex", "rule": {"type": "read", "rule": read}},
        ]
    )
    assert applied == (read,)
    with pytest.raises(OmnigentError):
        sa.normalized_rule("claude", {"type": "read", "rule": "Bash(gh pr view:*)"})
    assert sa.rule_label({"type": "read", "rule": read}) == f"Read with `{read}`"


@pytest.mark.asyncio
async def test_a_standing_jobs_worker_names_its_category_after_its_final_move(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        agent_id = await _setup(client, db_uri)
        worker, ticket_id = await _worker_for(client, db_uri, agent_id, scheduled=True)
        conversations = SqlAlchemyConversationStore(db_uri)
        sessions = f"/v1/projects/{agent_id}/tickets/{ticket_id}/sessions"
        category = {"ticket_id": ticket_id, "add_labels": [{"key": "category", "value": "Code"}]}

        async def link(session_id: str, involvement: str) -> None:
            linked = await client.put(
                f"{sessions}/{session_id}", json={"involvement": involvement}, headers=HEADERS
            )
            assert linked.status_code in (200, 201), linked.text

        async def asks(name: str, tool_input: dict[str, Any]) -> None:
            with pytest.raises(asyncio.TimeoutError):
                await asyncio.wait_for(_tool_prompt(client, worker.id, name, tool_input), 1.0)

        await link(worker.id, _WORKING)
        # Archived while its task is still open, as a person might, it isn't the worker.
        assert conversations.archive_conversation_if_project(
            worker.id, expected_project_id=agent_id
        )
        await asks("ticket_update", category)

        moved = await client.patch(
            f"/v1/projects/{agent_id}/tickets/{ticket_id}",
            json={"stage_id": "done"},
            headers=HEADERS,
        )
        assert moved.status_code == 200, moved.text
        # Archived with the task done but replaced rather than ended, it still isn't.
        await link(worker.id, _REPLACED)
        await asks("ticket_update", category)

        # Ended when its task closed: its final move's receipt asks for the category.
        await link(worker.id, _ENDED)
        answered = await asyncio.wait_for(
            _tool_prompt(client, worker.id, "ticket_update", category), 5.0
        )
        assert answered.status_code == 200, answered.text
        assert answered.json()["hookSpecificOutput"]["decision"] == {"behavior": "allow"}

        # Only the category: anything else from a finished worker still asks.
        await asks("ticket_update", {**category, "comment": "One more thing."})
        await asks("ticket_comment", {"ticket_id": ticket_id, "text": "One more thing."})

        # A newer worker took the task on: the older one's turn has passed.
        newer = _session(db_uri, agent_id, ALICE, role=True)[ORCHESTRATION_SOURCE_HEADER]
        conversations.set_labels(newer, {TICKET_WORKER_LABEL_KEY: ticket_id})
        await link(newer, _ENDED)
        await asks("ticket_update", category)
    finally:
        for undo in unregister:
            undo()


@pytest.mark.asyncio
async def test_a_prompt_parked_under_an_old_rule_goes_through_once_the_server_restarts(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A deploy restarts the server; the hook re-sends its prompt, and the new rule answers it.

    The parked card lives only in memory, so a restart severs the hook's held request and the
    hook posts the same prompt again, which runs through the rules the new server has.
    """
    from omnigent.factory import worker_reads
    from omnigent.runtime import pending_elicitations
    from omnigent.server import _elicitation_registry

    client = client_for("factory")
    unregister = _register(client)
    try:
        agent_id = await _setup(client, db_uri)
        worker, ticket_id = await _worker_for(client, db_uri, agent_id, scheduled=True)
        new_rule = worker_reads.answers_own_ticket_prompt
        monkeypatch.setattr(worker_reads, "answers_own_ticket_prompt", lambda *_: False)

        def held(tool_input: dict[str, Any], elicitation_id: str) -> Any:
            return client.post(
                f"/v1/sessions/{worker.id}/hooks/permission-request",
                json={
                    "tool_name": _factory_tool("ticket_update"),
                    "tool_input": tool_input,
                    "_omnigent_elicitation_id": elicitation_id,
                },
                headers=HEADERS,
            )

        category = {"ticket_id": ticket_id, "add_labels": [{"key": "category", "value": "Code"}]}
        # The final move, which the new rule still leaves to a person.
        still_gated = {"ticket_id": ticket_id, "stage_id": "done", "final": True}
        prompts = {
            "category": (category, f"elicit_claude_{uuid.uuid4().hex}"),
            "still gated": (still_gated, f"elicit_claude_{uuid.uuid4().hex}"),
        }
        parked = {
            name: asyncio.create_task(held(tool_input, eid))
            for name, (tool_input, eid) in prompts.items()
        }
        for _ in range(50):
            if len(pending_elicitations.snapshot_for(worker.id)) == len(prompts):
                break
            await asyncio.sleep(0.1)
        assert len(pending_elicitations.snapshot_for(worker.id)) == len(prompts)

        # The deploy: the old server's held requests and in-memory cards go, the new rule ships.
        for task in parked.values():
            task.cancel()
        await asyncio.gather(*parked.values(), return_exceptions=True)
        pending_elicitations.reset_for_tests()
        _elicitation_registry.reset_for_tests()
        monkeypatch.setattr(worker_reads, "answers_own_ticket_prompt", new_rule)

        tool_input, eid = prompts["category"]
        answered = await asyncio.wait_for(held(tool_input, eid), 5.0)
        assert answered.status_code == 200, answered.text
        assert answered.json()["hookSpecificOutput"]["decision"] == {"behavior": "allow"}

        # What the new rule still gates waits on a person again, as the same card.
        tool_input, eid = prompts["still gated"]
        waiting = asyncio.create_task(held(tool_input, eid))
        for _ in range(50):
            if pending_elicitations.snapshot_for(worker.id):
                break
            await asyncio.sleep(0.1)
        cards = pending_elicitations.snapshot_for(worker.id)
        assert [card.get("elicitation_id") for card in cards] == [eid], cards
        assert not waiting.done()
        waiting.cancel()
        await asyncio.gather(waiting, return_exceptions=True)
    finally:
        for undo in unregister:
            undo()
