"""A person's chat about one of their tasks: found by the task, separate from the thread."""

from __future__ import annotations

import time
import uuid
from typing import Any

import pytest

from omnigent.factory.share_provider import SqlProjectShareProvider
from omnigent.factory.ticket_store import EventActor
from omnigent.omni_agents.person_time import PERSON_TIMEZONE_LABEL_KEY
from omnigent.omni_agents.scope import TASK_LABEL_KEY
from omnigent.runner.subagent_routing import AUTO_HARNESS_LABEL_KEY
from omnigent.server.auth import LEVEL_EDIT, LEVEL_OWNER, LEVEL_READ
from omnigent.server.omni_agents import TASK_CHAT_LABEL_KEY, THREAD_LABEL_KEY
from omnigent.server.proactive_agent import TIMEZONE_HEADER
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.permission_store.sqlalchemy_store import SqlAlchemyPermissionStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    client_for,  # noqa: F401
)

pytestmark = pytest.mark.asyncio

BOB = "bob@example.com"


def _as(user: str) -> dict[str, str]:
    return {"X-Forwarded-Email": user}


def _chat(db_uri: str, owner: str, project_id: str | None) -> str:
    """A chat filed in *project_id* and owned by *owner*, as session create leaves it."""
    conversation = SqlAlchemyConversationStore(db_uri).create_conversation(project_id=project_id)
    SqlAlchemyPermissionStore(db_uri).grant(owner, conversation.id, LEVEL_OWNER)
    return conversation.id


def _task(client: Any, project_id: str, requester: str) -> str:
    factory = client._transport.app.state.factory
    ticket = factory.tickets.create_ticket(
        project_id,
        title="Rotate the deploy key",
        description="",
        stage_id="open",
        actor=EventActor(),
        labels=[{"key": TASK_LABEL_KEY, "value": ""}],
        requested_by=requester,
    )
    return str(ticket.id)


async def _omni(client: Any, user: str) -> str:
    opened = await client.get("/v1/omni-agents/omni", headers=_as(user))
    assert opened.status_code == 200, opened.text
    agent_id = str(opened.json()["id"])
    # Opening the thread turns the agent's board on.
    thread = await client.get(f"/v1/omni-agents/{agent_id}/thread", headers=_as(user))
    assert thread.status_code == 200, thread.text
    return agent_id


async def test_a_task_gets_one_chat_of_its_own_apart_from_the_thread(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    omni = await _omni(client, ALICE)
    task = _task(client, omni, ALICE)
    url = f"/v1/omni-agents/{omni}/tasks/{task}/chat"
    conversations = SqlAlchemyConversationStore(db_uri)

    before = await client.get(url, headers=_as(ALICE))
    assert before.status_code == 200, before.text
    assert before.json() == {
        "object": "omni_agent.task_chat",
        "agent_id": omni,
        "ticket_id": task,
        "conversation_id": None,
    }

    first, second = _chat(db_uri, ALICE, omni), _chat(db_uri, ALICE, omni)
    claimed = await client.put(
        url,
        json={"conversation_id": first},
        headers={**_as(ALICE), TIMEZONE_HEADER: "Europe/Paris"},
    )
    assert claimed.status_code == 200, claimed.text
    assert claimed.json()["conversation_id"] == first and claimed.json()["claimed"] is True
    # It keeps the person's time zone, as the thread does, for the dates the agent writes.
    assert conversations.get_labels(first, (PERSON_TIMEZONE_LABEL_KEY,)) == {
        PERSON_TIMEZONE_LABEL_KEY: "Europe/Paris"
    }
    # A second tab's chat loses to the first and is archived.
    lost = (await client.put(url, json={"conversation_id": second}, headers=_as(ALICE))).json()
    assert lost["conversation_id"] == first and lost["claimed"] is False
    assert conversations.get_conversation(second).archived
    assert (await client.get(url, headers=_as(ALICE))).json()["conversation_id"] == first

    # The task's chat never becomes the thread, and the thread never becomes a task's chat.
    thread_url = f"/v1/omni-agents/{omni}/thread"
    assert (await client.get(thread_url, headers=_as(ALICE))).json()["conversation_id"] is None
    refused = await client.put(thread_url, json={"conversation_id": first}, headers=_as(ALICE))
    assert refused.status_code == 400, refused.text
    thread = _chat(db_uri, ALICE, omni)
    made = await client.put(thread_url, json={"conversation_id": thread}, headers=_as(ALICE))
    assert made.json()["conversation_id"] == thread
    other_task = _task(client, omni, ALICE)
    for chat in (thread, first):
        refused = await client.put(
            f"/v1/omni-agents/{omni}/tasks/{other_task}/chat",
            json={"conversation_id": chat},
            headers=_as(ALICE),
        )
        assert refused.status_code == 400, refused.text
    assert conversations.get_labels(first, (TASK_CHAT_LABEL_KEY, THREAD_LABEL_KEY)) == {
        TASK_CHAT_LABEL_KEY: task
    }


async def test_only_the_tasks_requester_has_a_chat_about_it(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    omni = await _omni(client, ALICE)
    task = _task(client, omni, ALICE)
    url = f"/v1/omni-agents/{omni}/tasks/{task}/chat"

    # Bob can't reach Alice's Omni, or claim a chat of his about her task.
    assert (await client.get(url, headers=_as(BOB))).status_code == 404
    bobs = _chat(db_uri, BOB, omni)
    claimed = await client.put(url, json={"conversation_id": bobs}, headers=_as(BOB))
    assert claimed.status_code == 404, claimed.text
    # Nor can Alice claim Bob's chat, or a chat off the agent.
    refused = await client.put(url, json={"conversation_id": bobs}, headers=_as(ALICE))
    assert refused.status_code == 400, refused.text
    stray = _chat(db_uri, ALICE, None)
    refused = await client.put(url, json={"conversation_id": stray}, headers=_as(ALICE))
    assert refused.status_code == 400, refused.text

    # A task someone else asked for on the board isn't in Alice's scope.
    theirs = _task(client, omni, BOB)
    hidden = await client.get(f"/v1/omni-agents/{omni}/tasks/{theirs}/chat", headers=_as(ALICE))
    assert hidden.status_code == 404, hidden.text
    missing = await client.get(f"/v1/omni-agents/{omni}/tasks/nope/chat", headers=_as(ALICE))
    assert missing.status_code == 404, missing.text


async def test_clients_cannot_label_a_chat_as_a_tasks(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    omni = await _omni(client, ALICE)
    task = _task(client, omni, ALICE)
    chat = _chat(db_uri, ALICE, omni)

    for key in (TASK_CHAT_LABEL_KEY, TASK_CHAT_LABEL_KEY.upper()):
        patched = await client.patch(
            f"/v1/sessions/{chat}", json={"labels": {key: task}}, headers=_as(ALICE)
        )
        assert patched.status_code == 400, patched.text
    labels = SqlAlchemyConversationStore(db_uri).get_labels(chat, (TASK_CHAT_LABEL_KEY,))
    assert labels == {}


def test_a_simultaneous_first_open_keeps_one_chat_and_archives_the_other(db_uri: str) -> None:
    from types import SimpleNamespace

    from omnigent.server.omni_agents import OmniAgentThreads

    project_id = "c" * 32
    conversations = SqlAlchemyConversationStore(db_uri)
    older = conversations.create_conversation(project_id=project_id).id
    time.sleep(1.1)  # Chats order by creation second, then id.
    newer = conversations.create_conversation(project_id=project_id).id
    threads = OmniAgentThreads(conversations, None)
    agent: Any = SimpleNamespace(project=SimpleNamespace(id=project_id), id=project_id)
    real_task_chat = threads.task_chat
    reads = 0

    def task_chat(user_id: str | None, agent: Any, ticket_id: str) -> str | None:
        # The other tab's claim labels the older chat between this claim's two reads.
        nonlocal reads
        reads += 1
        if reads == 1:
            conversations.set_labels(older, {TASK_CHAT_LABEL_KEY: "ticket_1"})
            return None
        return real_task_chat(user_id, agent, ticket_id)

    threads.task_chat = task_chat  # type: ignore[method-assign]
    assert threads.claim_task_chat(None, agent, "ticket_1", newer) == (older, False)
    assert conversations.get_conversation(newer).archived
    assert not conversations.get_conversation(older).archived


def test_an_older_chat_labelled_after_a_newer_claim_wins_and_archives_it(db_uri: str) -> None:
    from types import SimpleNamespace

    from omnigent.server.omni_agents import OmniAgentThreads

    project_id = "d" * 32
    conversations = SqlAlchemyConversationStore(db_uri)
    older = conversations.create_conversation(project_id=project_id).id
    time.sleep(1.1)  # Chats order by creation second, then id.
    newer = conversations.create_conversation(project_id=project_id).id
    threads = OmniAgentThreads(conversations, None)
    agent: Any = SimpleNamespace(project=SimpleNamespace(id=project_id), id=project_id)
    real_task_chat = threads.task_chat
    reads = 0

    def task_chat(user_id: str | None, agent: Any, ticket_id: str) -> str | None:
        # The other tab labels and claims the newer chat between this claim's two reads.
        nonlocal reads
        reads += 1
        if reads == 1:
            threads.task_chat = real_task_chat  # type: ignore[method-assign]
            assert threads.claim_task_chat(None, agent, ticket_id, newer) == (newer, True)
            threads.task_chat = task_chat  # type: ignore[method-assign]
            return None
        return real_task_chat(user_id, agent, ticket_id)

    threads.task_chat = task_chat  # type: ignore[method-assign]
    assert threads.claim_task_chat(None, agent, "ticket_1", older) == (older, True)
    assert not conversations.get_conversation(older).archived
    assert conversations.get_conversation(newer).archived
    assert threads.task_chat(None, agent, "ticket_1") == older


def test_a_clear_of_a_task_chat_moves_it_to_the_replacement(db_uri: str) -> None:
    from types import SimpleNamespace

    from omnigent.server.routes._sessions.helpers import _reject_server_reserved_label_seed
    from omnigent.server.routes.sessions.routes_resources import _move_task_chat_label

    # A native /clear creates its replacement with every label of the old chat.
    copied = {TASK_CHAT_LABEL_KEY: "ticket_1", "keep": "yes"}
    _reject_server_reserved_label_seed(copied, at_creation=True)
    assert copied == {"keep": "yes"}

    project_a, project_b = "a" * 32, "b" * 32
    conversations = SqlAlchemyConversationStore(db_uri)
    old = conversations.create_conversation(project_id=project_a)
    new = conversations.create_conversation(project_id=project_a)
    conversations.set_labels(old.id, {TASK_CHAT_LABEL_KEY: "ticket_1"})
    _move_task_chat_label(
        SimpleNamespace(id=old.id, project_id=project_a),
        SimpleNamespace(id=new.id, project_id=project_a),
        conversations,
    )
    assert conversations.get_labels(new.id, (TASK_CHAT_LABEL_KEY,)) == {
        TASK_CHAT_LABEL_KEY: "ticket_1"
    }
    assert not conversations.get_labels(old.id, (TASK_CHAT_LABEL_KEY,)).get(TASK_CHAT_LABEL_KEY)

    # The thread, another task's chat, or a chat on another project never takes it.
    for labels, project in (
        ({THREAD_LABEL_KEY: project_a}, project_a),
        ({TASK_CHAT_LABEL_KEY: "ticket_2"}, project_a),
        ({}, project_b),
    ):
        source = conversations.create_conversation(project_id=project_a)
        target = conversations.create_conversation(project_id=project)
        conversations.set_labels(source.id, {TASK_CHAT_LABEL_KEY: "ticket_1"})
        if labels:
            conversations.set_labels(target.id, labels)
        _move_task_chat_label(
            SimpleNamespace(id=source.id, project_id=project_a),
            SimpleNamespace(id=target.id, project_id=project),
            conversations,
        )
        assert conversations.get_labels(source.id, (TASK_CHAT_LABEL_KEY,)) == {
            TASK_CHAT_LABEL_KEY: "ticket_1"
        }
        assert conversations.get_labels(target.id, (TASK_CHAT_LABEL_KEY,)).get(
            TASK_CHAT_LABEL_KEY
        ) in (None, "ticket_2")


async def test_resetting_omni_archives_its_task_chats_too(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    omni = await _omni(client, ALICE)
    task = _task(client, omni, ALICE)
    url = f"/v1/omni-agents/{omni}/tasks/{task}/chat"
    chat = _chat(db_uri, ALICE, omni)
    claimed = await client.put(url, json={"conversation_id": chat}, headers=_as(ALICE))
    assert claimed.status_code == 200, claimed.text

    reset = await client.post("/v1/omni-agents/omni/reset", headers=_as(ALICE))
    assert reset.status_code == 200, reset.text
    assert SqlAlchemyConversationStore(db_uri).get_conversation(chat).archived
    assert (await client.get(url, headers=_as(ALICE))).json()["conversation_id"] is None


def test_a_scheduled_copy_of_a_task_chat_is_never_the_tasks_chat() -> None:
    from omnigent.server.scheduled.source_session import _NEVER_COPIED_LABEL_KEYS

    assert TASK_CHAT_LABEL_KEY in _NEVER_COPIED_LABEL_KEYS


_SPEC = uuid.uuid4().hex
_HOST = uuid.uuid4().hex


def _thread(db_uri: str, owner: str, project_id: str, **placed: Any) -> str:
    """*owner*'s thread with the agent, launched as the app launches one."""
    conversations = SqlAlchemyConversationStore(db_uri)
    conversation = conversations.create_conversation(
        project_id=project_id,
        agent_id=_SPEC,
        terminal_launch_args=["--permission-mode", "auto"],
        labels={
            "omnigent.ui": "native",
            "omnigent.wrapper": "claude-native",
            AUTO_HARNESS_LABEL_KEY: "1",
            "other": "x",
        },
        model_override="opus",
        reasoning_effort="medium",
        cost_control_mode_override="on",
        subagent_routing_override="off",
        **placed,
    )
    SqlAlchemyPermissionStore(db_uri).grant(owner, conversation.id, LEVEL_OWNER)
    conversations.set_labels(conversation.id, {THREAD_LABEL_KEY: project_id})
    return conversation.id


async def test_a_first_open_starts_the_tasks_chat_as_the_thread_is_in_one_request(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    omni = await _omni(client, ALICE)
    task = _task(client, omni, ALICE)
    url = f"/v1/omni-agents/{omni}/tasks/{task}/chat"
    conversations = SqlAlchemyConversationStore(db_uri)

    # No thread yet: nothing to start it from.
    none = await client.post(url, headers=_as(ALICE))
    assert none.status_code == 200, none.text
    assert none.json() == {
        "object": "omni_agent.task_chat",
        "agent_id": omni,
        "ticket_id": task,
        "conversation_id": None,
        "created": False,
        "launch": None,
    }

    _thread(db_uri, ALICE, omni, host_id=_HOST, workspace="/work")
    opened = await client.post(url, headers={**_as(ALICE), TIMEZONE_HEADER: "Europe/Paris"})
    assert opened.status_code == 200, opened.text
    body = opened.json()
    chat_id = body["conversation_id"]
    assert body["created"] is True
    assert body["launch"] == {"host_id": _HOST, "workspace": "/work"}
    chat = conversations.get_conversation(
        chat_id,
        label_keys=(
            "omnigent.ui",
            "omnigent.wrapper",
            AUTO_HARNESS_LABEL_KEY,
            "other",
            TASK_CHAT_LABEL_KEY,
        ),
    )
    assert chat is not None
    assert chat.title == "Rotate the deploy key"
    assert (chat.agent_id, chat.project_id) == (_SPEC, omni)
    assert chat.terminal_launch_args == ["--permission-mode", "auto"]
    assert (chat.model_override, chat.reasoning_effort) == ("opus", "medium")
    assert (chat.cost_control_mode_override, chat.subagent_routing_override) == ("on", "off")
    # Placed by its runner's launch, and only the thread's launch labels come along.
    assert (chat.host_id, chat.workspace) == (None, None)
    assert chat.labels == {
        "omnigent.ui": "native",
        "omnigent.wrapper": "claude-native",
        AUTO_HARNESS_LABEL_KEY: "1",
        TASK_CHAT_LABEL_KEY: task,
    }
    assert SqlAlchemyPermissionStore(db_uri).get_permission_level(ALICE, chat_id) == LEVEL_OWNER
    assert conversations.get_labels(chat_id, (PERSON_TIMEZONE_LABEL_KEY,)) == {
        PERSON_TIMEZONE_LABEL_KEY: "Europe/Paris"
    }

    # A later open brings the same chat back, and starts none.
    again = (await client.post(url, headers=_as(ALICE))).json()
    assert (again["conversation_id"], again["created"]) == (chat_id, False)
    assert again["launch"] == {"host_id": _HOST, "workspace": "/work"}
    assert (await client.get(url, headers=_as(ALICE))).json()["conversation_id"] == chat_id


async def test_a_thread_with_only_a_folder_gives_the_tasks_chat_that_folder(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    omni = await _omni(client, ALICE)
    task = _task(client, omni, ALICE)
    _thread(db_uri, ALICE, omni, workspace="/work")

    body = (
        await client.post(f"/v1/omni-agents/{omni}/tasks/{task}/chat", headers=_as(ALICE))
    ).json()
    assert body["launch"] is None
    chat = SqlAlchemyConversationStore(db_uri).get_conversation(body["conversation_id"])
    assert chat is not None and (chat.host_id, chat.workspace) == (None, "/work")


async def test_no_one_else_opens_a_chat_about_a_persons_task(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    omni = await _omni(client, ALICE)
    task = _task(client, omni, ALICE)
    _thread(db_uri, BOB, omni, host_id=_HOST, workspace="/work")
    url = f"/v1/omni-agents/{omni}/tasks/{task}/chat"

    assert (await client.post(url, headers=_as(BOB))).status_code == 404
    assert (await client.get(url, headers=_as(ALICE))).json()["conversation_id"] is None


async def test_a_viewer_gets_back_the_tasks_chat_they_have_but_starts_none(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    from tests.server.test_omni_agent_sessions import _agent_project

    client = client_for("factory")
    agent_id = _agent_project(db_uri, name="Deploys", builtin=None)
    activated = await client.post(f"/v1/omni-agents/{agent_id}/activate", headers=_as(ALICE))
    assert activated.status_code == 200, activated.text
    project = SqlAlchemyProjectStore(db_uri).get(agent_id, user_id=ALICE)
    assert project is not None
    shares = SqlProjectShareProvider(db_uri)
    task = _task(client, agent_id, BOB)
    _thread(db_uri, BOB, agent_id, host_id=_HOST, workspace="/work")
    url = f"/v1/omni-agents/{agent_id}/tasks/{task}/chat"

    shares.grant(project, BOB, LEVEL_READ, actor=ALICE)
    assert (await client.post(url, headers=_as(BOB))).status_code == 403

    shares.grant(project, BOB, LEVEL_EDIT, actor=ALICE)
    started = (await client.post(url, headers=_as(BOB))).json()
    assert started["created"] is True

    shares.grant(project, BOB, LEVEL_READ, actor=ALICE)
    again = await client.post(url, headers=_as(BOB))
    assert again.status_code == 200, again.text
    assert (again.json()["conversation_id"], again.json()["created"]) == (
        started["conversation_id"],
        False,
    )
