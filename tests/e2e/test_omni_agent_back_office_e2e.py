"""An Omni Agent's back office routes a task through a real server.

Runs like the mandate history test: a real server, no LLM, and each session calling the
Factory tool gateway the way its tool bridge does. The front lead records a code change
as a task; the server starts a back-office session for it, which adds the role the work
needs and files a child ticket for that role under the task, and the server starts a
worker on the child. Then the coordinator bounces a misfiled ticket to the back office
with a reason, and a back-office session starts for it.
"""

from __future__ import annotations

import json
import secrets
import time
from typing import Any

from omnigent.factory.identity_store import (
    BACK_OFFICE_IDENTITY_UUID,
    LEAD_IDENTITY_UUID,
    SqlAlchemyProjectIdentityStore,
)
from omnigent.factory.ticket_store import SqlAlchemyProjectTicketStore
from omnigent.factory.ticket_workers import TICKET_WORKER_LABEL_KEY
from omnigent.runner.identity import RUNNER_TUNNEL_TOKEN_HEADER, token_bound_runner_id
from omnigent.stores.conversation_store import PROJECT_IDENTITY_LABEL_KEY
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from tests.e2e.test_omni_agent_mandate_history_e2e import (
    Server,
    _session_in,
    server,  # noqa: F401
)
from tests.e2e.test_omni_agent_roles_e2e import _tool

_WAIT_S = 30.0


def _bound(served: Server, session_id: str) -> dict[str, str]:
    """Headers for a session the server started, bound to a runner token as a runner does."""
    token = secrets.token_urlsafe(16)
    SqlAlchemyConversationStore(served.db_uri).set_runner_id(
        session_id, token_bound_runner_id(token)
    )
    return {"X-Omnigent-Session-Id": session_id, RUNNER_TUNNEL_TOKEN_HEADER: token}


def _worker(served: Server, project_id: str, ticket_id: str, role_id: str) -> str:
    """The open session the server started from *role_id* for the ticket, once linked."""
    links = SqlAlchemyProjectTicketStore(served.db_uri)
    conversations = SqlAlchemyConversationStore(served.db_uri)
    deadline = time.monotonic() + _WAIT_S
    while True:
        page = links.ticket_sessions(project_id, ticket_id, limit=50, newest_first=True)
        for link in page.items:
            session = conversations.get_conversation(link.session_id)
            if (
                session is not None
                and session.labels.get(TICKET_WORKER_LABEL_KEY) == ticket_id
                and session.labels.get(PROJECT_IDENTITY_LABEL_KEY) == role_id
                and not session.archived
            ):
                return session.id
        if time.monotonic() > deadline:
            raise AssertionError(f"no worker from {role_id} started for {ticket_id}")
        time.sleep(0.25)


def _coordinator(served: Server, project_id: str) -> str:
    """The Lead's session, which the server starts on the board's first ticket write."""
    identities = SqlAlchemyProjectIdentityStore(served.db_uri)
    deadline = time.monotonic() + _WAIT_S
    while True:
        lead = identities.get_identity(project_id, LEAD_IDENTITY_UUID)
        if lead is not None and lead.active_session_id is not None:
            return lead.active_session_id
        if time.monotonic() > deadline:
            raise AssertionError("the coordinator didn't start")
        time.sleep(0.25)


def _json(text: str) -> Any:
    return json.loads(text)


def test_the_back_office_routes_a_task_to_a_new_role_and_takes_back_misfiled_work(
    server: Server,  # noqa: F811
) -> None:
    created = server.http.post(
        "/v1/projects",
        json={
            "name": "Omni",
            # A managed runtime, so the agent's roles start sessions with no connected host.
            "config": {
                "omni_agent": {"v": 1, "instructions": "Make code changes for me."},
                "host_type": "managed",
            },
        },
    )
    assert created.status_code == 200, created.text
    agent = created.json()["id"]
    activated = server.http.post(f"/v1/omni-agents/{agent}/activate")
    assert activated.status_code == 200, activated.text

    # The person asks Omni for a code change; the front lead records it.
    front = _session_in(server, agent)
    receipt = _json(
        _tool(server, front, "omni_task_record", title="Add a --dry-run flag to deploy.sh")
    )
    task = receipt["id"]

    # The server starts the back office on it, and it files the work for a new role.
    office = _bound(server, _worker(server, agent, task, BACK_OFFICE_IDENTITY_UUID))
    role = _json(
        _tool(
            server,
            office,
            "identity_create",
            name="Engineer",
            instructions="Make code changes in the agent's repository.",
        )
    )
    # Filed under the task in the same call, so the work is never a top-level row: the task
    # lists it as a child as soon as the ticket exists.
    child = _json(
        _tool(
            server,
            office,
            "ticket_create",
            title="Add --dry-run to deploy.sh",
            labels=[{"key": "assignee", "value": "Engineer"}],
        )
    )
    family = _json(_tool(server, office, "ticket_children", ticket_id=task))
    assert [link["ticket_id"] for link in family["children"]] == [child["id"]]
    assert (
        _json(_tool(server, office, "ticket_children", ticket_id=child["id"]))["parent"][
            "ticket_id"
        ]
        == task
    )

    # A worker from the new role starts on the child.
    assert _worker(server, agent, child["id"], role["id"])

    # A ticket outside the agent's kind of work: the coordinator bounces it with a reason.
    misfiled = _json(
        _tool(
            server,
            office,
            "ticket_create",
            title="Plan the team offsite",
            labels=[{"key": "assignee", "value": "Engineer"}],
        )
    )
    assert _worker(server, agent, misfiled["id"], role["id"])
    # The coordinator is the Lead's one long-lived session, which the server keeps running.
    coordinator = _bound(server, _coordinator(server, agent))
    _tool(
        server,
        coordinator,
        "ticket_update",
        ticket_id=misfiled["id"],
        add_labels=[{"key": "assignee", "value": f"identity:{BACK_OFFICE_IDENTITY_UUID}"}],
    )
    reason = "Not code work, so not this agent's kind: back office, please route it again."
    _tool(server, coordinator, "ticket_comment", ticket_id=misfiled["id"], text=reason)
    assert _worker(server, agent, misfiled["id"], BACK_OFFICE_IDENTITY_UUID)
    read = _json(_tool(server, office, "ticket_get", ticket_id=misfiled["id"]))
    assert reason in json.dumps(read)
