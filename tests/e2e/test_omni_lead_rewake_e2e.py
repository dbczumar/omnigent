"""E2E: a coordinator left on a host that dropped is started fresh and takes its new ticket.

A real ``omnigent server`` and host, with a scripted model. An agent's coordinator (its
Lead) ended its last turn on a host drop: its session still names that host and reads
idle, so it looks healthy, and the wake for a ticket filed for it is held for a host that
never comes back. With no further prompting the server's failure watch wakes it, sees the
wake go unanswered, retires that session and starts the Lead fresh on the live host. The
new session hands the ticket to a worker role, and a worker starts on it.
"""

from __future__ import annotations

import json
import time
import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest
import sqlalchemy as sa
import yaml

from omnigent.db.db_models import SqlProjectTicket
from omnigent.factory.assignees import ASSIGNEE_LABEL, identity_assignee
from omnigent.factory.identity_store import (
    LEAD_IDENTITY_UUID,
    SqlAlchemyProjectIdentityStore,
    identity_key,
)
from omnigent.factory.stall import assignee_role
from omnigent.factory.ticket_store import SqlAlchemyProjectTicketStore
from omnigent.factory.ticket_workers import TICKET_WORKER_LABEL_KEY
from omnigent.server.auth import LEVEL_OWNER
from omnigent.stores.conversation_store import PROJECT_IDENTITY_LABEL_KEY
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.permission_store.sqlalchemy_store import SqlAlchemyPermissionStore
from tests._helpers.polling import poll_until
from tests._helpers.server_runner import server_runner
from tests._helpers.session import bundle_files, post_session_bundle
from tests.e2e.conftest import configure_mock_llm

_TITLE = "Rotate the signing keys"
_WORKER_ROLE = "Builder"
_LEAD_MODEL = "mock-lead-rewake"
_RESTART_LINE = "The coordinator wasn't running, so it was started again."
#: Past the watch's backlog wait, so a pass needn't sit out a minute before the wake.
_BACKDATE_S = 5 * 60


def _spec(mock: str, name: str, model: str) -> dict[str, Any]:
    return {
        "name": name,
        "prompt": "Reply briefly.",
        "executor": {
            "harness": "openai-agents",
            "model": model,
            "auth": {"type": "api_key", "api_key": "mock-key", "base_url": f"{mock}/v1"},
        },
    }


def _ok(response: httpx.Response) -> Any:
    assert response.status_code in (200, 201), (response.request.url, response.text)
    return response.json()


def _lead_on_a_dropped_host(db_uri: str, board: str, owner: str, agent_id: str) -> str:
    """The Lead's session, idle and bound to a host that is gone, as a host drop leaves it."""
    conversations = SqlAlchemyConversationStore(db_uri)
    lead = conversations.create_conversation(
        title="Lead",
        agent_id=agent_id,
        project_id=board,
        labels={PROJECT_IDENTITY_LABEL_KEY: LEAD_IDENTITY_UUID},
    )
    permissions = SqlAlchemyPermissionStore(db_uri)
    permissions.ensure_user(owner)
    permissions.grant(owner, lead.id, LEVEL_OWNER)
    conversations.set_host_id(lead.id, uuid.uuid4().hex, workspace="/work/lead")
    assert SqlAlchemyProjectIdentityStore(db_uri).set_active_session(
        board, LEAD_IDENTITY_UUID, lead.id
    ), "the Lead identity is missing"
    return lead.id


def _backdate(db_uri: str, ticket_id: str, seconds: int) -> None:
    engine = sa.create_engine(db_uri)
    try:
        with engine.begin() as connection:
            connection.execute(
                sa.update(SqlProjectTicket)
                .where(SqlProjectTicket.id == ticket_id)
                .values(updated_at=int(time.time()) - seconds)
            )
    finally:
        engine.dispose()


@pytest.mark.timeout(660)
async def test_a_lead_left_on_a_dropped_host_is_started_fresh_and_hands_off_a_new_ticket(
    tmp_path: Path, isolated_mock_llm_server_url: str
) -> None:
    mock = isolated_mock_llm_server_url
    env = {
        "OMNIGENT_FEATURES": "factory,memory",
        "OPENAI_API_KEY": "mock-key",
        "OPENAI_BASE_URL": f"{mock}/v1",
        "OMNIGENT_SKIP_ONBOARD": "1",
        "OMNIGENT_NO_UPDATE_CHECK": "1",
        "OMNIGENT_DISABLE_CATALOG_LOOKUP": "1",
    }
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    with server_runner(tmp_path / "stack", workspace=workspace, server_env=env) as stack:
        stack.start_host(env=env, cwd=workspace)
        db_uri = stack.database_uri
        with httpx.Client(base_url=stack.base_url, timeout=60, trust_env=False) as owner:
            poll_until(
                lambda: any(
                    host.get("status") == "online"
                    for host in owner.get("/v1/hosts").json().get("hosts", [])
                ),
                timeout_s=45,
            )

            def upload(name: str, model: str) -> str:
                created = post_session_bundle(
                    owner.post,
                    "/v1/sessions",
                    bundle_files(
                        {"agent.yaml": yaml.safe_dump(_spec(mock, name, model)).encode()}
                    ),
                    metadata={"host_id": stack.host_id, "workspace": str(workspace)},
                )
                assert created.status_code in (200, 201), created.text
                return _ok(owner.get(f"/v1/sessions/{created.json()['session_id']}"))["agent_id"]

            agent_id = upload("lead-rewake-worker", "gpt-4o")
            # Its own model, so the back office, also started on this board, can't take the
            # Lead's scripted hand-off.
            lead_agent_id = upload("lead-rewake-lead", _LEAD_MODEL)
            made = _ok(owner.post("/v1/omni-agents", json={"name": "Key desk"}))
            board = _ok(owner.post(f"/v1/omni-agents/{made['id']}/activate"))["id"]
            # The board's roles run the scripted agent on the live host.
            project = _ok(owner.get(f"/v1/projects/{board}"))
            config = {
                **project["config"],
                "host_id": stack.host_id,
                "workspace": str(workspace),
                "agent_id": agent_id,
            }
            _ok(owner.patch(f"/v1/projects/{board}", json={"config": config}))
            person = next(
                row["owner"]
                for row in _ok(owner.get("/v1/omni-agents"))["data"]
                if row["id"] == made["id"]
            )
            identities = SqlAlchemyProjectIdentityStore(db_uri)
            builder = identities.create_identity(
                board, actor_user_id=person, name=_WORKER_ROLE, agent_id=agent_id
            )
            assert identities.update_identity(
                board, LEAD_IDENTITY_UUID, actor_user_id=person, agent_id=lead_agent_id
            )
            stale = _lead_on_a_dropped_host(db_uri, board, person, lead_agent_id)

            filed_at = time.monotonic()
            ticket = _ok(
                owner.post(
                    f"/v1/projects/{board}/tickets",
                    json={
                        "title": _TITLE,
                        "labels": [
                            {"key": ASSIGNEE_LABEL, "value": identity_assignee(LEAD_IDENTITY_UUID)}
                        ],
                    },
                )
            )
            ticket_id = ticket["id"]
            # The fresh Lead hands the ticket to the worker role, as its guidance says.
            configure_mock_llm(
                mock,
                [
                    {
                        "tool_calls": [
                            {
                                "type": "function_call",
                                "name": "_omnigent_factory__ticket_update",
                                "arguments": json.dumps(
                                    {
                                        "ticket_id": ticket_id,
                                        "add_labels": [
                                            {"key": ASSIGNEE_LABEL, "value": _WORKER_ROLE}
                                        ],
                                    }
                                ),
                            }
                        ]
                    },
                    {"text": f"Handed it to {_WORKER_ROLE}."},
                ],
                key=_LEAD_MODEL,
                required_tools=["_omnigent_factory__ticket_update"],
            )

            conversations = SqlAlchemyConversationStore(db_uri)
            # The new ticket's wake is taken for the stale session and held for its host.
            poll_until(
                lambda: any(
                    ticket_id in item.data.model_dump_json()
                    for item in conversations.list_pending_inputs(stale)
                ),
                timeout_s=60,
            )
            _backdate(db_uri, ticket_id, _BACKDATE_S)

            tickets = SqlAlchemyProjectTicketStore(db_uri)

            def fresh_lead() -> str | None:
                lead = identities.get_identity(board, LEAD_IDENTITY_UUID)
                active = lead.active_session_id if lead is not None else None
                return active if active not in (None, stale) else None

            def worker() -> str | None:
                page = tickets.ticket_sessions(board, ticket_id, limit=50, newest_first=True)
                for link in page.items:
                    session = conversations.get_conversation(link.session_id)
                    if (
                        session is not None
                        and not session.archived
                        and session.labels.get(TICKET_WORKER_LABEL_KEY) == ticket_id
                        and session.labels.get(PROJECT_IDENTITY_LABEL_KEY) == builder.id
                        and session.host_id == stack.host_id
                    ):
                        return session.id
                return None

            # A minute's timer, then a minute's grace for the wake, then the start.
            poll_until(lambda: worker() is not None, timeout_s=360)
            to_worker_s = time.monotonic() - filed_at

            old = conversations.get_conversation(stale)
            assert old is not None and old.archived, "the stale Lead session wasn't retired"
            lead_id = fresh_lead()
            assert lead_id is not None, "no new Lead session is active"
            lead = conversations.get_conversation(lead_id)
            assert lead is not None and not lead.archived
            assert lead.host_id == stack.host_id, lead.host_id
            assert lead.labels.get(PROJECT_IDENTITY_LABEL_KEY) == LEAD_IDENTITY_UUID

            stored = tickets.get_ticket(board, ticket_id)
            assert stored is not None
            assigned = assignee_role(stored.labels)
            assert identity_key(assigned) != LEAD_IDENTITY_UUID, stored.labels
            events = tickets.list_events(board, ticket_id, limit=100).items
            assert any(_RESTART_LINE in json.dumps(event.payload) for event in events), events
            # The hand-off came from the fresh Lead, not from any other role.
            assert any(
                event.kind == "updated"
                and event.actor.session_id == lead_id
                and builder.id in json.dumps(event.payload)
                for event in events
            ), events
            # Measured at about 120s from filing to the worker starting: two watch passes.
            assert to_worker_s < 360, f"the worker started {to_worker_s:.0f}s after filing"
