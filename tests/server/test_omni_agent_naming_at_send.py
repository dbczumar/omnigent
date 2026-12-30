"""A new agent named from its first message at send, a name its own first turn keeps."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

import omnigent.server.omni_agent_naming as naming
from omnigent.omni_agents.guidance import INTRODUCE_TOOL_NAME, NEW_AGENT_GUIDANCE
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from omnigent.server.schemas import SessionEventInput
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    HEADERS,
    _agent_in,
    client_for,  # noqa: F401
)
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_first_chat import SEED, SEEDED, _launch
from tests.server.test_omni_agent_sessions import _register

REQUEST = "Watch our deploys and tell me when one fails"
NAMING_LINE = "Deploy Watch | rivet | Watches deploys and flags the ones that fail"


class _Runners:
    """A router whose session already has a runner; the runner's reply is faked separately."""

    def client_for_existing_conversation(self, conversation_id: str) -> object:
        return object()


def _message(text: str = REQUEST, **data: Any) -> SessionEventInput:
    return SessionEventInput(
        type="message",
        data={"role": "user", "content": [{"type": "input_text", "text": text}], **data},
    )


async def _new_agent(client: Any, db_uri: str, **picked: Any) -> tuple[str, dict[str, str]]:
    created = await client.post("/v1/omni-agents", headers=HEADERS, json=picked)
    assert created.status_code == 200, created.text
    agent_id = created.json()["id"]
    activated = await client.post(f"/v1/omni-agents/{agent_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    return agent_id, _agent_in(db_uri, agent_id)


async def _name_from_first_message(
    client: Any,
    db_uri: str,
    thread: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    reply: str | None = NAMING_LINE,
    *,
    asks: bool = True,
    sender: str | None = ALICE,
) -> None:
    """Send the first message's naming through as the events route does, faking the runner."""
    prompts: list[str] = []

    async def generate(runners: Any, conversation: Any, prompt: str) -> str | None:
        prompts.append(prompt)
        return reply

    monkeypatch.setattr(naming, "_generate", generate)
    conversation = SqlAlchemyConversationStore(db_uri).get_conversation(
        thread[ORCHESTRATION_SOURCE_HEADER]
    )
    assert conversation is not None
    naming.schedule_naming_at_send(
        factory=client._transport.app.state.factory,
        runner_router=_Runners(),
        conversation=conversation,
        event=_message(),
        sender_user_id=sender,
    )
    await asyncio.gather(*naming._tasks)
    # An agent already named isn't sent to the model at all.
    assert prompts == ([REQUEST] if asks else [])


async def _agent(client: Any, agent_id: str) -> dict[str, Any]:
    response = await client.get(f"/v1/omni-agents/{agent_id}", headers=HEADERS)
    assert response.status_code == 200, response.text
    return response.json()


def test_the_naming_line_is_read_strictly() -> None:
    assert naming.parse_naming(NAMING_LINE) == (
        "Deploy Watch",
        "rivet",
        "Watches deploys and flags the ones that fail",
    )
    assert naming.parse_naming('**"Deploys"** | Ducky | Watches deploys.') == (
        "Deploys",
        "ducky",
        "Watches deploys.",
    )
    for unusable in (
        None,
        "",
        "Deploy Watch",
        "Deploy Watch | rivet",
        "Deploy Watch | not-an-icon | Watches deploys.",
        "Assistant | rivet | Watches deploys.",
        f"{'x' * 41} | rivet | Watches deploys.",
        "Deploy Watch | rivet | ",
        "A | rivet | b | c",
    ):
        assert naming.parse_naming(unusable) is None, unusable


@pytest.mark.asyncio
async def test_the_name_from_the_first_message_is_final(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import omnigent.server.routes.sessions as session_routes

    announced: list[str | None] = []
    monkeypatch.setattr(session_routes, "announce_projects_changed", announced.append)
    client = client_for("factory")
    unregister = _register(client)
    try:
        agent_id, thread = await _new_agent(client, db_uri)
        await _name_from_first_message(client, db_uri, thread, monkeypatch)
        # The header and nav reread it at once, with all three set together.
        assert announced
        agent = await _agent(client, agent_id)
        assert (agent["name"], agent["icon"], agent["description"], agent["unnamed"]) == (
            "Deploy Watch",
            "rivet",
            "Watches deploys and flags the ones that fail",
            False,
        )
        # Its first turn still seeds its instructions, told to keep the name.
        launch = _launch(db_uri, thread)
        assert launch.startswith(NEW_AGENT_GUIDANCE)
        assert 'already named "Deploy Watch"' in launch

        failed, receipt = await _call(
            client,
            thread,
            INTRODUCE_TOOL_NAME,
            name="Release Guard",
            icon="ducky",
            description="Guards releases.",
            instructions=SEED,
        )
        assert not failed, receipt
        assert receipt == {
            "name": "Deploy Watch",
            "icon": "rivet",
            "description": "Watches deploys and flags the ones that fail",
        }
        agent = await _agent(client, agent_id)
        assert (agent["name"], agent["icon"], agent["description"]) == (
            receipt["name"],
            receipt["icon"],
            receipt["description"],
        )
        assert agent["instructions"] == SEEDED
        launch = _launch(db_uri, thread)
        assert NEW_AGENT_GUIDANCE not in launch
        assert "You are Deploy Watch" in launch

        # Asked later, it renames itself as before.
        failed, receipt = await _call(
            client,
            thread,
            INTRODUCE_TOOL_NAME,
            name="Release Guard",
            icon="ducky",
            description="Guards releases.",
        )
        assert not failed and (receipt["name"], receipt["icon"]) == ("Release Guard", "ducky")
    finally:
        for stop in unregister:
            stop()


@pytest.mark.asyncio
async def test_naming_at_send_never_overrides_a_name_already_set(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        # The agent's own introduction came first.
        agent_id, thread = await _new_agent(client, db_uri)
        failed, receipt = await _call(
            client,
            thread,
            INTRODUCE_TOOL_NAME,
            name="Alert Triage",
            icon="ducky",
            description="Triages alerts.",
            instructions=SEED,
        )
        assert not failed, receipt
        await _name_from_first_message(client, db_uri, thread, monkeypatch, asks=False)
        agent = await _agent(client, agent_id)
        assert (agent["name"], agent["icon"], agent["description"]) == (
            "Alert Triage",
            "ducky",
            "Triages alerts.",
        )

        # A name and icon the person picked stay; the description is filled in.
        picked_id, picked = await _new_agent(client, db_uri, chosen_name="Pager Pal", icon="boo")
        await _name_from_first_message(client, db_uri, picked, monkeypatch)
        agent = await _agent(client, picked_id)
        assert (agent["name"], agent["icon"], agent["unnamed"]) == ("Pager Pal", "boo", False)
        assert agent["description"] == "Watches deploys and flags the ones that fail"

        # A message from someone who couldn't rename it leaves the naming to the agent.
        shared_id, shared = await _new_agent(client, db_uri)
        await _name_from_first_message(
            client, db_uri, shared, monkeypatch, asks=False, sender="mallory@example.com"
        )
        assert (await _agent(client, shared_id))["unnamed"] is True

        # An unusable reply leaves the naming to the agent's introduction, as before.
        other_id, other = await _new_agent(client, db_uri)
        await _name_from_first_message(client, db_uri, other, monkeypatch, reply="Deploys")
        assert (await _agent(client, other_id))["unnamed"] is True
        failed, receipt = await _call(
            client,
            other,
            INTRODUCE_TOOL_NAME,
            name="Build Watch",
            icon="rivet",
            description="Watches builds.",
        )
        assert not failed and receipt["name"] == "Build Watch"
    finally:
        for stop in unregister:
            stop()


@pytest.mark.asyncio
async def test_only_a_persons_message_in_the_agents_own_chat_starts_naming(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started: list[str] = []

    async def name_at_send(factory: Any, runners: Any, conversation: Any, *args: Any) -> None:
        started.append(conversation.id)

    monkeypatch.setattr(naming, "_name_at_send", name_at_send)
    client = client_for("factory")
    factory = client._transport.app.state.factory
    store = SqlAlchemyConversationStore(db_uri)
    agent_id, thread = await _new_agent(client, db_uri)
    conversation = store.get_conversation(thread[ORCHESTRATION_SOURCE_HEADER])
    assert conversation is not None
    child = store.get_conversation(
        _agent_in(db_uri, agent_id, parent_session_id=conversation.id)[ORCHESTRATION_SOURCE_HEADER]
    )
    assert child is not None and child.parent_conversation_id == conversation.id

    def schedule(conv: Any, event: SessionEventInput, **kwargs: Any) -> None:
        naming.schedule_naming_at_send(
            factory=kwargs.get("factory", factory),
            runner_router=kwargs.get("runner_router", _Runners()),
            conversation=conv,
            event=event,
            sender_user_id=kwargs.get("sender", ALICE),
        )

    schedule(child, _message())
    schedule(conversation, _message(role="assistant"))
    schedule(conversation, SessionEventInput(type="interrupt", data={}))
    schedule(conversation, _message(""))
    schedule(conversation, _message(), runner_router=None)
    await asyncio.gather(*naming._tasks)
    assert started == []

    schedule(conversation, _message())
    await asyncio.gather(*naming._tasks)
    assert started == [conversation.id]


@pytest.mark.asyncio
async def test_a_slow_host_leaves_the_naming_to_the_agent(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    class _StartingRunners:
        """A session whose runner never comes up within the attempt."""

        def client_for_existing_conversation(self, conversation_id: str) -> None:
            return None

    monkeypatch.setattr(naming, "NAMING_TIMEOUT_S", 0.2)
    client = client_for("factory")
    unregister = _register(client)
    try:
        agent_id, thread = await _new_agent(client, db_uri)
        conversation = SqlAlchemyConversationStore(db_uri).get_conversation(
            thread[ORCHESTRATION_SOURCE_HEADER]
        )
        assert conversation is not None
        naming.schedule_naming_at_send(
            factory=client._transport.app.state.factory,
            runner_router=_StartingRunners(),
            conversation=conversation,
            event=_message(),
            sender_user_id=ALICE,
        )
        with caplog.at_level("INFO", logger=naming.__name__):
            await asyncio.wait_for(asyncio.gather(*naming._tasks), timeout=5)
        assert "outcome=timed_out" in caplog.text
        assert (await _agent(client, agent_id))["unnamed"] is True
        failed, receipt = await _call(
            client,
            thread,
            INTRODUCE_TOOL_NAME,
            name="Build Watch",
            icon="rivet",
            description="Watches builds.",
        )
        assert not failed and receipt["name"] == "Build Watch"
    finally:
        for stop in unregister:
            stop()
