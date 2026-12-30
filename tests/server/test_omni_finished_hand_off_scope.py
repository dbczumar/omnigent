"""A person's chat can't reopen a task another agent already finished.

The chat's ticket for a hand-off is labeled with the agent it went to. Once that agent's
work closes it, a reopened copy would wait on a worker that never moves, so the change is
new work instead. Runs through the real server app's Factory MCP gateway, as the chat's
harness calls it.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from omnigent.factory.stages import CANCELLED, DONE
from omnigent.factory.stall import HANDED_OFF_LABEL
from omnigent.factory.ticket_store import EventActor, SqlAlchemyProjectTicketStore
from omnigent.omni_agents.hand_offs import HAND_OFF_CHAT_LABEL, HAND_OFF_THREAD_LABEL
from omnigent.omni_agents.scope import (
    FINISHED_HAND_OFF_REOPEN,
    TASK_LABEL_KEY,
    reopens_finished_hand_off,
)
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    HEADERS,
    client_for,  # noqa: F401
)
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_scope import _session
from tests.server.test_omni_agent_sessions import _agent_project, _register
from tests.server.test_omni_failure_watch import _first_stage
from tests.server.test_omni_hand_off_link import _stages


async def _sent_copy(client: Any, db_uri: str) -> tuple[str, str, dict[str, str]]:
    """Omni's board and a Builder board, activated, with a task Omni's chat sent to Builder.

    Returns the Omni project id, the task's id, and the chat's headers.
    """
    omni_id = _agent_project(db_uri)
    builder_id = _agent_project(db_uri, name="Builder", builtin=None)
    for project_id in (omni_id, builder_id):
        activated = await client.post(f"/v1/omni-agents/{project_id}/activate", headers=HEADERS)
        assert activated.status_code == 200, activated.text
    chat = _session(db_uri, omni_id, ALICE)
    thread = SqlAlchemyConversationStore(db_uri).create_conversation(
        title="Builder", agent_id=uuid.uuid4().hex, project_id=builder_id
    )
    task = SqlAlchemyProjectTicketStore(db_uri).create_ticket(
        omni_id,
        title="Rename the steps label",
        description="",
        actor=EventActor(user_id=ALICE),
        requested_by=ALICE,
        stage_id=_first_stage(db_uri, omni_id),
        labels=[
            {"key": TASK_LABEL_KEY, "value": ""},
            {"key": HANDED_OFF_LABEL, "value": "Builder"},
            {"key": HAND_OFF_CHAT_LABEL, "value": chat[ORCHESTRATION_SOURCE_HEADER]},
            {"key": HAND_OFF_THREAD_LABEL, "value": thread.id},
        ],
    )
    return omni_id, task.id, chat


@pytest.mark.asyncio
async def test_a_finished_hand_off_is_not_reopened_by_the_chat(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        omni_id, task_id, chat = await _sent_copy(client, db_uri)
        # Builder's finish moves the chat's copy into Omni's end stage.
        end = next(s.id for s in _stages(db_uri, omni_id).end_stages if s.outcome == DONE)
        tickets = SqlAlchemyProjectTicketStore(db_uri)
        tickets.update_ticket(omni_id, task_id, actor=EventActor(user_id=ALICE), stage_id=end)

        failed, text = await _call(
            client,
            chat,
            "ticket_update",
            ticket_id=task_id,
            stage_id=_first_stage(db_uri, omni_id),
        )

        assert failed and text == FINISHED_HAND_OFF_REOPEN
        stored = tickets.get_ticket(omni_id, task_id)
        assert stored is not None and stored.stage_id == end
    finally:
        for undo in unregister:
            undo()


@pytest.mark.asyncio
async def test_a_cancelled_hand_off_can_still_be_reopened_by_the_chat(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        omni_id, task_id, chat = await _sent_copy(client, db_uri)
        cancelled = next(
            s.id for s in _stages(db_uri, omni_id).end_stages if s.outcome == CANCELLED
        )
        tickets = SqlAlchemyProjectTicketStore(db_uri)
        tickets.update_ticket(
            omni_id, task_id, actor=EventActor(user_id=ALICE), stage_id=cancelled
        )
        first = _first_stage(db_uri, omni_id)

        failed, receipt = await _call(
            client, chat, "ticket_update", ticket_id=task_id, stage_id=first
        )

        assert not failed, receipt
        stored = tickets.get_ticket(omni_id, task_id)
        assert stored is not None and stored.stage_id == first
    finally:
        for undo in unregister:
            undo()


@pytest.mark.asyncio
async def test_an_open_hand_off_still_takes_a_comment_from_the_chat(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        _, task_id, chat = await _sent_copy(client, db_uri)

        failed, receipt = await _call(
            client, chat, "ticket_comment", ticket_id=task_id, text="Plan pill copy too."
        )

        assert not failed, receipt
        assert receipt["ticket"]["id"] == task_id
    finally:
        for undo in unregister:
            undo()


def test_only_a_finished_hand_off_moved_back_to_open_is_reopened() -> None:
    handed_off = [{"key": HANDED_OFF_LABEL, "value": "Builder"}]
    ends = ["done", "cancelled"]
    done = ["done"]

    assert reopens_finished_hand_off(
        {"labels": handed_off, "stage_id": "done"}, "working", ends, done
    )
    # A task with no hand-off is its own board's to reopen.
    assert not reopens_finished_hand_off({"labels": [], "stage_id": "done"}, "working", ends, done)
    # A cancelled hand-off can be reopened, so a mistaken cancel can be undone.
    assert not reopens_finished_hand_off(
        {"labels": handed_off, "stage_id": "cancelled"}, "working", ends, done
    )
    # A hand-off still open is not reopened by a move within its open stages.
    assert not reopens_finished_hand_off(
        {"labels": handed_off, "stage_id": "working"}, "done", ends, done
    )
    # Moving between two end stages doesn't reopen anything.
    assert not reopens_finished_hand_off(
        {"labels": handed_off, "stage_id": "done"}, "cancelled", ends, done
    )
