"""A task's priority from the chat: the record field, the filed ticket, hand-offs and guidance."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from omnigent.factory.identity_store import BACK_OFFICE_IDENTITY_UUID
from omnigent.factory.priority import PRIORITY_HIGH, PRIORITY_NONE, PRIORITY_URGENT
from omnigent.factory.role_guidance import _BOARD_BASICS
from omnigent.factory.ticket_workers import open_ticket_worker
from omnigent.omni_agents.back_office import BACK_OFFICE_SECTION
from omnigent.omni_agents.guidance import AGENT_CREATE_TOOL_NAME, TASK_TOOL_NAME
from omnigent.omni_agents.tools import TaskRecord, hand_off_request
from tests._helpers.omni_guidance import assert_lives_in
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    HEADERS,
    _agent_in,
    client_for,  # noqa: F401
)
from tests.server.test_factory_ticket_workers import _settled
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_back_office import _activated, _as_session, _stop
from tests.server.test_omni_agent_create import _omni_with_team
from tests.server.test_omni_agent_scope import _session
from tests.server.test_omni_agent_sessions import _register


def test_record_takes_a_priority_level_and_leaves_it_out_by_default() -> None:
    assert TaskRecord.model_validate({"title": "x"}).priority is None
    assert TaskRecord.model_validate({"title": "x", "priority": "urgent"}).priority == "urgent"
    assert TaskRecord.model_validate({"title": "x", "priority": " Urgent"}).priority == "urgent"
    assert TaskRecord.model_validate({"title": "x", "priority": "none"}).priority is None
    for wrong in ("critical", 1):
        with pytest.raises(ValidationError):
            TaskRecord.model_validate({"title": "x", "priority": wrong})


def test_a_hand_off_says_its_priority_so_the_receiver_files_it_at_that_level() -> None:
    urgent = hand_off_request("c" * 32, "Omni", 7, "Sign-in is down", "", "urgent")
    assert "Priority: Urgent. File it with that priority.\n\n" in urgent
    assert urgent.index("Sign-in is down") < urgent.index("Priority: Urgent.")
    assert "Priority" not in hand_off_request("c" * 32, "Omni", 7, "Tidy the docs", "", None)


def test_guidance_sets_priority_from_the_chat_and_carries_it_onto_filed_work() -> None:
    assert_lives_in(
        "skill:omni-hand-off",
        "with a `priority` when they made one",
        "urgent: …",
        "its `priority` when the message gives one",
    )
    assert "with this task's priority" in BACK_OFFICE_SECTION
    assert "takes that ticket's priority; a follow-up that\ncan wait" in _BOARD_BASICS


async def _ticket(client: Any, project_id: str, ticket_id: str) -> dict[str, Any]:
    read = await client.get(f"/v1/projects/{project_id}/tickets/{ticket_id}", headers=HEADERS)
    assert read.status_code == 200, read.text
    return read.json()


@pytest.mark.asyncio
async def test_the_chat_files_its_task_and_a_handed_off_one_at_the_priority_given(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        omni_id = await _omni_with_team(client, db_uri)
        chat = _session(db_uri, omni_id, ALICE)
        failed, own = await _call(
            client, chat, TASK_TOOL_NAME, title="Sign-in is down", priority="urgent"
        )
        assert not failed, own
        assert (await _ticket(client, omni_id, own["id"]))["priority"] == PRIORITY_URGENT
        failed, plain = await _call(client, chat, TASK_TOOL_NAME, title="Tidy the docs")
        assert not failed, plain
        assert (await _ticket(client, omni_id, plain["id"]))["priority"] == PRIORITY_NONE

        failed, made = await _call(
            client, chat, AGENT_CREATE_TOOL_NAME, name="Deploys", description="Ships releases"
        )
        assert not failed, made
        failed, handed = await _call(
            client, chat, TASK_TOOL_NAME, title="Ship 2.1", handed_to=made["id"], priority="high"
        )
        assert not failed, handed
        assert (await _ticket(client, omni_id, handed["id"]))["priority"] == PRIORITY_HIGH
    finally:
        for stop in unregister:
            stop()


@pytest.mark.asyncio
async def test_an_urgent_task_wakes_its_back_office_and_the_work_it_files_as_urgent(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    project_id, workers, turns, stops = await _activated(client, db_uri)
    factory = client._transport.app.state.factory
    try:
        failed, receipt = await _call(
            client,
            _agent_in(db_uri, project_id),
            TASK_TOOL_NAME,
            title="Sign-in is down",
            priority="urgent",
        )
        assert not failed, receipt
        await _settled(workers)
        project = factory.project(project_id)
        office = open_ticket_worker(factory, project, receipt["id"], BACK_OFFICE_IDENTITY_UUID)
        assert office is not None
        [kickoff] = [text for session_id, text in turns.sent if session_id == office.id]
        assert "Priority: Urgent." in kickoff

        as_office = _as_session(db_uri, office.id)
        failed, role = await _call(
            client, as_office, "identity_create", name="On-call", instructions="Restore it."
        )
        assert not failed, role
        failed, child = await _call(
            client,
            as_office,
            "ticket_create",
            title="Restore sign-in",
            labels=[{"key": "assignee", "value": "On-call"}],
            priority=PRIORITY_URGENT,
        )
        assert not failed, child
        await _settled(workers)
        worker = open_ticket_worker(factory, project, child["id"], role["id"])
        assert worker is not None
        [started] = [text for session_id, text in turns.sent if session_id == worker.id]
        assert "Priority: Urgent." in started
    finally:
        await _stop(stops)
