"""A worker's permission prompt reaches the failure watch's next pass on its board.

The watch's regular pass covers a few boards a minute in rotation, so on a server with
many boards one is reached only every many minutes. A prompt waits on a person, so the
server's prompt hook puts its board first on the next pass.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from typing import Any

import pytest

from omnigent.db.db_models import current_workspace_id
from omnigent.factory.assignees import project_roles
from omnigent.factory.stall import assignee_role
from omnigent.factory.ticket_workers import TICKET_WORKER_LABEL_KEY
from omnigent.omni_agents.failure_watch import PROMPT_ASK_LABEL, FailureWatch
from omnigent.stores.conversation_store import PROJECT_IDENTITY_LABEL_KEY
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    HEADERS,
    client_for,  # noqa: F401
)
from tests.server.test_omni_agent_sessions import _register
from tests.server.test_omni_failure_watch import _role_session
from tests.server.test_standing_approvals import _setup, _worker


class _Delivery:
    async def deliver(self, session_id: str, request: Any) -> bool:
        return True


@pytest.mark.asyncio
async def test_a_workers_prompt_is_seen_on_the_next_pass_whatever_the_rotation(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    app = client._transport.app
    try:
        factory = app.state.factory
        agent_id = await _setup(client, db_uri)
        worker = await _worker(client, db_uri, agent_id, ALICE)
        # Its board's roles are up, as on a working server.
        project = factory.project(agent_id, refresh_gate=False)
        roles = project_roles(factory.identities, project)
        for role in (roles.router, *roles.names):
            if role is not None:
                _role_session(db_uri, agent_id, role, placed=True)
        conversations = SqlAlchemyConversationStore(db_uri)
        ticket_id = worker.labels[TICKET_WORKER_LABEL_KEY]
        # The assignee's own worker, as the ticket's start labels it.
        ticket = factory.tickets.get_ticket(agent_id, ticket_id)
        conversations.set_labels(
            worker.id, {PROJECT_IDENTITY_LABEL_KEY: assignee_role(ticket.labels)}
        )
        conversations.set_host_id(worker.id, uuid.uuid4().hex, workspace="/work/task")
        watch = FailureWatch(factory, conversations, _Delivery())
        app.state.failure_watch = watch
        # The rotation has just passed this board, as it has most boards on a big server.
        watch._project_after = (current_workspace_id(), agent_id)

        parked = asyncio.create_task(
            client.post(
                f"/v1/sessions/{worker.id}/hooks/permission-request",
                json={"tool_name": "Bash", "tool_input": {"command": "git push origin fix"}},
                headers=HEADERS,
            )
        )
        try:
            deadline = time.monotonic() + 10
            while not (conversations.get_conversation(worker.id).pending_elicitation_count or 0):
                assert not parked.done(), parked.result().text
                assert time.monotonic() < deadline, "the prompt was never stored"
                await asyncio.sleep(0.05)
            await watch.check_once()
            ticket = factory.tickets.get_ticket(agent_id, ticket_id)
            flags = {label["key"]: label.get("value") for label in ticket.labels}
            assert PROMPT_ASK_LABEL in flags, flags
        finally:
            parked.cancel()
            with pytest.raises(asyncio.CancelledError):
                await parked
    finally:
        app.state.failure_watch = None
        for undo in unregister:
            undo()
