"""A ticket worker's checkpoint loads only in its own ticket's sessions, through the real app.

Two workers of one role, each on its own ticket, save and read checkpoints through the
memory tools, and the startup text each one launches with shows only its own. A
role-level checkpoint saved before them stays with long-lived sessions.
"""

from __future__ import annotations

from typing import Any

import pytest

from omnigent.factory import tickets
from omnigent.factory.beta.memory import ProjectMemory
from omnigent.factory.beta.tools import BetaToolProvider
from omnigent.factory.instructions import FactoryInstructionsProvider
from omnigent.factory.ticket_workers import TicketWorkers, open_ticket_worker
from omnigent.runner.session_init_protocol import (
    build_runner_session_init_payload,
    parse_runner_session_init_envelope,
)
from omnigent.server.session_instructions import (
    register_session_instructions_provider,
    with_session_instructions,
)
from omnigent.stores.conversation_store import PROJECT_IDENTITY_LABEL_KEY
from tests.server.routes.test_factory_identity_sessions import client_for  # noqa: F401
from tests.server.test_factory_ticket_workers import _board, _caller, _settled

pytestmark = pytest.mark.asyncio

LEGACY = "Role-wide checkpoint from before tickets had their own."
ON_A = "Waiting on the certificate review for ticket A."
ON_B = "Booking confirmed for ticket B; nothing else pending."


async def _startup_text(factory: Any, session: Any) -> str:
    unregister = register_session_instructions_provider(FactoryInstructionsProvider(factory))
    try:
        payload = await with_session_instructions(
            build_runner_session_init_payload(session, server_version="test"), session
        )
    finally:
        unregister()
    initialized = parse_runner_session_init_envelope(payload)
    assert initialized is not None
    return initialized.session_instructions


async def test_a_ticket_workers_checkpoint_loads_only_on_its_own_ticket(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """A worker's checkpoint stays on its ticket; the role's legacy one stays role-wide."""
    client = client_for("factory")
    app, project_id, role_id, _turns = await _board(client, db_uri, agent=True)
    factory = app.state.factory
    factory.start_beta_hooks()
    workers = TicketWorkers(app, factory)
    workers.start()
    assigned = [{"key": "assignee", "value": role_id}]
    first = tickets.create_ticket(
        factory, _caller(app, project_id), title="Renew the cert", labels=assigned
    )
    second = tickets.create_ticket(
        factory, _caller(app, project_id), title="Book the room", labels=assigned
    )
    await _settled(workers)
    project = factory.project(project_id)
    worker_a = open_ticket_worker(factory, project, first["id"], role_id)
    worker_b = open_ticket_worker(factory, project, second["id"], role_id)
    assert worker_a is not None and worker_b is not None
    memory = ProjectMemory(factory.beta, project_id)
    role_path = f"/identities/{role_id}/working-state"
    memory.write(role_path, LEGACY)
    tools = BetaToolProvider(factory)
    ticket_a_path = f"/identities/{role_id}/tickets/{first['id']}/working-state"

    # Worker A's role-path checkpoint is saved on its own ticket, not the role's.
    saved = await tools.call(
        worker_a, "memory_write", {"path": "working-state", "text": ON_A}, None
    )
    assert not saved.get("isError"), saved
    assert memory.read(ticket_a_path)["text"] == ON_A
    assert memory.read(role_path)["text"] == LEGACY

    # A new worker of the same role on ticket B sees neither A's checkpoint nor the legacy one.
    assert ON_A not in await _startup_text(factory, worker_b)
    assert LEGACY not in await _startup_text(factory, worker_b)
    # Its shortcut path resolves to its own ticket's entry, which is still empty.
    read_b = await tools.call(worker_b, "memory_read", {"path": "working-state"}, None)
    assert read_b["result"]["output"].endswith("Memory entry not found.")
    # Another ticket's entry is refused by path, and search skips it.
    refused = await tools.call(worker_b, "memory_read", {"path": ticket_a_path}, None)
    assert refused.get("isError"), refused
    found = await tools.call(worker_b, "memory_search", {"query": "certificate"}, None)
    assert "certificate review" not in found["result"]["output"]

    # Worker B's checkpoint stays on ticket B; A's startup keeps A's.
    saved_b = await tools.call(
        worker_b, "memory_write", {"path": "working-state", "text": ON_B}, None
    )
    assert not saved_b.get("isError"), saved_b
    text_a = await _startup_text(factory, worker_a)
    assert ON_A in text_a and ON_B not in text_a and LEGACY not in text_a
    text_b = await _startup_text(factory, worker_b)
    assert ON_B in text_b and ON_A not in text_b

    # A long-lived session of the role still loads the role-wide checkpoint.
    conversations = factory.conversation_store
    lead_session = conversations.create_conversation(
        project_id=project_id,
        agent_id=worker_a.agent_id,
        labels={PROJECT_IDENTITY_LABEL_KEY: role_id},
    )
    assert factory.identities.set_active_session(
        project_id, role_id, lead_session.id, expected=None
    )
    role_text = await _startup_text(factory, conversations.get_conversation(lead_session.id))
    assert LEGACY in role_text and ON_A not in role_text and ON_B not in role_text
