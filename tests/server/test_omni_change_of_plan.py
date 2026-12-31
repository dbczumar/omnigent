"""A chat that took a task back hears, once, when another agent ends up doing it.

The chat speaks before the agent's own workers choose who does the work, so its line can
name the wrong doer. When a worker routes the task, or part of it, to another agent, the
server posts one plain line in the chat that recorded it and tells the chat's agent as a
fact. The agent the chat handed the task to itself, and the agent's own roles, get none.
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from omnigent.factory.identity_store import BACK_OFFICE_IDENTITY_UUID
from omnigent.factory.sub_tasks import STUCK_LABEL
from omnigent.omni_agents.hand_offs import hand_off_stall_reason
from omnigent.omni_agents.task_briefs import TaskBriefs
from omnigent.omni_agents.task_outcomes import TASK_OUTCOME_EVENT_TYPE
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from tests.e2e.test_omni_hand_off_ref_e2e import _delivered_reference, _deploys
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    HEADERS,
    client_for,  # noqa: F401
)
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_scope import _session
from tests.server.test_omni_agent_sessions import _register
from tests.server.test_omni_agent_worker_scope import worker_for

pytestmark = pytest.mark.asyncio


class _Delivery:
    """Records the turns the server sends the chat, in place of starting a model's turn."""

    def __init__(self) -> None:
        self.sent: list[tuple[str, Any]] = []

    async def deliver(self, session_id: str, request: Any) -> bool:
        self.sent.append((session_id, request))
        return True


def _lines(db_uri: str, chat_id: str) -> list[dict[str, Any]]:
    """The server's task lines in *chat_id* other than stuck ones, oldest first."""
    items = SqlAlchemyConversationStore(db_uri).list_items(
        chat_id, limit=200, type="resource_event"
    )
    return [
        {"ticket": item.data.resource_id, **(item.data.resource or {})}
        for item in items.data
        if item.data.event_type == TASK_OUTCOME_EVENT_TYPE
        and (item.data.resource or {}).get("outcome") != "stuck"
    ]


async def _place(client: httpx.AsyncClient, board: str, task: str, child: str, on: str) -> None:
    placed = await client.put(
        f"/v1/projects/{board}/tickets/{task}/children",
        headers=HEADERS,
        json={"child_ticket_id": child, "child_project_id": on},
    )
    assert placed.status_code == 200, placed.text


async def test_a_taken_over_task_routed_to_a_new_agent_tells_the_chat_once(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        omni_id, chat, deploys, thread_id, thread = await _deploys(client, db_uri)
        chat_id = chat[ORCHESTRATION_SOURCE_HEADER]
        factory = client._transport.app.state.factory
        office = _session(db_uri, omni_id, ALICE, role=True)
        delivery = _Delivery()
        briefs = TaskBriefs(factory, delivery)  # type: ignore[arg-type]

        # The chat hands the task to Deploys, which never starts it, and takes it back.
        failed, sent = await _call(
            client, chat, "omni_task_record", title="Fix the dashboard", handed_to=deploys
        )
        assert not failed, sent
        failed, flagged = await _call(
            client,
            office,
            "ticket_update",
            ticket_id=sent["id"],
            add_labels=[{"key": STUCK_LABEL, "value": hand_off_stall_reason("Deploys", 301)}],
        )
        assert not failed, flagged
        failed, taken = await _call(
            client, chat, "omni_task_record", title="Fix the dashboard", take_over=sent["id"]
        )
        assert not failed, taken
        # It names no doer: the agent's own workers choose who does it.
        assert taken["reply"] == (
            "Deploys didn't start it, so I've taken it back and will tell you who's on it."
        )
        await briefs.heard(omni_id, sent["id"])
        assert _lines(db_uri, chat_id) == []

        # Its back office, the task's worker, makes a dashboards specialist and gives it the
        # task, after the chat already said it took it back.
        back_office = worker_for(db_uri, omni_id, sent["id"], role=BACK_OFFICE_IDENTITY_UUID)
        failed, made = await _call(
            client,
            back_office,
            "omni_agent_create",
            name="KPI Dashboards",
            description="Builds and fixes KPI dashboards",
            kind="dashboards",
        )
        assert not failed, made
        kpi = made["id"]
        failed, filed_there = await _call(
            client,
            back_office,
            "project_ticket_file",
            project_id=kpi,
            title="Fix the dashboard",
        )
        assert not failed, filed_there
        piece = filed_there["id"]
        failed, placed = await _call(
            client,
            back_office,
            "ticket_child_place",
            ticket_id=sent["id"],
            child_ticket_id=piece,
            child_project_id=kpi,
        )
        assert not failed, placed
        await briefs.heard(kpi, piece)
        reference = f"T-{sent['number']}"
        [line] = _lines(db_uri, chat_id)
        assert line["ticket"] == sent["id"]
        assert line["text"] == f"Change of plan: KPI Dashboards is doing {reference} now."
        [(woken, request)] = delivery.sent
        assert woken == chat_id
        assert request.text.startswith("[System: Change of plan]\n")
        assert line["text"] in request.text and "Don't route it" in request.text

        # Heard again, from either ticket, nothing more is said.
        await briefs.heard(omni_id, sent["id"])
        await briefs.heard(kpi, piece)
        assert len(_lines(db_uri, chat_id)) == 1
        assert len(delivery.sent) == 1

        # The chat's own hand-off names its agent already: Deploys files it and its task is
        # even placed under the chat's, and the chat hears nothing new.
        failed, own = await _call(
            client, chat, "omni_task_record", title="Ship the build", handed_to=deploys
        )
        assert not failed, own
        failed, filed = await _call(
            client,
            thread,
            "omni_task_record",
            title="Ship the build",
            asked_by_session=chat_id,
            hand_off_ref=_delivered_reference(db_uri, thread_id, own["id"]),
        )
        assert not failed, filed
        await _place(client, omni_id, own["id"], filed["id"], deploys)
        await briefs.heard(omni_id, own["id"])
        await briefs.heard(deploys, filed["id"])

        # A task kept for the agent's own workers, done by one of its roles, says nothing.
        failed, kept = await _call(client, chat, "omni_task_record", title="Write the notes")
        assert not failed, kept
        failed, step = await _call(client, office, "ticket_create", title="Draft the notes")
        assert not failed, step
        await _place(client, omni_id, kept["id"], step["id"], omni_id)
        await briefs.heard(omni_id, kept["id"])

        assert [entry["ticket"] for entry in _lines(db_uri, chat_id)] == [sent["id"]]
        assert len(delivery.sent) == 1
    finally:
        for stop in unregister:
            stop()
