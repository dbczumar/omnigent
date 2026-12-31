"""E2E: a live server tells a chat, once, when another agent ends up doing a task it took back.

Starts a real ``omnigent server`` subprocess with Factory on and header auth, then drives it
over HTTP the way the agents' tool bridges do. Omni's chat hands a task to Deploys, which
never starts it, so the chat takes it back. Omni's back office then makes a dashboards
specialist and gives it the task. The server's own ticket listener posts one plain line in
the chat naming the new doer; the chat's own hand-off gets none.
"""

from __future__ import annotations

from typing import Any

import httpx

from omnigent.factory.identity_store import BACK_OFFICE_IDENTITY_UUID
from omnigent.factory.sub_tasks import STUCK_LABEL
from omnigent.omni_agents.hand_offs import hand_off_stall_reason
from omnigent.omni_agents.progress_cards import PROGRESS_CARD_EVENT_TYPE
from omnigent.omni_agents.task_outcomes import TASK_OUTCOME_EVENT_TYPE
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from tests.e2e.test_omni_agent_person_scope_e2e import factory_server  # noqa: F401
from tests.e2e.test_omni_hand_off_ref_e2e import _delivered_reference, _deploys
from tests.e2e.test_omni_hand_off_sync_e2e import _until
from tests.server.routes.test_factory_identity_sessions import ALICE, HEADERS
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_scope import _session
from tests.server.test_omni_agent_worker_scope import worker_for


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


async def _lines_now(db_uri: str, chat_id: str) -> list[dict[str, Any]]:
    return _lines(db_uri, chat_id)


async def _card_now(db_uri: str, chat_id: str, ticket_id: str) -> dict[str, Any] | None:
    """The newest progress card *chat_id* shows for *ticket_id*."""
    items = SqlAlchemyConversationStore(db_uri).list_items(
        chat_id, limit=200, type="resource_event"
    )
    cards = [
        (item.data.resource or {}).get("card") or {}
        for item in items.data
        if item.data.event_type == PROGRESS_CARD_EVENT_TYPE and item.data.resource_id == ticket_id
    ]
    return cards[-1] if cards else None


async def test_a_taken_back_task_routed_to_a_new_agent_tells_the_chat_once(
    factory_server: tuple[httpx.AsyncClient, str],  # noqa: F811
) -> None:
    client, db_uri = factory_server
    omni_id, chat, deploys, thread_id, thread = await _deploys(client, db_uri)
    chat_id = chat[ORCHESTRATION_SOURCE_HEADER]
    office = _session(db_uri, omni_id, ALICE, role=True)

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
    assert "taken it on" not in taken["reply"], taken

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
        client, back_office, "project_ticket_file", project_id=kpi, title="Fix the dashboard"
    )
    assert not failed, filed_there
    failed, placed = await _call(
        client,
        back_office,
        "ticket_child_place",
        ticket_id=sent["id"],
        child_ticket_id=filed_there["id"],
        child_project_id=kpi,
    )
    assert not failed, placed

    reference = '"Fix the dashboard"'
    lines = await _until(lambda: _lines_now(db_uri, chat_id), bool)
    [line] = lines
    assert line["ticket"] == sent["id"]
    assert line["text"] == f"Change of plan: KPI Dashboards is doing {reference} now."

    # Another write to the task and the chat's own hand-off, linked and placed under the
    # chat's task, say nothing more.
    failed, noted = await _call(
        client, back_office, "ticket_comment", ticket_id=sent["id"], text="Specialist on it"
    )
    assert not failed, noted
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
    nested = await client.put(
        f"/v1/projects/{omni_id}/tickets/{own['id']}/children",
        headers=HEADERS,
        json={"child_ticket_id": filed["id"], "child_project_id": deploys},
    )
    assert nested.status_code == 200, nested.text
    # The barrier: the listener tells the chat about the task's doers before it posts the
    # task's progress card in the same pass, so the card counting Deploys' sub-task proves
    # it read the task with that sub-task on it and said nothing of Deploys. (A back office
    # never works a live hand-off: the server archives one on it.)
    card = await _until(
        lambda: _card_now(db_uri, chat_id, own["id"]),
        lambda found: found is not None and found.get("total") == 1,
    )
    assert card is not None and card["total"] == 1, card
    assert [(entry["ticket"], entry["text"]) for entry in _lines(db_uri, chat_id)] == [
        (sent["id"], f"Change of plan: KPI Dashboards is doing {reference} now."),
    ]
