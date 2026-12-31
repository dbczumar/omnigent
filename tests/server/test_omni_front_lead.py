"""An Omni Agent's chat as the front lead: quick read-only jobs here, the rest handed off.

The guidance tests pin the rules the chat launches with. The end-to-end test runs
both paths through the real server: the session-init text a runner passes to the
CLI, and the Factory MCP gateway a native harness reaches over its tool bridge.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from omnigent.factory.ticket_store import SqlAlchemyProjectTicketStore
from omnigent.omni_agents.guidance import (
    BUDGET_PAUSED_NOTE,
    BUDGET_PAUSED_RULE,
    DEFAULT_AGENT_PURPOSE,
    HERE_OVERRIDE,
    OMNI_GUIDANCE,
    TASK_TOOL_NAME,
    TRACK_OVERRIDE,
)
from omnigent.omni_agents.tools import TASK_LABEL_KEY, hand_off_line
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from omnigent.server.session_instructions import current_session_instructions
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.scheduled_task_store.sqlalchemy_store import SqlAlchemyScheduledTaskStore
from tests._helpers.omni_guidance import assert_lives_in, flat, skill_text
from tests.server.routes.test_factory_identity_sessions import (
    HEADERS,
    _agent_in,
    client_for,  # noqa: F401
)
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_sessions import _agent_project, _register

GUIDANCE = OMNI_GUIDANCE.format(name="Omni", purpose=DEFAULT_AGENT_PURPOSE)


def test_guidance_names_both_modes_and_what_sends_work_to_each() -> None:
    modes = flat(GUIDANCE.partition("### Pick a mode for every request")[2].partition("###")[0])
    assert "**Here:**" in modes and "load the `omni-quick-answers` skill" in modes
    assert "**Hand off:**" in modes and "load the `omni-hand-off` skill" in modes
    # Quick read-only work stays in the chat, through a helper, with no task.
    here = skill_text("omni-quick-answers")
    for kind in ("read-only", "a question", "a lookup", "a summary", "a draft"):
        assert kind in here
    assert "helper" in here and "so don't record one" in here
    # Work that others see, that takes long or that waits is filed first, then one line.
    hand_off = skill_text("omni-hand-off").partition("When unsure")[0]
    for kind in ("pull request", "message", "another board", "few minutes", "wait on someone"):
        assert kind in hand_off
    assert f"Record it first with `{TASK_TOOL_NAME}`" in hand_off
    assert "only once its number is back" not in hand_off
    assert "`reply`" in hand_off and "progress is otherwise only as cards" in hand_off


def test_guidance_lets_the_person_override_the_mode() -> None:
    assert f'"{HERE_OVERRIDE}" keeps a big job in the chat' in flat(GUIDANCE)
    assert f'"{TRACK_OVERRIDE}" makes a small one a task' in flat(GUIDANCE)
    assert "Either wins over your own choice" in flat(GUIDANCE)
    assert_lives_in(
        "skill:omni-hand-off",
        f'"{HERE_OVERRIDE}" means do it in the chat',
        f'"{TRACK_OVERRIDE}" means record a task',
        "wins over your own choice",
    )


def test_guidance_shows_approvals_as_a_card() -> None:
    _, _, rules = GUIDANCE.partition("**Approvals show a card.**")
    rules = flat(rules.partition("\n- ")[0])
    assert "shows a card the person answers in place" in rules
    assert "skips approvals" in rules
    assert "Never tell a person to run a command" in rules


def test_hand_off_line_is_one_line_naming_the_task() -> None:
    line = hand_off_line("Open a PR for the export fix.")
    assert (
        line == 'I\'ve added "Open a PR for the export fix" to your tasks. '
        "I'll post an update here as parts of it finish."
    )
    assert "\n" not in line


def test_hand_off_line_at_the_limit_says_paused_not_started() -> None:
    own = hand_off_line("Open a PR", paused=True)
    handed = hand_off_line("Open a PR", via="Auto J", paused=True)
    assert own == (
        "I've added \"Open a PR\" to your tasks. It's paused for budget, so no work starts yet."
    )
    assert handed == "Handed to Auto J. It's paused for budget, so no work starts yet."
    assert all("started" not in line for line in (own, handed))
    # This agent's own limit holds a hand-off before it's sent, so the line says so.
    held = hand_off_line("Open a PR", via="Auto J", paused=True, held=True)
    assert held == (
        "It's paused: I've reached my monthly spend limit, so it goes to Auto J once the "
        "limit is raised or next month starts."
    )
    assert "\n" not in held and "Handed" not in held


def test_at_the_limit_the_chat_does_no_task_sized_job_here() -> None:
    # "Just do it here" would otherwise spend past the limit in the chat itself.
    rules = flat(GUIDANCE.partition("### Hard rules")[2])
    assert BUDGET_PAUSED_RULE in rules
    assert "task-sized work waits, paused or new" in BUDGET_PAUSED_RULE
    assert f'even if the person says "{HERE_OVERRIDE}"' in BUDGET_PAUSED_RULE
    assert "Quick answers are fine." in BUDGET_PAUSED_RULE
    # The receipt and note that tell the chat about a pause carry the rule and the offer.
    assert BUDGET_PAUSED_NOTE.startswith(BUDGET_PAUSED_RULE)
    assert "offer to raise the limit, if they may, or to wait" in BUDGET_PAUSED_NOTE


@pytest.mark.asyncio
async def test_lookup_stays_in_the_chat_and_a_pr_request_is_handed_off(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory", scheduled_tasks=SqlAlchemyScheduledTaskStore(db_uri))
    unregister = _register(client)
    try:
        project_id = _agent_project(db_uri)
        thread = _agent_in(db_uri, project_id)
        activated = await client.post(f"/v1/omni-agents/{project_id}/activate", headers=HEADERS)
        assert activated.status_code == 200, activated.text
        conv = SqlAlchemyConversationStore(db_uri).get_conversation(
            thread[ORCHESTRATION_SOURCE_HEADER]
        )
        assert conv is not None
        launch = current_session_instructions(conv)
        assert launch is not None and launch.startswith(GUIDANCE)
        tickets = SqlAlchemyProjectTicketStore(db_uri)

        def tasks() -> list[Any]:
            page = tickets.list_tickets(project_id, limit=100)
            return [t for t in page.items if any(lb["key"] == TASK_LABEL_KEY for lb in t.labels)]

        # A lookup: the chat reads the board and answers. Nothing is recorded.
        failed, board = await _call(client, thread, "ticket_list")
        assert not failed, board
        assert tasks() == []

        # "Open a PR for …": recorded first, and the reply is the one line it returns.
        failed, receipt = await _call(
            client,
            thread,
            TASK_TOOL_NAME,
            title="Open a PR for the session export fix",
            details=f"Asked in the chat {uuid.uuid4().hex[:6]}.",
        )
        assert not failed, receipt
        recorded = tasks()
        assert [t.id for t in recorded] == [receipt["id"]]
        assert recorded[0].title == "Open a PR for the session export fix"
        assert receipt["reply"] == (
            'I\'ve added "Open a PR for the session export fix" to your tasks. '
            "I'll check in every 15 minutes with what's new."
        )
        assert "\n" not in receipt["reply"]
    finally:
        for stop in unregister:
            stop()


@pytest.mark.asyncio
async def test_a_task_recorded_at_the_spend_limit_says_paused_at_once(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnigent.omni_agents.failure_watch import HAND_OFF_STALL_SECONDS, FailureWatch
    from tests.server.test_omni_failure_watch import _at_limit, _chat_lines, _RecordingDelivery

    client = client_for("factory")
    unregister = _register(client)
    try:
        project_id = _agent_project(db_uri)
        thread = _agent_in(db_uri, project_id)
        activated = await client.post(f"/v1/omni-agents/{project_id}/activate", headers=HEADERS)
        assert activated.status_code == 200, activated.text
        await _at_limit(client, project_id, monkeypatch)
        chat_id = thread[ORCHESTRATION_SOURCE_HEADER]

        failed, receipt = await _call(
            client,
            thread,
            TASK_TOOL_NAME,
            title="Open a PR for the session export fix",
            details="Asked in the chat.",
        )
        assert not failed, receipt
        reference = receipt["reference"]
        # The first reply says it's paused, never that it started; the line under it
        # names the limit and how to go on.
        assert receipt["reply"] == (
            'I\'ve added "Open a PR for the session export fix" to your tasks. '
            "It's paused for budget, so no work starts yet."
        )
        # The agent's own copy of the rule: the task stays paused in the chat too.
        assert receipt["paused"] == BUDGET_PAUSED_NOTE
        # The chat at the limit launches with the rule that keeps big jobs out of it too.
        launch = current_session_instructions(
            SqlAlchemyConversationStore(db_uri).get_conversation(chat_id)
        )
        assert launch is not None and BUDGET_PAUSED_RULE in flat(launch)
        conversations = SqlAlchemyConversationStore(db_uri)
        paused = [line for line in _chat_lines(conversations, chat_id) if "paused" in line]
        assert len(paused) == 1 and paused[0].startswith(f"{reference} is paused: ")
        assert "Raise the limit, or it waits until next month." in paused[0]

        # The failure watch's later pass finds the same line already there.
        ticket = SqlAlchemyProjectTicketStore(db_uri).get_ticket(project_id, receipt["id"])
        assert ticket is not None
        factory = client._transport.app.state.factory

        async def reconcile(project_id: str, ticket_id: str) -> None:
            return None

        clock = float(ticket.created_at + HAND_OFF_STALL_SECONDS + 240)
        watch = FailureWatch(
            factory, conversations, _RecordingDelivery(), reconcile=reconcile, clock=lambda: clock
        )
        await watch.check_once()
        await watch.check_once()
        assert _chat_lines(conversations, chat_id) == paused
    finally:
        for stop in unregister:
            stop()
