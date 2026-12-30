"""A ticket worker on an Omni Agent's board writes only to its person's work.

Runs through the real server app's Factory MCP gateway. Alice owns the agent and Bob
is an Editor; the worker is the session a role starts for Bob's task, owned (as every
worker is) by the agent's owner, Alice.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

import pytest

from omnigent.factory.identity_store import BACK_OFFICE_IDENTITY_UUID
from omnigent.factory.ticket_store import SqlAlchemyProjectTicketStore
from omnigent.factory.ticket_workers import TICKET_WORKER_LABEL_KEY
from omnigent.omni_agents.scope import BACK_OFFICE_STARTS_NO_SESSIONS, WORKER_OTHER_TICKET
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from omnigent.stores.conversation_store import PROJECT_IDENTITY_LABEL_KEY
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    client_for,  # noqa: F401
)
from tests.server.routes.test_factory_routes import BOB
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_scope import _session, _shared_agent, _task
from tests.server.test_omni_agent_sessions import _register

pytestmark = pytest.mark.asyncio


def worker_for(
    db_uri: str, project_id: str, ticket_id: str, *, role: str | None = None
) -> dict[str, str]:
    """Headers of the worker session a role (*role*, or a new one) started for *ticket_id*."""
    worker = _session(db_uri, project_id, ALICE, role=True)
    conversations = SqlAlchemyConversationStore(db_uri)
    session_id = worker[ORCHESTRATION_SOURCE_HEADER]
    stored = conversations.get_conversation(session_id)
    assert stored is not None
    labels = {**stored.labels, TICKET_WORKER_LABEL_KEY: ticket_id}
    if role is not None:
        labels[PROJECT_IDENTITY_LABEL_KEY] = role
    conversations.set_labels(session_id, labels)
    SqlAlchemyProjectTicketStore(db_uri).link_session(project_id, ticket_id, session_id)
    return worker


async def test_a_ticket_worker_writes_only_to_its_persons_tickets(
    client_for: Any,  # noqa: F811
    db_uri: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        project_id = await _shared_agent(client, db_uri)
        alice = _session(db_uri, project_id, ALICE)
        bob = _session(db_uri, project_id, BOB)
        alice_task = await _task(client, alice, "Plan the offsite agenda")
        bob_task = await _task(client, bob, "Book the offsite venue")
        failed, bob_sub_task = await _call(
            client, bob, "ticket_create", title="Venue shortlist", related_ids=[bob_task]
        )
        assert not failed, bob_sub_task
        worker = worker_for(db_uri, project_id, bob_task)

        # Its own ticket and Bob's other tickets take its writes.
        for ticket_id in (bob_task, bob_sub_task["id"]):
            failed, receipt = await _call(
                client, worker, "ticket_comment", ticket_id=ticket_id, text="Shortlist ready"
            )
            assert not failed, receipt

        # Alice's task refuses every kind of write, and each refusal is logged.
        tickets = SqlAlchemyProjectTicketStore(db_uri)
        before = tickets.get_ticket(project_id, alice_task)
        assert before is not None
        caplog.set_level(logging.WARNING, logger="omnigent.omni_agents.scope")
        for tool, arguments in [
            ("ticket_comment", {"ticket_id": alice_task, "text": "Agenda: see attached"}),
            ("ticket_update", {"ticket_id": alice_task, "title": "Agenda (done)"}),
            ("ticket_link_session", {"ticket_id": alice_task}),
            ("ticket_create", {"title": "Agenda follow-up", "related_ids": [alice_task]}),
            ("ticket_create", {"title": "Agenda follow-up", "source_ticket_id": alice_task}),
            ("artifact_save", {"ticket_id": alice_task, "filename": "a.txt", "content": "x"}),
        ]:
            failed, text = await _call(client, worker, tool, parse_json=False, **arguments)
            assert failed and text == WORKER_OTHER_TICKET, (tool, text)
        after = tickets.get_ticket(project_id, alice_task)
        assert after is not None and after.title == before.title
        warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert len(warnings) == 6 and all(alice_task in r.getMessage() for r in warnings)

        # Reads stay unscoped: the worker still sees the whole board.
        failed, got = await _call(client, worker, "ticket_get", ticket_id=alice_task)
        assert not failed and got["id"] == alice_task
    finally:
        for stop in unregister:
            stop()


async def test_a_ticket_a_worker_files_is_requested_by_its_person(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        project_id = await _shared_agent(client, db_uri)
        bob = _session(db_uri, project_id, BOB)
        bob_task = await _task(client, bob, "Book the offsite venue")
        failed, sub_task = await _call(
            client, bob, "ticket_create", title="Venue shortlist", related_ids=[bob_task]
        )
        assert not failed, sub_task
        tickets = SqlAlchemyProjectTicketStore(db_uri)

        # A worker on the task, and one on the task's sub-task, both file for Bob.
        for worked in (bob_task, sub_task["id"]):
            worker = worker_for(db_uri, project_id, worked)
            failed, filed = await _call(
                client, worker, "ticket_create", title=f"Call the venue ({worked[:6]})"
            )
            assert not failed, filed
            stored = tickets.get_ticket(project_id, filed["id"])
            assert stored is not None
            assert stored.requested_by == BOB, (worked, stored.requested_by)
            assert bob_task in stored.related_ids

        # So Bob's chat sees what the workers filed, and its listing shows them.
        failed, page = await _call(client, bob, "ticket_list")
        assert not failed, page
        titles = {item["title"] for item in page["data"]}
        assert sum(title.startswith("Call the venue") for title in titles) == 2
    finally:
        for stop in unregister:
            stop()


async def test_a_worker_on_no_ones_task_writes_only_its_own_ticket(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        project_id = await _shared_agent(client, db_uri)
        lead = _session(db_uri, project_id, ALICE, role=True)
        failed, chore = await _call(client, lead, "ticket_create", title="Tidy the board")
        assert not failed, chore
        failed, other = await _call(client, lead, "ticket_create", title="Archive old files")
        assert not failed, other
        worker = worker_for(db_uri, project_id, chore["id"])

        failed, receipt = await _call(
            client, worker, "ticket_comment", ticket_id=chore["id"], text="Tidied"
        )
        assert not failed, receipt
        failed, text = await _call(
            client, worker, "ticket_comment", parse_json=False, ticket_id=other["id"], text="x"
        )
        assert failed and text == WORKER_OTHER_TICKET
        # Reshaping the board would move other people's tickets.
        failed, text = await _call(
            client,
            worker,
            "stages_set",
            parse_json=False,
            stages=[{"id": "open", "name": "Ready"}],
        )
        assert failed and text == WORKER_OTHER_TICKET
        # A role session not started for one ticket (the coordinator) stays unscoped.
        failed, receipt = await _call(
            client, lead, "ticket_comment", ticket_id=other["id"], text="Archived"
        )
        assert not failed, receipt
    finally:
        for stop in unregister:
            stop()


async def test_the_back_office_is_told_its_filed_work_starts_on_its_own(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        project_id = await _shared_agent(client, db_uri)
        bob = _session(db_uri, project_id, BOB)
        task = await _task(client, bob, "Book the offsite venue")
        office = worker_for(db_uri, project_id, task, role=BACK_OFFICE_IDENTITY_UUID)
        failed, role = await _call(
            client, office, "identity_create", name="Venue scout", instructions="Find venues."
        )
        assert not failed, role
        failed, filed = await _call(
            client,
            office,
            "ticket_create",
            title="Shortlist venues",
            labels=[{"key": "assignee", "value": role["id"]}],
            related_ids=[task],
        )
        assert not failed, filed

        # Starting the role itself would repeat the board's start, and a failed one
        # reads as the work failing while the ticket's worker runs: it's refused.
        failed, text = await _call(
            client, office, "identity_session", parse_json=False, identity_id=role["id"]
        )
        assert failed and text == BACK_OFFICE_STARTS_NO_SESSIONS
        # Another role's worker isn't held to that.
        worker = worker_for(db_uri, project_id, task)
        failed, text = await _call(
            client, worker, "identity_session", parse_json=False, identity_id=role["id"]
        )
        assert text != BACK_OFFICE_STARTS_NO_SESSIONS
    finally:
        for stop in unregister:
            stop()


async def test_the_back_office_files_its_work_under_its_task_in_the_same_call(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        project_id = await _shared_agent(client, db_uri)
        bob = _session(db_uri, project_id, BOB)
        task = await _task(client, bob, "Book the offsite venue")
        office = worker_for(db_uri, project_id, task, role=BACK_OFFICE_IDENTITY_UUID)
        tickets = SqlAlchemyProjectTicketStore(db_uri)

        # The work ticket is the task's child the moment it exists; no placing call follows.
        failed, filed = await _call(client, office, "ticket_create", title="Shortlist venues")
        assert not failed, filed
        family = tickets.get_family(project_id, filed["id"])
        assert family is not None and family.parent is not None
        assert family.parent.ticket_id == task
        task_family = tickets.get_family(project_id, task)
        assert task_family is not None
        assert [child.ticket_id for child in task_family.children] == [filed["id"]]

        # Naming another parent is honored, and an unknown one refuses the whole filing.
        other = await _task(client, bob, "Book the band")
        failed, moved = await _call(
            client, office, "ticket_create", title="Book a DJ", parent_ticket_id=other
        )
        assert not failed, moved
        family = tickets.get_family(project_id, moved["id"])
        assert family is not None and family.parent is not None
        assert family.parent.ticket_id == other
        failed, _problem = await _call(
            client, office, "ticket_create", title="Ghost", parent_ticket_id=uuid.uuid4().hex
        )
        assert failed
    finally:
        for stop in unregister:
            stop()


async def test_a_task_worker_that_is_not_the_back_office_files_no_child_by_default(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        project_id = await _shared_agent(client, db_uri)
        bob = _session(db_uri, project_id, BOB)
        task = await _task(client, bob, "Book the offsite venue")
        worker = worker_for(db_uri, project_id, task)
        failed, filed = await _call(client, worker, "ticket_create", title="Stray follow-up")
        assert not failed, filed
        family = SqlAlchemyProjectTicketStore(db_uri).get_family(project_id, filed["id"])
        assert family is not None and family.parent is None
    finally:
        for stop in unregister:
            stop()
