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
from omnigent.factory.stall import HANDED_OFF_LABEL
from omnigent.factory.sub_tasks import STUCK_LABEL
from omnigent.factory.ticket_store import EventActor, SqlAlchemyProjectTicketStore, TicketRef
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
        reference = '"Fix the dashboard"'
        [line] = _lines(db_uri, chat_id)
        assert line["ticket"] == sent["id"]
        assert line["text"] == f"Change of plan: KPI Dashboards is doing {reference} now."
        [(woken, request)] = delivery.sent
        assert woken == chat_id
        assert request.text.startswith("[System: Change of plan]\n")
        assert line["text"] in request.text and "Don't hand it off" in request.text
        assert "promise to report back on its task" in request.text
        assert "end your turn with an empty reply" in request.text
        assert "<<<CHANGE_OF_PLAN" in request.text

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


class _FlakyDelivery(_Delivery):
    """Fails its first delivery, as a chat's host that is away would."""

    def __init__(self) -> None:
        super().__init__()
        self.failed = 0

    async def deliver(self, session_id: str, request: Any) -> bool:
        if not self.failed:
            self.failed += 1
            raise RuntimeError("host away")
        return await super().deliver(session_id, request)


async def _route_to_new_agent(
    client: httpx.AsyncClient, db_uri: str, board: str, task: str, name: str
) -> tuple[str, str]:
    """The task's back office makes agent *name* and gives it the task; (board, ticket)."""
    back_office = worker_for(db_uri, board, task, role=BACK_OFFICE_IDENTITY_UUID)
    failed, made = await _call(
        client, back_office, "omni_agent_create", name=name, description=f"Does {name} work"
    )
    assert not failed, made
    failed, filed = await _call(
        client, back_office, "project_ticket_file", project_id=made["id"], title="The work"
    )
    assert not failed, filed
    failed, placed = await _call(
        client,
        back_office,
        "ticket_child_place",
        ticket_id=task,
        child_ticket_id=filed["id"],
        child_project_id=made["id"],
    )
    assert not failed, placed
    return made["id"], filed["id"]


async def test_a_wake_the_chat_did_not_take_is_sent_again_on_a_later_write_once(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        omni_id, chat, _deploys_id, _thread_id, _thread = await _deploys(client, db_uri)
        chat_id = chat[ORCHESTRATION_SOURCE_HEADER]
        delivery = _FlakyDelivery()
        briefs = TaskBriefs(client._transport.app.state.factory, delivery)  # type: ignore[arg-type]
        failed, kept = await _call(client, chat, "omni_task_record", title="Fix the chart")
        assert not failed, kept
        charts, piece = await _route_to_new_agent(client, db_uri, omni_id, kept["id"], "Charts")

        await briefs.heard(charts, piece)
        assert len(_lines(db_uri, chat_id)) == 1
        assert delivery.failed == 1 and delivery.sent == []

        # The task's next write sends the wake the chat never took, once.
        office = _session(db_uri, omni_id, ALICE, role=True)
        failed, noted = await _call(
            client, office, "ticket_comment", ticket_id=kept["id"], text="Charts has it"
        )
        assert not failed, noted
        await briefs.heard(omni_id, kept["id"])
        await briefs.heard(omni_id, kept["id"])
        [(woken, request)] = delivery.sent
        assert woken == chat_id and request.text.startswith("[System: Change of plan]\n")
        assert len(_lines(db_uri, chat_id)) == 1
    finally:
        for stop in unregister:
            stop()


async def test_a_sub_task_on_the_tasks_scaled_up_project_says_nothing(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        omni_id, chat, _deploys_id, _thread_id, _thread = await _deploys(client, db_uri)
        chat_id = chat[ORCHESTRATION_SOURCE_HEADER]
        delivery = _Delivery()
        briefs = TaskBriefs(client._transport.app.state.factory, delivery)  # type: ignore[arg-type]
        failed, kept = await _call(client, chat, "omni_task_record", title="Plan the launch")
        assert not failed, kept
        failed, step = await _call(
            client, chat, "ticket_create", title="Book the venue", related_ids=[kept["id"]]
        )
        assert not failed, step
        await _place(client, omni_id, kept["id"], step["id"], omni_id)

        # Scaled up, the step moves to the task's own project: not another agent.
        failed, scaled = await _call(client, chat, "omni_task_scale_up", task_id=kept["id"])
        assert not failed, scaled
        project = scaled["project_id"]
        family = await client.get(
            f"/v1/projects/{omni_id}/tickets/{kept['id']}/children", headers=HEADERS
        )
        assert family.status_code == 200, family.text
        [moved] = family.json()["children"]
        assert moved["project_id"] == project
        await briefs.heard(project, moved["ticket_id"])

        await briefs.heard(omni_id, kept["id"])

        assert _lines(db_uri, chat_id) == [] and delivery.sent == []
    finally:
        for stop in unregister:
            stop()


async def test_the_chats_own_hand_off_says_nothing_after_its_agent_is_renamed(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        omni_id, chat, deploys, thread_id, thread = await _deploys(client, db_uri)
        chat_id = chat[ORCHESTRATION_SOURCE_HEADER]
        delivery = _Delivery()
        briefs = TaskBriefs(client._transport.app.state.factory, delivery)  # type: ignore[arg-type]
        failed, own = await _call(
            client, chat, "omni_task_record", title="Ship the build", handed_to=deploys
        )
        assert not failed, own
        renamed = await client.patch(
            f"/v1/projects/{deploys}", headers=HEADERS, json={"name": "Shipping"}
        )
        assert renamed.status_code == 200, renamed.text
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
        assert _lines(db_uri, chat_id) == [] and delivery.sent == []
    finally:
        for stop in unregister:
            stop()


async def test_a_hand_off_re_assigned_on_the_board_tells_the_chat(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    from omnigent.omni_agents.task_outcomes import post_doer_changes

    client = client_for("factory")
    unregister = _register(client)
    try:
        omni_id, chat, deploys, _thread_id, _thread = await _deploys(client, db_uri)
        chat_id = chat[ORCHESTRATION_SOURCE_HEADER]
        factory = client._transport.app.state.factory
        delivery = _Delivery()
        briefs = TaskBriefs(factory, delivery)  # type: ignore[arg-type]
        failed, sent = await _call(
            client, chat, "omni_task_record", title="Ship the build", handed_to=deploys
        )
        assert not failed, sent
        await briefs.heard(omni_id, sent["id"])
        assert _lines(db_uri, chat_id) == []

        # An ordinary write to the hand-off, not yet linked, reads no session to say nothing.
        reads: list[str] = []
        session_conversation = factory.session_conversation

        def counted(session_id: str, **kwargs: Any) -> Any:
            reads.append(session_id)
            return session_conversation(session_id, **kwargs)

        office = _session(db_uri, omni_id, ALICE, role=True)
        failed, noted = await _call(
            client, office, "ticket_comment", ticket_id=sent["id"], text="Still waiting"
        )
        assert not failed, noted
        factory.session_conversation = counted
        try:
            assert post_doer_changes(factory, omni_id, sent["id"], 0) == []
        finally:
            del factory.session_conversation
        assert reads == []

        # A step on this board handed to Deploys, the agent the chat named, is the same doer.
        tickets = SqlAlchemyProjectTicketStore(db_uri)
        step = tickets.create_ticket(
            omni_id,
            title="Tag the release",
            description="",
            actor=EventActor(user_id=ALICE),
            stage_id="open",
            labels=[{"key": HANDED_OFF_LABEL, "value": "Deploys"}],
        )
        await _place(client, omni_id, sent["id"], step.id, omni_id)
        await briefs.heard(omni_id, sent["id"])
        assert _lines(db_uri, chat_id) == [] and delivery.sent == []

        # Someone on the board names another agent on the hand-off.
        task = tickets.get_ticket(omni_id, sent["id"])
        assert task is not None
        labels = [
            {**label, "value": "Release Crew"} if label["key"] == HANDED_OFF_LABEL else label
            for label in task.labels
        ]
        tickets.update_ticket(omni_id, sent["id"], actor=EventActor(user_id=ALICE), labels=labels)
        await briefs.heard(omni_id, sent["id"])
        [line] = _lines(db_uri, chat_id)
        assert line["text"] == 'Change of plan: Release Crew is doing "Ship the build" now.'
        assert len(delivery.sent) == 1
        await briefs.heard(omni_id, sent["id"])
        assert len(_lines(db_uri, chat_id)) == 1 and len(delivery.sent) == 1
    finally:
        for stop in unregister:
            stop()


async def test_a_sub_task_the_chat_placed_itself_says_nothing(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        omni_id, chat, deploys, _thread_id, _thread = await _deploys(client, db_uri)
        chat_id = chat[ORCHESTRATION_SOURCE_HEADER]
        delivery = _Delivery()
        briefs = TaskBriefs(client._transport.app.state.factory, delivery)  # type: ignore[arg-type]
        failed, kept = await _call(client, chat, "omni_task_record", title="Tidy the docs")
        assert not failed, kept
        office = _session(db_uri, deploys, ALICE, role=True)
        failed, piece = await _call(client, office, "ticket_create", title="Docs pass")
        assert not failed, piece
        tickets = SqlAlchemyProjectTicketStore(db_uri)
        # Placed by the chat's own session, behind more than a page of other updates.
        for number in range(105):
            tickets.update_ticket(
                omni_id,
                kept["id"],
                actor=EventActor(user_id=ALICE),
                description=f"Draft {number}",
            )
        tickets.place_child(
            TicketRef(omni_id, kept["id"]),
            TicketRef(deploys, piece["id"]),
            position=None,
            actor=EventActor(user_id=ALICE, session_id=chat_id),
        )
        for number in range(105):
            tickets.update_ticket(
                omni_id,
                kept["id"],
                actor=EventActor(user_id=ALICE),
                description=f"Later {number}",
            )
        await briefs.heard(omni_id, kept["id"])
        assert _lines(db_uri, chat_id) == [] and delivery.sent == []

        # Its author never changes, so the next write reads no updates back for it.
        store = client._transport.app.state.factory.tickets
        paged: list[tuple[Any, ...]] = []
        list_events_of_kind = store.list_events_of_kind

        def counted(*args: Any, **kwargs: Any) -> Any:
            paged.append(args)
            return list_events_of_kind(*args, **kwargs)

        store.list_events_of_kind = counted  # type: ignore[method-assign]
        try:
            await briefs.heard(omni_id, kept["id"])
        finally:
            del store.list_events_of_kind
        assert (omni_id, kept["id"], "updated") not in paged
        assert _lines(db_uri, chat_id) == [] and delivery.sent == []
    finally:
        for stop in unregister:
            stop()


async def test_a_new_hand_off_placed_under_a_task_taken_back_says_nothing(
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

        # The chat hands a task to Deploys, which never starts it, and takes it back.
        failed, sent = await _call(
            client, chat, "omni_task_record", title="Fix the sign-in", handed_to=deploys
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
            client, chat, "omni_task_record", title="Fix the sign-in", take_over=sent["id"]
        )
        assert not failed, taken

        # Then it hands a new task to Deploys, and Deploys' ticket for that one is placed
        # under the task taken back.
        failed, new = await _call(
            client, chat, "omni_task_record", title="Fix the certificates", handed_to=deploys
        )
        assert not failed, new
        failed, filed = await _call(
            client,
            thread,
            "omni_task_record",
            title="Fix the certificates",
            asked_by_session=chat_id,
            hand_off_ref=_delivered_reference(db_uri, thread_id, new["id"]),
        )
        assert not failed, filed
        await _place(client, omni_id, sent["id"], filed["id"], deploys)
        await briefs.heard(omni_id, sent["id"])
        await briefs.heard(deploys, filed["id"])

        # The chat named Deploys for the new task already; the old task's line would be false.
        assert _lines(db_uri, chat_id) == []
        assert delivery.sent == []
    finally:
        for stop in unregister:
            stop()
