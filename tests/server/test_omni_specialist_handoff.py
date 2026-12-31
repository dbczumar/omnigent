"""Who does an Omni task: the reply line, the record schema and the guidance's order."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from omnigent.factory import tickets
from omnigent.factory.access import FactoryCaller
from omnigent.factory.assignees import ASSIGNEE_LABEL
from omnigent.factory.identity_store import BACK_OFFICE_IDENTITY_UUID, LEAD_IDENTITY_UUID
from omnigent.factory.instructions import FactoryInstructionsProvider
from omnigent.factory.role_guidance import HANDED_OFF_LABEL_KEY, HANDED_OFF_SECTION
from omnigent.factory.stall import WAITING_LABEL, stall_watched
from omnigent.factory.ticket_workers import open_ticket_worker
from omnigent.omni_agents.guidance import (
    AGENT_CREATE_TOOL_NAME,
    AGENT_LIST_TOOL_NAME,
    TASK_TOOL_NAME,
)
from omnigent.omni_agents.tools import TASK_LABEL_KEY, OmniTaskTools, TaskRecord, hand_off_line
from omnigent.server.auth import LEVEL_MANAGE
from tests._helpers.omni_guidance import skill_text
from tests.factory.test_role_guidance import _session as _role_session
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    HEADERS,
    client_for,  # noqa: F401
)
from tests.server.test_factory_ticket_workers import _settled
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_back_office import _activated, _stop
from tests.server.test_omni_agent_create import _omni_with_team
from tests.server.test_omni_agent_scope import _session
from tests.server.test_omni_agent_sessions import _register


def test_reply_names_who_does_it_in_plain_words_in_one_line() -> None:
    assert hand_off_line("Fix the export.") == (
        "I've added \"Fix the export\" to your tasks. I'll post an update here as parts of it "
        "finish."
    )
    # Every hand-off reads the same: no board number, no echo of the request.
    line = hand_off_line("Fix the export", via="Authoring PRs")
    assert line == "Handed to Authoring PRs. It'll report back when it's done."
    assert "tray" not in line and "tray" not in hand_off_line("Fix the export.")
    failed = hand_off_line("Fix", via="A", failure="its thread has no machine to run on")
    assert (
        failed
        == "I couldn't hand this to A: its thread has no machine to run on. It's marked Stuck."
    )


def test_record_takes_an_agent_and_a_short_reason() -> None:
    record = TaskRecord.model_validate({"title": "x", "handed_to": "a1", "why": "it fits"})
    assert (record.handed_to, record.why) == ("a1", "it fits")
    assert TaskRecord.model_validate({"title": "x"}).handed_to is None
    with pytest.raises(ValidationError):
        TaskRecord.model_validate({"title": "x", "why": "w" * 201})


def test_guidance_puts_a_named_agent_first_then_a_fitting_one_then_omnis_workers() -> None:
    hand_off = skill_text("omni-hand-off")
    named = hand_off.index("The person named an agent")
    fitting = hand_off.index(f"intake in `{AGENT_LIST_TOOL_NAME}` fits")
    own = hand_off.index("Otherwise your own workers")
    assert named < fitting < own
    assert f"Record it with `{TASK_TOOL_NAME}` either way" in hand_off
    assert "`handed_to`" in hand_off


async def _tickets(client: Any, project_id: str) -> list[dict[str, Any]]:
    listed = await client.get(f"/v1/projects/{project_id}/tickets", headers=HEADERS)
    assert listed.status_code == 200, listed.text
    return listed.json()["data"]


@pytest.mark.asyncio
async def test_a_handed_off_task_waits_on_that_agent_so_omnis_lead_never_runs_it(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        omni_id = await _omni_with_team(client, db_uri)
        chat = _session(db_uri, omni_id, ALICE)
        failed, made = await _call(
            client, chat, AGENT_CREATE_TOOL_NAME, name="Deploys", description="Ships releases"
        )
        assert not failed, made
        failed, handed = await _call(
            client, chat, TASK_TOOL_NAME, title="Ship 2.1", handed_to=made["id"]
        )
        assert not failed, handed
        failed, own = await _call(client, chat, TASK_TOOL_NAME, title="Book a venue")
        assert not failed, own
        by_id = {ticket["id"]: ticket for ticket in await _tickets(client, omni_id)}

        def holds(ticket_id: str) -> list[dict[str, Any]]:
            return [
                {"key": label["key"], "value": label["value"]}
                for label in by_id[ticket_id]["labels"]
                if label["key"] in (WAITING_LABEL, HANDED_OFF_LABEL_KEY)
            ]

        assert holds(handed["id"]) == [
            {"key": HANDED_OFF_LABEL_KEY, "value": "Deploys"},
            {"key": WAITING_LABEL, "value": "on Deploys, which does it"},
        ]
        assert holds(own["id"]) == []

        # The back office routes Omni's own tasks; a handed-off one skips it.
        def assignee(ticket_id: str) -> str | None:
            return next(
                (
                    label.get("identity_id")
                    for label in by_id[ticket_id]["labels"]
                    if label["key"] == ASSIGNEE_LABEL
                ),
                None,
            )

        assert assignee(own["id"]) == BACK_OFFICE_IDENTITY_UUID
        assert assignee(handed["id"]) != BACK_OFFICE_IDENTITY_UUID
        # Omni's board Lead is told to leave such a ticket to the chat that handed it off.
        runtime = client._transport.app.state.factory
        lead = FactoryInstructionsProvider(runtime).current_instructions(
            _role_session(omni_id, LEAD_IDENTITY_UUID)
        )
        assert lead is not None and HANDED_OFF_SECTION in lead
    finally:
        for stop in unregister:
            stop()


@pytest.mark.asyncio
async def test_an_agent_this_chat_cant_reach_files_nothing(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        omni_id = await _omni_with_team(client, db_uri)
        chat = _session(db_uri, omni_id, ALICE)
        failed, made = await _call(
            client, chat, AGENT_CREATE_TOOL_NAME, name="Deploys", description="Ships releases"
        )
        assert not failed, made
        before = await _tickets(client, omni_id)
        # Stands in for a session scope that refuses the message, which takes another person's
        # sharing setup to reach; the record path only sees agent_list's null session_id.
        monkeypatch.setattr(OmniTaskTools, "_reachable", lambda self, conversation, thread: None)
        failed, refused = await _call(
            client, chat, TASK_TOOL_NAME, title="Ship 2.1", handed_to=made["id"]
        )
        assert failed and "can't reach Deploys" in str(refused), refused
        assert len(await _tickets(client, omni_id)) == len(before)
    finally:
        for stop in unregister:
            stop()


@pytest.mark.asyncio
async def test_a_handed_off_task_never_starts_a_back_office_worker(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards the code path, not just the guidance: a coordinator that reassigns an
    omni-via task to the back office can't get it routed a second time."""
    client = client_for("factory")
    project_id, workers, _turns, stops = await _activated(client, db_uri)
    factory = client._transport.app.state.factory
    try:
        caller = FactoryCaller(ALICE, factory.project(project_id), LEVEL_MANAGE)
        office = [{"key": ASSIGNEE_LABEL, "value": f"identity:{BACK_OFFICE_IDENTITY_UUID}"}]
        task = [{"key": TASK_LABEL_KEY, "value": ""}]
        handed = tickets.create_ticket(
            factory,
            caller,
            title="Ship 2.1",
            labels=[*task, {"key": HANDED_OFF_LABEL_KEY, "value": "Deploys"}, *office],
        )
        own = tickets.create_ticket(factory, caller, title="Book a venue", labels=[*task, *office])
        await _settled(workers)
        project = factory.project(project_id)
        assert (
            open_ticket_worker(factory, project, handed["id"], BACK_OFFICE_IDENTITY_UUID) is None
        )
        assert open_ticket_worker(factory, project, own["id"], BACK_OFFICE_IDENTITY_UUID)
    finally:
        await _stop(stops)


def test_a_handed_off_task_never_gets_stall_reminders() -> None:
    watched = {"open": "To do"}
    roles = {LEAD_IDENTITY_UUID: "Lead"}
    lead = {"key": ASSIGNEE_LABEL, "value": f"identity:{LEAD_IDENTITY_UUID}"}
    wait = {"key": WAITING_LABEL, "value": "on Deploys, which does it"}
    assert stall_watched([lead, wait], "open", watched, roles, linked=False, prose_wait_ok=True)
    handed = [lead, wait, {"key": HANDED_OFF_LABEL_KEY, "value": "Deploys"}]
    assert not stall_watched(handed, "open", watched, roles, linked=False, prose_wait_ok=True)


@pytest.mark.asyncio
async def test_a_task_another_agent_asked_for_names_it_and_keeps_the_session_in_a_label(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that the person reads which agent asked, never a raw session id, while the id
    the agent reports back to stays on the task; an id that's no agent's session is refused."""
    from omnigent.omni_agents.tools import ASKED_BY_LABEL_KEY

    client = client_for("factory")
    unregister = _register(client)
    try:
        omni_id = await _omni_with_team(client, db_uri)
        chat = _session(db_uri, omni_id, ALICE)
        chat_id = chat["X-Omnigent-Orchestration-Source"]
        failed, made = await _call(
            client, chat, AGENT_CREATE_TOOL_NAME, name="Deploys", description="Ships releases"
        )
        assert not failed, made
        thread = _session(db_uri, made["id"], ALICE)
        failed, recorded = await _call(
            client,
            thread,
            TASK_TOOL_NAME,
            title="Ship 2.1",
            details="Tag it first.",
            asked_by_session=chat_id,
        )
        assert not failed, recorded
        ticket = next(t for t in await _tickets(client, made["id"]) if t["id"] == recorded["id"])
        omni_name = client._transport.app.state.factory.project(omni_id).name
        assert ticket["description"] == f"Asked by {omni_name}.\n\nTag it first."
        assert chat_id not in ticket["description"]
        assert {"key": ASKED_BY_LABEL_KEY, "value": chat_id} in [
            {"key": label["key"], "value": label["value"]} for label in ticket["labels"]
        ]

        before = await _tickets(client, made["id"])
        for bogus, why in (("0" * 32, "isn't another agent's session"), ("nope", "Invalid")):
            failed, refused = await _call(
                client, thread, TASK_TOOL_NAME, title="Ship 2.2", asked_by_session=bogus
            )
            assert failed and why in str(refused), refused
        assert len(await _tickets(client, made["id"])) == len(before)
    finally:
        for stop in unregister:
            stop()
