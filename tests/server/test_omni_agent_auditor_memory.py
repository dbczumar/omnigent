"""The auditor's shared memory writes are held to its guardrails.

Runs through the real server app's Factory MCP gateway. Alice owns the agent and saved
an entry herself; the auditor is the session working as the agent's reserved auditor role.
"""

from __future__ import annotations

from typing import Any

import pytest

from omnigent.factory.beta.agent_memory import person_source
from omnigent.factory.beta.memory import ProjectMemory
from omnigent.factory.ticket_store import SqlAlchemyProjectTicketStore
from omnigent.omni_agents import audit_gate
from omnigent.planes.project_records import AUDITOR_IDENTITY_UUID
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from omnigent.stores.conversation_store import PROJECT_IDENTITY_LABEL_KEY
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    client_for,  # noqa: F401
)
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_auditor_mandate import _auditor
from tests.server.test_omni_agent_scope import _session, _shared_agent, _task
from tests.server.test_omni_agent_sessions import _register

pytestmark = pytest.mark.asyncio

CI = {"kind": "ci_run", "ref": "run 42"}


async def _write(client: Any, session: dict[str, str], path: str, text: str, **more: Any) -> Any:
    return await _call(
        client, session, "memory_write", parse_json=False, path=path, text=text, **more
    )


async def _auditor_on_alices_task(client: Any, db_uri: str, project_id: str) -> dict[str, str]:
    """The auditor's session, working on a task for Alice, a Manager: her rights would let
    a role replace anyone's shared entry."""
    task_id = await _task(client, _session(db_uri, project_id, ALICE), "Check the CI notes")
    auditor = _auditor(db_uri, project_id)
    SqlAlchemyProjectTicketStore(db_uri).link_session(
        project_id, task_id, auditor[ORCHESTRATION_SOURCE_HEADER]
    )
    return auditor


async def test_the_auditor_adds_shared_lessons_but_leaves_a_persons(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        project_id = await _shared_agent(client, db_uri)
        factory = client._transport.app.state.factory
        memory = ProjectMemory(factory.beta, project_id)
        memory.write("/project/gotchas/ci", "The large pool halves CI time.", person_source(ALICE))
        auditor = await _auditor_on_alices_task(client, db_uri, project_id)

        # Alice saved this entry, so the auditor can neither replace nor delete it.
        failed, text = await _write(
            client, auditor, "/project/gotchas/ci", "The small pool is enough.", source=CI
        )
        assert failed and text.startswith("Refused: A person saved this entry"), text
        failed, text = await _call(
            client, auditor, "memory_delete", parse_json=False, path="/project/gotchas/ci"
        )
        assert failed and text.startswith("Refused: A person saved this entry"), text
        entry = memory.read("/project/gotchas/ci")
        assert entry is not None and entry["text"] == "The large pool halves CI time."

        # A shared lesson rests on a source everyone can open, in plain words.
        for path, text_, more in (
            ("/project/gotchas/deploys", "Deploys go out on Tuesdays.", {}),
            ("/project/gotchas/deploys", "Read tools.py before deploying.", {"source": CI}),
            (
                "/project/gotchas/deploys",
                "Deploys go out on Tuesdays.",
                {"source": {"kind": "ticket", "ref": "a task"}},
            ),
        ):
            failed, text = await _write(client, auditor, path, text_, **more)
            assert failed and text.startswith("Refused: ") and "Refused" not in text[9:], (
                text_,
                more,
                text,
            )
        assert memory.read("/project/gotchas/deploys") is None

        # Its own lesson goes in, and it may correct or delete it later.
        failed, text = await _write(
            client, auditor, "/project/gotchas/deploys", "Deploys go out on Tuesdays.", source=CI
        )
        assert not failed and text.startswith("Memory saved for everyone"), text
        failed, text = await _write(
            client, auditor, "/project/gotchas/deploys", "Deploys go out on Wednesdays.", source=CI
        )
        assert not failed and text.startswith("Memory saved for everyone"), text
        failed, text = await _call(
            client, auditor, "memory_delete", parse_json=False, path="/project/gotchas/deploys"
        )
        assert not failed and text == "Memory deleted.", text
    finally:
        for stop in unregister:
            stop()


async def test_the_auditors_write_is_checked_again_on_the_entry_it_saves_over(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        project_id = await _shared_agent(client, db_uri)
        factory = client._transport.app.state.factory
        memory = ProjectMemory(factory.beta, project_id)
        auditor = await _auditor_on_alices_task(client, db_uri, project_id)
        memory.write("/project/gotchas/ci", "The large pool halves CI time.", person_source(ALICE))
        # The tool reads the entry before saving. Answering that read with no entry stands
        # in for Alice's save landing between the read and the auditor's save.
        monkeypatch.setattr(ProjectMemory, "read", lambda _self, _path: None)

        failed, text = await _write(
            client, auditor, "/project/gotchas/ci", "The small pool is enough.", source=CI
        )
        assert failed and text.startswith("Refused: A person saved this entry"), text
        monkeypatch.undo()
        entry = memory.read("/project/gotchas/ci")
        assert entry is not None and entry["text"] == "The large pool halves CI time."
    finally:
        for stop in unregister:
            stop()


async def test_a_session_working_as_the_auditor_counts_when_it_isnt_the_active_one(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        project_id = await _shared_agent(client, db_uri)
        factory = client._transport.app.state.factory
        _auditor(db_uri, project_id)
        # A ticket's open worker carries its role's label but isn't the role's active
        # session; what it may change still follows its role.
        worker = _session(db_uri, project_id, ALICE)
        session_id = worker[ORCHESTRATION_SOURCE_HEADER]
        SqlAlchemyConversationStore(db_uri).set_labels(
            session_id, {PROJECT_IDENTITY_LABEL_KEY: AUDITOR_IDENTITY_UUID}
        )
        conversation = SqlAlchemyConversationStore(db_uri).get_conversation(session_id)
        assert factory.session_identity(session_id, project_id) is None
        caller = audit_gate.audit_caller_of(factory, project_id, conversation)
        assert caller is not None and caller.kind == "auditor"
        # Anyone else's session is left to the agent's normal rules.
        alice = SqlAlchemyConversationStore(db_uri).get_conversation(
            _session(db_uri, project_id, ALICE)[ORCHESTRATION_SOURCE_HEADER]
        )
        assert audit_gate.audit_caller_of(factory, project_id, alice) is None
    finally:
        for stop in unregister:
            stop()
