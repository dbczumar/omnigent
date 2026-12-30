"""E2E: a hand-off links to the agent's task the moment the agent files it, by reference.

Starts a real ``omnigent server`` subprocess with Factory on and header auth, then drives it
over HTTP. Omni's chat hands Deploys a task, and the request the server delivers into Deploys'
thread carries the chat's ticket reference. Deploys' thread files its task with that reference
and never replies in the chat; the chat's row reads Deploys' number at once, then follows its
stage to done. A reference to a ticket whose request was never delivered links nothing.
"""

from __future__ import annotations

import re
import uuid
from typing import Any

import httpx

from omnigent.factory.ticket_store import EventActor, SqlAlchemyProjectTicketStore
from omnigent.omni_agents.hand_off_link import HAND_OFF_TASK_LABEL
from omnigent.omni_agents.hand_offs import HAND_OFF_REF_LABEL, hand_off_item_id
from omnigent.runner.identity import (
    ORCHESTRATION_SOURCE_HEADER,
    RUNNER_TUNNEL_TOKEN_HEADER,
    token_bound_runner_id,
)
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from tests.e2e.test_omni_agent_person_scope_e2e import factory_server  # noqa: F401
from tests.e2e.test_omni_hand_off_sync_e2e import _row, _until
from tests.e2e.test_omni_task_result_e2e import _ticket
from tests.server.routes.test_factory_identity_sessions import ALICE, HEADERS
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_scope import _session
from tests.server.test_omni_agent_sessions import _agent_project
from tests.server.test_omni_failure_watch import _first_stage

_REFERENCE = re.compile(r"Hand-off reference: (\S+)\. Pass it as `hand_off_ref`")


def _delivered_reference(db_uri: str, thread_id: str, ticket_id: str) -> str:
    """The reference in the request the server delivered into the thread for *ticket_id*."""
    item = SqlAlchemyConversationStore(db_uri).get_item(
        thread_id, hand_off_item_id(ticket_id, thread_id)
    )
    assert item is not None, "the hand-off request was not delivered"
    text = "".join(block.get("text") or "" for block in item.data.content)
    found = _REFERENCE.search(text)
    assert found is not None, text
    return found.group(1)


async def _deploys(
    client: httpx.AsyncClient, db_uri: str
) -> tuple[str, dict[str, str], str, str, dict[str, str]]:
    """Omni's board and chat, and Deploys' board and thread, the thread able to file tasks."""
    omni_id = _agent_project(db_uri)
    activated = await client.post(f"/v1/omni-agents/{omni_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    omni_chat = _session(db_uri, omni_id, ALICE)
    failed, made = await _call(
        client, omni_chat, "omni_agent_create", name="Deploys", description="Ships things"
    )
    assert not failed, made
    deploys = made["id"]
    failed, picked = await _call(client, omni_chat, "agent_list", agent_id=deploys)
    assert not failed, picked
    thread_id = picked["data"][0]["session_id"]
    conversations = SqlAlchemyConversationStore(db_uri)
    conversations.set_host_id(thread_id, uuid.uuid4().hex, workspace="/work/deploys")
    token = f"runner-{uuid.uuid4().hex}"
    conversations.set_runner_id(thread_id, token_bound_runner_id(token))
    thread = {
        "X-Forwarded-Email": ALICE,
        ORCHESTRATION_SOURCE_HEADER: thread_id,
        RUNNER_TUNNEL_TOKEN_HEADER: token,
    }
    # Another ticket on the agent's board first, so its number differs from the chat's.
    SqlAlchemyProjectTicketStore(db_uri).create_ticket(
        deploys,
        title="Earlier work",
        description="",
        actor=EventActor(user_id=ALICE),
        stage_id=_first_stage(db_uri, deploys),
        labels=[],
    )
    return omni_id, omni_chat, deploys, thread_id, thread


def _label_keys(ticket: dict[str, Any]) -> set[str]:
    return {label["key"] for label in ticket["labels"]}


async def test_a_hand_off_filed_with_its_reference_links_at_once_and_follows_to_done(
    factory_server: tuple[httpx.AsyncClient, str],  # noqa: F811
) -> None:
    client, db_uri = factory_server
    omni_id, omni_chat, deploys, thread_id, thread = await _deploys(client, db_uri)
    failed, sender = await _call(
        client, omni_chat, "omni_task_record", title="Ship the build", handed_to=deploys
    )
    assert not failed, sender
    assert sender["delivered"] is True, sender
    reference = _delivered_reference(db_uri, thread_id, sender["id"])
    assert reference == f"{omni_id}:{sender['id']}"

    failed, filed = await _call(
        client,
        thread,
        "omni_task_record",
        title="Ship the build",
        details="Tag and push it.",
        asked_by_session=omni_chat[ORCHESTRATION_SOURCE_HEADER],
        hand_off_ref=reference,
    )
    assert not failed, filed
    receiver = await _ticket(client, deploys, filed["id"])
    assert HAND_OFF_REF_LABEL in _label_keys(receiver)

    # Linked by filing itself: no acknowledgement in the chat and no failure-watch pass.
    linked = await _ticket(client, omni_id, sender["id"])
    assert {"key": HAND_OFF_TASK_LABEL, "value": f"{deploys}:{receiver['id']}"} in (
        linked["labels"]
    )
    row = await _row(client, omni_id, sender["id"])
    assert row["hand_off"]["their_task"] == f"T-{receiver['number']}", row["hand_off"]
    assert row["hand_off"]["started"] is True and not row["stuck"], row

    office = _session(db_uri, deploys, ALICE, role=True)
    failed, started = await _call(
        client, office, "ticket_update", ticket_id=receiver["id"], stage_id="in_progress"
    )
    assert not failed, started
    row = await _until(
        lambda: _row(client, omni_id, sender["id"]),
        lambda row: row["started"] is True and row["hand_off"]["started"] is True,
    )
    assert row["started"] is True and row["hand_off"]["started"] is True, row

    failed, finished = await _call(
        client, office, "ticket_update", ticket_id=receiver["id"], stage_id="done"
    )
    assert not failed, finished
    done = await _until(
        lambda: _ticket(client, omni_id, sender["id"]),
        lambda ticket: ticket["stage_id"] == "done",
    )
    assert done["stage_id"] == "done", done
    row = await _row(client, omni_id, sender["id"])
    assert row["state"] == "done", row


async def test_a_reference_to_a_ticket_never_handed_off_links_nothing(
    factory_server: tuple[httpx.AsyncClient, str],  # noqa: F811
) -> None:
    client, db_uri = factory_server
    omni_id, omni_chat, _deploys_id, _thread_id, thread = await _deploys(client, db_uri)
    # Omni's own task: nothing was ever delivered to Deploys for it.
    failed, own = await _call(client, omni_chat, "omni_task_record", title="Tidy the docs")
    assert not failed, own

    failed, filed = await _call(
        client,
        thread,
        "omni_task_record",
        title="Tidy the docs",
        asked_by_session=omni_chat[ORCHESTRATION_SOURCE_HEADER],
        hand_off_ref=f"{omni_id}:{own['id']}",
    )
    assert not failed, filed

    kept = await _ticket(client, omni_id, own["id"])
    assert HAND_OFF_TASK_LABEL not in _label_keys(kept), kept
    row = await _row(client, omni_id, own["id"])
    assert row["hand_off"] is None, row
