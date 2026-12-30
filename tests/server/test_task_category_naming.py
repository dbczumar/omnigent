"""A task filed or changed without a category is named through its chat's runner."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

import omnigent.server.task_category_naming as naming
from omnigent.factory import tickets
from omnigent.factory.access import FactoryCaller
from omnigent.factory.stages import project_stages
from omnigent.factory.sub_tasks import add_sub_task
from omnigent.factory.system_actors import CATEGORY_NAMING_AGENT_ID
from omnigent.factory.ticket_store import EventActor
from omnigent.omni_agents.categories import CATEGORY_LABEL, ticket_category
from omnigent.omni_agents.hand_offs import HAND_OFF_CHAT_LABEL
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from omnigent.server.auth import LEVEL_EDIT
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from tests.server.routes.test_factory_identity_sessions import (  # noqa: F401
    ALICE,
    client_for,
)
from tests.server.test_omni_agent_naming_at_send import _new_agent
from tests.server.test_omni_agent_sessions import _register

TASK_LABEL = {"key": "omni-task", "value": ""}


class _Router:
    """A runner router whose session already has a runner."""

    def client_for_existing_conversation(self, conversation_id: str) -> object:
        return object()


class _FakeTitles:
    """Stands in for the runner's title call, recording each request."""

    replies: list[str | None] = []
    requests: list[Any] = []

    def __init__(self, router: Any, *, timeout_seconds: float) -> None:
        del router, timeout_seconds

    async def __call__(self, request: Any) -> str | None:
        _FakeTitles.requests.append(request)
        return _FakeTitles.replies.pop(0) if _FakeTitles.replies else None


@pytest.fixture
def titles(monkeypatch: pytest.MonkeyPatch) -> type[_FakeTitles]:
    _FakeTitles.replies = []
    _FakeTitles.requests = []
    monkeypatch.setattr(naming, "RunnerBackgroundTitleGenerator", _FakeTitles)
    return _FakeTitles


def _file(
    factory: Any, agent_id: str, title: str, labels: list[dict[str, str]], chat_id: str | None = None
) -> Any:
    """File a task; *chat_id* is the chat that filed it, as a chat's own filing records."""
    project = factory.project(agent_id, refresh_gate=False)
    if chat_id is not None:
        labels = [*labels, {"key": HAND_OFF_CHAT_LABEL, "value": chat_id}]
    return factory.tickets.create_ticket(
        agent_id,
        title=title,
        description="Cut and tag the spring release.",
        actor=EventActor(agent_id=CATEGORY_NAMING_AGENT_ID),
        stage_id=project_stages({}).initial.id,
        labels=[TASK_LABEL, *labels],
        requested_by=ALICE,
    )


def test_a_reply_is_a_board_category_or_a_short_new_one() -> None:
    board = ["Releases", "On-call"]
    assert naming.parse_category("  on-CALL ", board) == "On-call"
    assert naming.parse_category("Upgrades", board) == "Upgrades"
    assert naming.parse_category("Dependency updates", board) is None
    assert naming.parse_category("", board) is None
    assert naming.parse_category(None, board) is None


@pytest.mark.asyncio
async def test_a_task_without_a_category_is_named_from_its_agents_chat(
    client_for: Any,  # noqa: F811
    db_uri: str,
    titles: type[_FakeTitles],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    app = client._transport.app
    monkeypatch.setattr(app.state, "runner_router", _Router(), raising=False)
    try:
        agent_id, thread = await _new_agent(client, db_uri)
        factory = app.state.factory
        _file(factory, agent_id, "Earlier release", [{"key": CATEGORY_LABEL, "value": "Releases"}])
        ticket = _file(
            factory, agent_id, "Cut the spring release", [], chat_id=thread[ORCHESTRATION_SOURCE_HEADER]
        )
        titles.replies = ["Releases"]
        conversations = SqlAlchemyConversationStore(db_uri)
        await naming.name_task_category(app, conversations, agent_id, ticket.id)
        named = factory.tickets.get_ticket(agent_id, ticket.id)
        assert ticket_category(named.labels) == "Releases"
        request = titles.requests[0]
        assert request.session_id == thread[ORCHESTRATION_SOURCE_HEADER]
        assert "Board categories: Releases" in request.prompt
        assert "Task title: Cut the spring release" in request.prompt
    finally:
        for stop in unregister:
            stop()


@pytest.mark.asyncio
async def test_a_failed_naming_leaves_it_empty_and_a_later_change_retries(
    client_for: Any,  # noqa: F811
    db_uri: str,
    titles: type[_FakeTitles],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    app = client._transport.app
    monkeypatch.setattr(app.state, "runner_router", _Router(), raising=False)
    try:
        agent_id, thread = await _new_agent(client, db_uri)
        factory = app.state.factory
        ticket = _file(
            factory, agent_id, "Rotate the keys", [], chat_id=thread[ORCHESTRATION_SOURCE_HEADER]
        )
        conversations = SqlAlchemyConversationStore(db_uri)
        titles.replies = [None]
        await naming.name_task_category(app, conversations, agent_id, ticket.id)
        assert ticket_category(factory.tickets.get_ticket(agent_id, ticket.id).labels) is None

        # The next change to the task names it again, through the listener.
        named = asyncio.Event()
        real = naming.name_task_category

        async def attempt(app_: Any, conversations_: Any, project_id: str, ticket_id: str) -> None:
            await real(app_, conversations_, project_id, ticket_id)
            named.set()

        monkeypatch.setattr(naming, "name_task_category", attempt)
        stop = naming.install_task_category_naming(app, conversations)
        try:
            titles.replies = ["Security"]
            tickets.update_ticket(
                factory,
                FactoryCaller(ALICE, factory.project(agent_id, refresh_gate=False), LEVEL_EDIT),
                ticket.id,
                title="Rotate the signing keys",
            )
            await asyncio.wait_for(named.wait(), timeout=10)
        finally:
            stop()
        assert ticket_category(factory.tickets.get_ticket(agent_id, ticket.id).labels) == (
            "Security"
        )
    finally:
        for stop_registration in unregister:
            stop_registration()


@pytest.mark.asyncio
async def test_a_category_set_on_filing_is_kept(
    client_for: Any,  # noqa: F811
    db_uri: str,
    titles: type[_FakeTitles],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    app = client._transport.app
    monkeypatch.setattr(app.state, "runner_router", _Router(), raising=False)
    try:
        agent_id, thread = await _new_agent(client, db_uri)
        factory = app.state.factory
        ticket = _file(
            factory,
            agent_id,
            "Page the on-call",
            [{"key": CATEGORY_LABEL, "value": "Incidents"}],
            chat_id=thread[ORCHESTRATION_SOURCE_HEADER],
        )
        await naming.name_task_category(
            app, SqlAlchemyConversationStore(db_uri), agent_id, ticket.id
        )
        assert titles.requests == []
        assert ticket_category(factory.tickets.get_ticket(agent_id, ticket.id).labels) == (
            "Incidents"
        )
    finally:
        for stop in unregister:
            stop()


@pytest.mark.asyncio
async def test_a_sub_task_takes_its_tasks_category_and_is_not_model_named(
    client_for: Any,  # noqa: F811
    db_uri: str,
    titles: type[_FakeTitles],
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    app = client._transport.app
    try:
        agent_id, _thread = await _new_agent(client, db_uri)
        factory = app.state.factory
        task = _file(factory, agent_id, "Ship the spring release", [{"key": CATEGORY_LABEL, "value": "Releases"}])
        caller = FactoryCaller(ALICE, factory.project(agent_id, refresh_gate=False), LEVEL_EDIT)
        add_sub_task(factory, caller, task.id, title="Tag the build")
        sub_task = next(
            ticket
            for ticket in factory.tickets.list_tickets(agent_id, limit=10).items
            if ticket.id != task.id
        )
        assert ticket_category(sub_task.labels) == "Releases"
        assert titles.requests == []
    finally:
        for stop in unregister:
            stop()
