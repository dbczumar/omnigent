"""An ongoing job lives in an agent's mandate and automations; only a first piece is a task.

The model's choices can't run here, so each test reads the exact text the model is given,
then plays the turn that text asks for through the real server's tools and routes, and
checks what's left on the boards. Three cases: an agent taking a job on itself, Omni
making an agent for a job, and an agent that's handed a job by another.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from omnigent.omni_agents.guidance import (
    AGENT_CREATE_TOOL_NAME,
    MANDATE_TOOL_NAME,
    TASK_TOOL_NAME,
)
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from omnigent.server.session_instructions import current_session_instructions
from omnigent.stores.agent_store.sqlalchemy_store import SqlAlchemyAgentStore
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from omnigent.stores.scheduled_task_store.sqlalchemy_store import SqlAlchemyScheduledTaskStore
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    HEADERS,
    client_for,  # noqa: F401
)
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_create import _omni_with_team
from tests.server.test_omni_agent_scope import _session
from tests.server.test_omni_agent_sessions import _agent_project, _register

pytestmark = pytest.mark.asyncio

WEEKDAYS = "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR;BYHOUR=9;BYMINUTE=0"
SLACK_JOB = "Look at my slack and find things I need to do and get them done for me"
SLACK_RULE = "Watch the owner's Slack for things they need to do, and get each one done."
#: What a first pass over the last week found, each its own task.
FOUND = ("Reply to the launch date question", "Send the Q3 numbers")
ONE_OFF = "Go through today's Slack once"
A11Y_RULE = "Own the app's accessibility: find and fix accessibility problems as they appear."
FIRST_PIECE = "Audit the Tasks page for accessibility"
#: The job clause of the hand-off text, spelled out so the test reads what's sent.
HAND_OFF_JOB_CLAUSE = (
    "If it's an ongoing job rather than a piece of work, add the job to your mandate "
    f"with `{MANDATE_TOOL_NAME}` instead and file only its first concrete piece"
)


def _launch_text(db_uri: str, thread: dict[str, str]) -> str:
    conversation = SqlAlchemyConversationStore(db_uri).get_conversation(
        thread[ORCHESTRATION_SOURCE_HEADER]
    )
    assert conversation is not None
    text = current_session_instructions(conversation)
    assert text is not None
    return " ".join(text.split())


def _assert_job_mode(text: str) -> None:
    """The launch text has the job mode before Hand off, saying the job is no task."""
    job = text.index("- **Taking on a job:**")
    assert job < text.index("- **Hand off:**")
    assert "Record no task for the job itself" in text
    assert "lives only in your description, mandate and automations, never in a task" in text


async def _tickets(client: Any, project_id: str) -> list[dict[str, Any]]:
    listed = await client.get(f"/v1/projects/{project_id}/tickets", headers=HEADERS)
    assert listed.status_code == 200, listed.text
    return listed.json()["data"]


async def _automation(client: Any, db_uri: str, agent_id: str, prompt: str) -> dict[str, Any]:
    """The automation `sys_scheduled_task_create` makes, through the route it calls."""
    harness = uuid.uuid4().hex
    SqlAlchemyAgentStore(db_uri).create(
        agent_id=harness, name=f"harness-{harness}", bundle_location=f"{harness}/bundle"
    )
    created = await client.post(
        "/v1/scheduled-tasks",
        headers=HEADERS,
        json={
            "name": "Find work for me",
            "prompt": prompt,
            "rrule": WEEKDAYS,
            "agent_id": harness,
            "timezone": "America/Los_Angeles",
            "omni_agent_id": agent_id,
        },
    )
    assert created.status_code in (200, 201), created.text
    return created.json()


def _instructions(db_uri: str, project_id: str) -> str:
    project = SqlAlchemyProjectStore(db_uri).get(project_id, user_id=ALICE)
    assert project is not None
    return (project.config.get("factory") or {}).get("mandate") or ""


async def test_a_job_lands_in_the_mandate_and_an_automation_and_a_one_off_is_one_task(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Case 1: the person's own agent takes on an ongoing job."""
    client = client_for("factory", scheduled_tasks=SqlAlchemyScheduledTaskStore(db_uri))
    unregister = _register(client)
    try:
        project_id = _agent_project(db_uri)
        activated = await client.post(f"/v1/omni-agents/{project_id}/activate", headers=HEADERS)
        assert activated.status_code == 200, activated.text
        chat = _session(db_uri, project_id, ALICE)
        _assert_job_mode(_launch_text(db_uri, chat))

        # The turn the job mode asks for: the mandate, the automation, a first pass.
        failed, receipt = await _call(
            client,
            chat,
            MANDATE_TOOL_NAME,
            operation="add_section",
            section="Standing job",
            text=SLACK_RULE,
        )
        assert not failed, receipt
        automation = await _automation(client, db_uri, project_id, SLACK_RULE)
        # The first pass runs through a helper in this turn: each find is its own task.
        for title in FOUND:
            failed, receipt = await _call(client, chat, TASK_TOOL_NAME, title=title)
            assert not failed, receipt

        assert SLACK_RULE in _instructions(db_uri, project_id)
        assert automation["omni_agent_id"] == project_id
        # Only what the first pass found is on the board, each a top-level task.
        tickets = await _tickets(client, project_id)
        assert sorted(t["title"] for t in tickets) == sorted(FOUND)
        assert all(not t.get("parent_id") for t in tickets)
        assert not any(SLACK_JOB.lower() in t["title"].lower() for t in tickets)

        # A clear one-off is a single task.
        failed, receipt = await _call(client, chat, TASK_TOOL_NAME, title=ONE_OFF)
        assert not failed, receipt
        titles = [t["title"] for t in await _tickets(client, project_id)]
        assert titles.count(ONE_OFF) == 1 and len(titles) == len(FOUND) + 1
    finally:
        for stop in unregister:
            stop()


async def test_omni_makes_an_agent_for_a_job_and_hands_off_only_its_first_piece(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Case 2: Omni makes an agent for a job someone else should own."""
    client = client_for("factory", scheduled_tasks=SqlAlchemyScheduledTaskStore(db_uri))
    unregister = _register(client)
    try:
        omni_id = await _omni_with_team(client, db_uri)
        chat = _session(db_uri, omni_id, ALICE)
        text = _launch_text(db_uri, chat)
        _assert_job_mode(text)
        assert "A job you made it for is never a task on either board" in text
        assert "Hand off only a concrete first piece the request names" in text

        failed, made = await _call(
            client,
            chat,
            AGENT_CREATE_TOOL_NAME,
            name="Accessibility",
            description="Owns the app's accessibility.",
            instructions=A11Y_RULE,
        )
        assert not failed, made
        automation = await _automation(
            client, db_uri, made["id"], "Check the app for accessibility problems."
        )
        failed, handed = await _call(
            client, chat, TASK_TOOL_NAME, title=FIRST_PIECE, handed_to=made["id"]
        )
        assert not failed, handed

        assert A11Y_RULE in _instructions(db_uri, made["id"])
        assert automation["omni_agent_id"] == made["id"]
        # Omni's board holds only the first piece; the new agent's board holds no job task.
        assert [t["title"] for t in await _tickets(client, omni_id)] == [FIRST_PIECE]
        assert not any(
            "accessibility" in t["title"].lower() and t["title"] != FIRST_PIECE
            for t in await _tickets(client, made["id"])
        )
    finally:
        for stop in unregister:
            stop()


class _RecordingDelivery:
    """Stands in for the session plane: no runner runs here to take the turn."""

    def __init__(self) -> None:
        self.sent: list[tuple[str, Any]] = []

    async def deliver(self, session_id: str, request: Any) -> bool:
        self.sent.append((session_id, request))
        return True


async def test_a_handed_off_job_goes_in_the_receivers_mandate_with_one_first_piece(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Case 3: the receiving agent is handed a job."""
    client = client_for("factory,session_orchestration")
    unregister = _register(client)
    delivery = _RecordingDelivery()
    client._transport.app.state.turn_delivery = delivery
    try:
        omni_id = await _omni_with_team(client, db_uri)
        chat = _session(db_uri, omni_id, ALICE)
        failed, made = await _call(
            client, chat, AGENT_CREATE_TOOL_NAME, name="Accessibility", description="A11y"
        )
        assert not failed, made
        failed, handed = await _call(
            client,
            chat,
            TASK_TOOL_NAME,
            title="Own the app's accessibility from now on",
            handed_to=made["id"],
        )
        assert not failed, handed
        assert len(delivery.sent) == 1, delivery.sent
        thread_id, request = delivery.sent[0]
        sent = " ".join(request.text.split())
        assert HAND_OFF_JOB_CLAUSE in sent
        assert "what later passes find are tasks of their own" in sent

        # The receiving thread's own guidance says the same.
        receiver = _session(db_uri, made["id"], ALICE)
        text = _launch_text(db_uri, receiver)
        assert (
            'if it hands you an ongoing job, take the job on as "Standing jobs" says and '
            "record only its first concrete piece" in text
        )
        # The turn that text asks for: the job in the mandate, one first-piece task.
        failed, receipt = await _call(
            client,
            receiver,
            MANDATE_TOOL_NAME,
            operation="add_section",
            section="Standing job",
            text=A11Y_RULE,
        )
        assert not failed, receipt
        failed, piece = await _call(
            client,
            receiver,
            TASK_TOOL_NAME,
            title=FIRST_PIECE,
            asked_by_session=chat[ORCHESTRATION_SOURCE_HEADER],
        )
        assert not failed, piece
        assert A11Y_RULE in _instructions(db_uri, made["id"])
        tickets = await _tickets(client, made["id"])
        assert [t["title"] for t in tickets] == [FIRST_PIECE]
        assert not tickets[0].get("parent_id")
        assert thread_id
    finally:
        for stop in unregister:
            stop()
