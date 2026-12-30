"""An ongoing job lives in an agent's mandate and automations; only a first piece is a task.

The model's choices can't run here, so each test reads the exact text the model is given,
then plays the turn that text asks for through the real server's tools and routes, and
checks what's left on the boards. The cases: an agent taking a job on itself, Omni
making an agent for a job, a job for an agent the person already has, and the agent that
receives a hand-off that comes with a job.
"""

from __future__ import annotations

from typing import Any

import pytest

from omnigent.omni_agents.guidance import (
    AGENT_CREATE_TOOL_NAME,
    CRAFT_FEEDBACK_PREFIX,
    MANDATE_TOOL_NAME,
    TASK_TOOL_NAME,
)
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from omnigent.server.session_instructions import current_session_instructions
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from omnigent.stores.scheduled_task_store.sqlalchemy_store import SqlAlchemyScheduledTaskStore
from tests._helpers.omni_guidance import assert_lives_in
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
RELEASE_NOTES_RULE = "Own the release notes: draft them for every release."
OMNI_DESCRIPTION = "Your front desk for everything you need done."
#: The tool's name is spelled out, so a server without it fails on the call itself.
DESCRIBE_TOOL = "omni_agent_describe"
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
    """The launch text lists the job mode before Hand off; its skill says a job is no task."""
    job = text.index("- **Taking on a job:**")
    assert job < text.index("- **Hand off:**")
    assert "load the `omni-standing-jobs` skill" in text
    assert_lives_in(
        "skill:omni-standing-jobs",
        "Record no task for the job itself",
        "lives only in your description, mandate and automations, never in a task",
    )


async def _tickets(client: Any, project_id: str) -> list[dict[str, Any]]:
    listed = await client.get(f"/v1/projects/{project_id}/tickets", headers=HEADERS)
    assert listed.status_code == 200, listed.text
    return listed.json()["data"]


async def _automation(
    client: Any, chat: dict[str, str], prompt: str, project_id: str | None = None
) -> dict[str, Any]:
    """The automation `sys_scheduled_task_create` makes from *chat*, with the tool's own
    arguments, posted to the route the runner dispatches it to."""
    arguments: dict[str, Any] = {
        "name": "Find work for me",
        "prompt": prompt,
        "rrule": WEEKDAYS,
        "permission_mode": None,
        "timezone": "America/Los_Angeles",
    }
    if project_id is not None:
        arguments["project_id"] = project_id
    created = await client.post("/v1/scheduled-tasks", headers=chat, json=arguments)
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
        # No project_id: the chat's own agent runs it.
        automation = await _automation(client, chat, SLACK_RULE)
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
        assert_lives_in(
            "skill:omni-new-agent",
            "A job you made it for is never a task on either board",
            "Hand off only a concrete first piece the request names",
        )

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
            client, chat, "Check the app for accessibility problems.", project_id=made["id"]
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


async def test_a_receiver_handed_a_jobs_first_piece_files_only_that_piece(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Case 3: the receiving agent's side of a hand-off that comes with a job."""
    client = client_for("factory,session_orchestration")
    unregister = _register(client)
    delivery = _RecordingDelivery()
    client._transport.app.state.turn_delivery = delivery
    try:
        omni_id = await _omni_with_team(client, db_uri)
        chat = _session(db_uri, omni_id, ALICE)
        failed, made = await _call(
            client,
            chat,
            AGENT_CREATE_TOOL_NAME,
            name="Accessibility",
            description="Owns the app's accessibility.",
            instructions=A11Y_RULE,
        )
        assert not failed, made
        # Omni hands off only the first piece; the job is in the agent's instructions.
        failed, handed = await _call(
            client, chat, TASK_TOOL_NAME, title=FIRST_PIECE, handed_to=made["id"]
        )
        assert not failed, handed
        assert len(delivery.sent) == 1, delivery.sent
        sent = " ".join(delivery.sent[0][1].text.split())
        assert HAND_OFF_JOB_CLAUSE in sent
        assert "what later passes find are tasks of their own" in sent
        number = next(t["number"] for t in await _tickets(client, omni_id))
        assert f'file nothing and reply "T-{number}: taken on as a job, no task"' in sent

        # The receiving thread's own guidance says the same.
        receiver = _session(db_uri, made["id"], ALICE)
        assert_lives_in(
            "skill:omni-hand-off",
            "if it hands you an ongoing job, take the job on (load the `omni-standing-jobs` "
            "skill) and record only its first concrete piece",
        )
        # The turn that text asks for: one first-piece task, top-level.
        failed, piece = await _call(
            client,
            receiver,
            TASK_TOOL_NAME,
            title=FIRST_PIECE,
            asked_by_session=chat[ORCHESTRATION_SOURCE_HEADER],
        )
        assert not failed, piece
        assert A11Y_RULE in _instructions(db_uri, made["id"])
        for board in (omni_id, made["id"]):
            tickets = await _tickets(client, board)
            assert [t["title"] for t in tickets] == [FIRST_PIECE], board
            assert not tickets[0].get("parent_id")
    finally:
        for stop in unregister:
            stop()


async def test_a_job_for_an_existing_agent_goes_to_its_mandate_as_craft_feedback(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Case 2b: a job for an agent the person already has is an instruction, not a task."""
    client = client_for("factory", scheduled_tasks=SqlAlchemyScheduledTaskStore(db_uri))
    unregister = _register(client)
    try:
        omni_id = await _omni_with_team(client, db_uri)
        chat = _session(db_uri, omni_id, ALICE)
        failed, made = await _call(
            client, chat, AGENT_CREATE_TOOL_NAME, name="Deploys", description="Ships releases"
        )
        assert not failed, made
        omni_text = _launch_text(db_uri, chat)
        assert "load the `omni-hand-off` skill" in omni_text
        assert_lives_in("skill:omni-hand-off", "is an instruction, not a hand-off")
        assert "load the `omni-agent-chats` skill" in omni_text
        assert_lives_in(
            "skill:omni-agent-chats",
            f'starting "{CRAFT_FEEDBACK_PREFIX}"',
        )

        # What Omni sends that agent's thread, and the turn its skill asks for there.
        receiver = _session(db_uri, made["id"], ALICE)
        assert_lives_in(
            "skill:omni-agent-chats",
            f'whose text starts with "{CRAFT_FEEDBACK_PREFIX}"',
            "a job also gets its automation, as the `omni-standing-jobs` skill says",
        )
        failed, receipt = await _call(
            client,
            receiver,
            MANDATE_TOOL_NAME,
            operation="add_section",
            section="Standing job",
            text=RELEASE_NOTES_RULE,
        )
        assert not failed, receipt
        automation = await _automation(client, receiver, RELEASE_NOTES_RULE)

        assert RELEASE_NOTES_RULE in _instructions(db_uri, made["id"])
        assert automation["omni_agent_id"] == made["id"]
        assert await _tickets(client, omni_id) == []
        assert await _tickets(client, made["id"]) == []
    finally:
        for stop in unregister:
            stop()


async def test_omnis_description_stays_once_set_and_another_agents_may_change(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """A job never replaces the built-in Omni's general description."""
    # Imported here so the other tests here still run against a tree without it.
    from omnigent.omni_agents.tools import OMNI_DESCRIPTION_KEPT

    client = client_for("factory")
    unregister = _register(client)
    try:
        omni_id = _agent_project(db_uri, description=OMNI_DESCRIPTION)
        activated = await client.post(f"/v1/omni-agents/{omni_id}/activate", headers=HEADERS)
        assert activated.status_code == 200, activated.text
        chat = _session(db_uri, omni_id, ALICE)
        failed, text = await _call(
            client, chat, DESCRIBE_TOOL, parse_json=False, description=SLACK_RULE
        )
        assert failed and text == OMNI_DESCRIPTION_KEPT, text
        agent = await client.get(f"/v1/omni-agents/{omni_id}", headers=HEADERS)
        assert agent.status_code == 200, agent.text
        assert agent.json()["description"] == OMNI_DESCRIPTION

        # An agent of the person's own may still be described anew.
        own_id = _agent_project(db_uri, name="Deploys", builtin=None, description="Old line.")
        activated = await client.post(f"/v1/omni-agents/{own_id}/activate", headers=HEADERS)
        assert activated.status_code == 200, activated.text
        failed, receipt = await _call(
            client, _session(db_uri, own_id, ALICE), DESCRIBE_TOOL, description="Ships releases."
        )
        assert not failed and receipt == {"description": "Ships releases."}, receipt
    finally:
        for stop in unregister:
            stop()
