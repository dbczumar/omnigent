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
from omnigent.factory.stall import NEEDS_HUMAN_LABEL, assignee_role
from omnigent.factory.ticket_store import EventActor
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


@pytest.mark.asyncio
async def test_an_answered_prompt_takes_back_the_watch_question_on_the_next_pass(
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
        project = factory.project(agent_id, refresh_gate=False)
        roles = project_roles(factory.identities, project)
        for role in (roles.router, *roles.names):
            if role is not None:
                _role_session(db_uri, agent_id, role, placed=True)
        conversations = SqlAlchemyConversationStore(db_uri)
        ticket_id = worker.labels[TICKET_WORKER_LABEL_KEY]
        ticket = factory.tickets.get_ticket(agent_id, ticket_id)
        conversations.set_labels(
            worker.id, {PROJECT_IDENTITY_LABEL_KEY: assignee_role(ticket.labels)}
        )
        conversations.set_host_id(worker.id, uuid.uuid4().hex, workspace="/work/task")
        watch = FailureWatch(factory, conversations, _Delivery())
        app.state.failure_watch = watch
        board = (current_workspace_id(), agent_id)
        watch._project_after = board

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
            assert PROMPT_ASK_LABEL in _flags(factory, agent_id, ticket_id)

            rows = await client.get(
                f"/v1/factory/tasks?show=all&project={agent_id}", headers=HEADERS
            )
            assert rows.status_code == 200, rows.text
            row = next(row for row in rows.json()["data"] if row["id"] == ticket_id)
            answered = await client.post(
                f"/v1/omni-agents/{agent_id}/tasks/{ticket_id}/prompt",
                json={"elicitation_id": row["approval"]["elicitation_id"], "action": "accept"},
                headers=HEADERS,
            )
            assert answered.status_code == 200, answered.text
            released = await asyncio.wait_for(parked, 10)
            assert released.status_code == 200, released.text
        finally:
            if not parked.done():
                parked.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await parked

        # The rotation has just passed this board again, as on a server with many boards.
        watch._project_after = board
        await watch.check_once()
        flags = _flags(factory, agent_id, ticket_id)
        assert PROMPT_ASK_LABEL not in flags and NEEDS_HUMAN_LABEL not in flags, flags
    finally:
        app.state.failure_watch = None
        for undo in unregister:
            undo()


@pytest.mark.asyncio
@pytest.mark.parametrize("worker_line", [False, True], ids=["straight-on", "after-a-line"])
async def test_the_watch_question_names_the_next_prompt_once_the_first_is_answered(
    client_for: Any,  # noqa: F811
    db_uri: str,
    worker_line: bool,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    app = client._transport.app
    try:
        factory = app.state.factory
        agent_id = await _setup(client, db_uri)
        worker = await _worker(client, db_uri, agent_id, ALICE)
        project = factory.project(agent_id, refresh_gate=False)
        roles = project_roles(factory.identities, project)
        for role in (roles.router, *roles.names):
            if role is not None:
                _role_session(db_uri, agent_id, role, placed=True)
        conversations = SqlAlchemyConversationStore(db_uri)
        ticket_id = worker.labels[TICKET_WORKER_LABEL_KEY]
        ticket = factory.tickets.get_ticket(agent_id, ticket_id)
        conversations.set_labels(
            worker.id, {PROJECT_IDENTITY_LABEL_KEY: assignee_role(ticket.labels)}
        )
        conversations.set_host_id(worker.id, uuid.uuid4().hex, workspace="/work/task")
        watch = FailureWatch(factory, conversations, _Delivery())
        app.state.failure_watch = watch
        board = (current_workspace_id(), agent_id)

        async def prompt(tool_input: dict[str, Any]) -> asyncio.Task[Any]:
            parked = asyncio.create_task(
                client.post(
                    f"/v1/sessions/{worker.id}/hooks/permission-request",
                    json={"tool_name": "Bash", "tool_input": tool_input},
                    headers=HEADERS,
                )
            )
            deadline = time.monotonic() + 10
            while not (conversations.get_conversation(worker.id).pending_elicitation_count or 0):
                assert not parked.done(), parked.result().text
                assert time.monotonic() < deadline, "the prompt was never stored"
                await asyncio.sleep(0.05)
            return parked

        async def approval() -> dict[str, Any]:
            rows = await client.get(
                f"/v1/factory/tasks?show=all&project={agent_id}", headers=HEADERS
            )
            assert rows.status_code == 200, rows.text
            row = next(row for row in rows.json()["data"] if row["id"] == ticket_id)
            return row["approval"]

        first = await prompt({"command": "git push origin fix"})
        second = None
        try:
            watch._project_after = board
            await watch.check_once()
            asked = _flags(factory, agent_id, ticket_id)[NEEDS_HUMAN_LABEL]
            assert "to approve git push." in asked, asked
            answered = await client.post(
                f"/v1/omni-agents/{agent_id}/tasks/{ticket_id}/prompt",
                json={"elicitation_id": (await approval())["elicitation_id"], "action": "accept"},
                headers=HEADERS,
            )
            assert answered.status_code == 200, answered.text
            assert (await asyncio.wait_for(first, 10)).status_code == 200
            if worker_line:
                # A line of the worker's own, so the next prompt gets a paused line of its own.
                factory.tickets.append_event(
                    agent_id,
                    ticket_id,
                    kind="comment",
                    payload={"text": "Pushed."},
                    actor=EventActor(user_id=ALICE, session_id=worker.id),
                )
            # The worker's next call prompts before any pass sees it past the first.
            second = await prompt({"command": "rm -rf build"})

            watch._project_after = board
            await watch.check_once()
            flags = _flags(factory, agent_id, ticket_id)
            assert PROMPT_ASK_LABEL in flags, flags
            assert "to approve rm." in flags[NEEDS_HUMAN_LABEL], flags
            ticket = factory.tickets.get_ticket(agent_id, ticket_id)
            asks = [label for label in ticket.labels if label["key"] == NEEDS_HUMAN_LABEL]
            assert len(asks) == 1, asks
        finally:
            for parked in (first, second):
                if parked is not None and not parked.done():
                    parked.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await parked
    finally:
        app.state.failure_watch = None
        for undo in unregister:
            undo()


def _flags(factory: Any, project_id: str, ticket_id: str) -> dict[str, Any]:
    ticket = factory.tickets.get_ticket(project_id, ticket_id)
    return {label["key"]: label.get("value") for label in ticket.labels}


class _Tickets:
    def __init__(self, keys: list[tuple[int, str]]) -> None:
        self._keys = keys

    def scan_project_keys(self, after: tuple[int, str] | None) -> list[tuple[int, str]]:
        return [key for key in self._keys if after is None or key > after]


class _Factory:
    """Only what a pass reads to choose its boards; the boards' own checks are counted."""

    def __init__(self, keys: list[tuple[int, str]]) -> None:
        self.tickets = _Tickets(keys)

    def background_enabled(self) -> bool:
        return True


@pytest.mark.asyncio
async def test_a_prompted_board_in_the_rotation_is_looked_at_once_a_pass() -> None:
    keys = [(1, "board-a"), (1, "board-b")]
    watch = FailureWatch(_Factory(keys), None, _Delivery())  # type: ignore[arg-type]
    looked: list[str] = []

    async def look(workspace: int, project_id: str) -> None:
        looked.append(project_id)

    # Counts the board checks a pass makes; what one check does is covered above.
    watch._project = look  # type: ignore[method-assign]
    watch.note_prompt(1, "board-a")
    await watch.check_once()
    assert looked == ["board-a", "board-b"]


@pytest.mark.asyncio
async def test_a_prompted_board_another_replica_owns_is_noted_as_dropped() -> None:
    async def owned(project_ids: list[str]) -> list[str]:
        return []

    watch = FailureWatch(_Factory([]), None, _Delivery(), owned_projects=owned)  # type: ignore[arg-type]
    watch.note_prompt(1, "board-a")
    await watch.check_once()
    assert (watch._hot_dropped.get((1, "board-a")) or "").startswith("prompt not owned here")
