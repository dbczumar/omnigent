"""A task the person said not to start yet stays unstarted until they say go, on a real server.

Runs like the back-office test: a real server, no LLM, and each session calling the Factory
tool gateway the way its tool bridge does. The front lead records a task with
``wait_for_go``; no back-office worker starts for it, even when the ticket is written to
again. Removing its wait, as the chat does when the person says go, starts one.
"""

from __future__ import annotations

import time

from omnigent.factory.identity_store import BACK_OFFICE_IDENTITY_UUID
from omnigent.factory.ticket_store import SqlAlchemyProjectTicketStore
from omnigent.factory.ticket_workers import TICKET_WORKER_LABEL_KEY
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from tests.e2e.test_omni_agent_back_office_e2e import _json, _worker
from tests.e2e.test_omni_agent_mandate_history_e2e import (
    Server,
    _session_in,
    server,  # noqa: F401
)
from tests.e2e.test_omni_agent_roles_e2e import _tool

# Long enough for a reconcile the ticket write scheduled to have started a worker.
_SETTLE_S = 3.0


def _workers(served: Server, project_id: str, ticket_id: str) -> list[str]:
    links = SqlAlchemyProjectTicketStore(served.db_uri)
    conversations = SqlAlchemyConversationStore(served.db_uri)
    page = links.ticket_sessions(project_id, ticket_id, limit=50, newest_first=True)
    found = []
    for link in page.items:
        session = conversations.get_conversation(link.session_id)
        if session is not None and session.labels.get(TICKET_WORKER_LABEL_KEY) == ticket_id:
            found.append(session.id)
    return found


def test_a_task_held_until_go_starts_no_worker_until_its_wait_is_removed(
    server: Server,  # noqa: F811
) -> None:
    created = server.http.post(
        "/v1/projects",
        json={
            "name": "Omni",
            "config": {
                "omni_agent": {"v": 1, "instructions": "Write short poems for me."},
                "host_type": "managed",
            },
        },
    )
    assert created.status_code == 200, created.text
    agent = created.json()["id"]
    activated = server.http.post(f"/v1/omni-agents/{agent}/activate")
    assert activated.status_code == 200, activated.text

    front = _session_in(server, agent)
    receipt = _json(
        _tool(
            server,
            front,
            "omni_task_record",
            title="Write a one-line haiku about tea",
            details="Don't start this yet; wait until I say go.",
            wait_for_go=True,
        )
    )
    task = receipt["id"]
    assert "won't start until you say go" in receipt["reply"]
    filed = _json(_tool(server, front, "ticket_get", ticket_id=task))
    assert {label["key"]: label["value"] for label in filed["labels"]}["waiting"] == "go"

    # Another write to the ticket wakes the worker reconcile, as sweeps and comments do.
    time.sleep(_SETTLE_S)
    _tool(server, front, "ticket_comment", ticket_id=task, text="Still holding for the person.")
    time.sleep(_SETTLE_S)
    assert _workers(server, agent, task) == []
    held = _json(_tool(server, front, "ticket_get", ticket_id=task))
    assert held["stage_id"] == filed["stage_id"]

    # The person says go: the chat removes the wait, and the back office picks it up.
    _tool(server, front, "ticket_update", ticket_id=task, remove_labels=["waiting"])
    assert _worker(server, agent, task, BACK_OFFICE_IDENTITY_UUID)
