"""A board's memory save lands on its first try when what it means is clear.

The shapes here are the ones agents sent and got refused for: a role named by its name
instead of its key, a worker saving its checkpoint or notes under its role, the
argument shape of a person's own memory tool, and a ticket cited where it can't be.
Runs through the real server app, as tests/server/test_omni_agent_memory.py does.
"""

from __future__ import annotations

from typing import Any

import pytest

from omnigent.factory.beta.agent_memory import NO_ONES_TASK
from omnigent.factory.beta.memory import working_state_path
from omnigent.factory.beta.tools import DESCRIPTION_DROPPED, MEMORY_SOURCE_SHAPE
from omnigent.factory.share_provider import SqlProjectShareProvider
from omnigent.factory.ticket_store import EventActor, SqlAlchemyProjectTicketStore
from omnigent.server.auth import LEVEL_EDIT
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    client_for,  # noqa: F401
)
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_memory import _personal, _shared, _worker
from tests.server.test_omni_agent_scope import _session, _shared_agent, _task
from tests.server.test_omni_agent_sessions import _register

pytestmark = pytest.mark.asyncio

_LATER = "carol@example.com"


def _role_id(client: Any, project_id: str, name: str) -> str:
    page = client._transport.app.state.factory.identities.list_identities(project_id)
    return next(identity.id for identity in page.items if identity.name == name)


async def test_a_worker_saves_under_its_role_name_into_its_own_ticket(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        project_id = await _shared_agent(client, db_uri)
        _personal(client, db_uri)
        memory = _shared(client, project_id)
        task = await _task(client, _session(db_uri, project_id, ALICE), "Design the templates")
        worker = _worker(
            client, db_uri, project_id, task, name="Email Designer", ticket_worker=True
        )
        role = _role_id(client, project_id, "Email Designer")
        checkpoint = working_state_path(role, task)

        # The role's name, spaces and case aside, or its key: both are its own checkpoint.
        for path in (
            "/identities/Email Designer/working-state",
            f"/identities/{role}/working-state",
        ):
            failed, text = await _call(
                client, worker, "memory_write", parse_json=False, path=path, text="Step 2 of 4."
            )
            assert not failed and text == f"Memory saved at {checkpoint}.", (path, text)
        assert memory.read(checkpoint)["text"] == "Step 2 of 4."
        assert memory.read(f"/identities/{role}/working-state") is None

        # Its notes, named in full or relative, are kept with its ticket.
        folder = checkpoint.removesuffix("/working-state")
        for path in ("/identities/email designer/base-layout", "gotchas/previews"):
            failed, text = await _call(
                client, worker, "memory_write", parse_json=False, path=path, text="A note."
            )
            assert not failed and text.startswith(f"Memory saved at {folder}/"), (path, text)

        # Another role's area stays refused, by name or by key.
        _worker(client, db_uri, project_id, None, name="Copywriter")
        other = _role_id(client, project_id, "Copywriter")
        for path in ("/identities/Copywriter/notes", f"/identities/{other}/notes"):
            failed, text = await _call(
                client, worker, "memory_write", parse_json=False, path=path, text="Not mine."
            )
            assert failed and "Only /project and this session's own ticket" in text, (path, text)
        assert memory.read(f"/identities/{other}/notes") is None
        assert memory.read("/identities/Copywriter/notes") is None

    finally:
        for undo in unregister:
            undo()


async def test_a_save_in_a_persons_own_memory_shape_lands_on_the_board(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        project_id = await _shared_agent(client, db_uri)
        _personal(client, db_uri)
        memory = _shared(client, project_id)
        tickets = SqlAlchemyProjectTicketStore(db_uri)
        task = await _task(client, _session(db_uri, project_id, ALICE), "Fix the fork checks")
        number = tickets.get_ticket(project_id, task).number
        worker = _worker(client, db_uri, project_id, task, name="Engineer", ticket_worker=True)

        # `content` is the text, `description` is dropped and said so, and a task's
        # number is a ticket source; the Manager's own task shares it at once.
        failed, text = await _call(
            client,
            worker,
            "memory_write",
            parse_json=False,
            path="/project/gotchas/fork-checks",
            content="Fork PRs get no secrets, so their checks start without them.",
            description="Fork PR checks",
            source=f"T-{number}",
        )
        assert not failed and text.startswith("Memory saved for everyone"), text
        assert text.endswith(DESCRIPTION_DROPPED), text
        entry = memory.read("/project/gotchas/fork-checks")
        assert entry["text"].startswith("Fork PRs get no secrets")
        assert entry["source"]["kind"] == "ticket"

        # `#N` usually means a pull request, so it isn't read as a ticket.
        failed, text = await _call(
            client,
            worker,
            "memory_write",
            parse_json=False,
            path="/project/gotchas/pr-form",
            text="Something.",
            source="#12",
        )
        assert failed and text == f"Refused: {MEMORY_SOURCE_SHAPE}", text
        assert memory.read("/project/gotchas/pr-form") is None
    finally:
        for undo in unregister:
            undo()


async def test_a_ticket_no_one_owns_isnt_shared_and_the_refusal_names_where_it_fits(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        project_id = await _shared_agent(client, db_uri)
        _personal(client, db_uri)
        memory = _shared(client, project_id)
        tickets = SqlAlchemyProjectTicketStore(db_uri)
        task = await _task(client, _session(db_uri, project_id, ALICE), "Any task")
        stage = tickets.get_ticket(project_id, task).stage_id
        plain = tickets.create_ticket(
            project_id, title="Board chore", description="", stage_id=stage, actor=EventActor()
        )
        coordinator = _worker(client, db_uri, project_id, None, name="Coordinator")
        role = _role_id(client, project_id, "Coordinator")

        failed, text = await _call(
            client,
            coordinator,
            "memory_write",
            parse_json=False,
            path="/project/resources/chore",
            text="The chore runs nightly.",
            source={"kind": "ticket", "ref": plain.id},
        )
        own = f"/identities/{role}/resources/chore"
        assert failed and text.startswith(f"Refused: {NO_ONES_TASK}"), text
        assert f"write it to {own} with no `source`" in text, text
        assert memory.read("/project/resources/chore") is None

        # The path it names works on the next try.
        failed, text = await _call(
            client,
            coordinator,
            "memory_write",
            parse_json=False,
            path=own,
            text="The chore runs nightly.",
        )
        assert not failed and text == f"Memory saved at {own}.", text

        # Someone who joins later without managing the agent finds nothing shared from it.
        project = SqlAlchemyProjectStore(db_uri).get(project_id, user_id=ALICE)
        assert project is not None
        SqlProjectShareProvider(db_uri).grant(project, _LATER, LEVEL_EDIT, actor=ALICE)
        later = _session(db_uri, project_id, _LATER)
        failed, text = await _call(
            client, later, "memory_read", parse_json=False, path="/project/resources/chore"
        )
        assert "nightly" not in text, text
        failed, text = await _call(
            client, later, "memory_search", parse_json=False, query="nightly"
        )
        assert '"path": "/project/' not in text, text
    finally:
        for undo in unregister:
            undo()
