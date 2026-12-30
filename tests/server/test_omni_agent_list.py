"""agent_list: a person's chat finds their other agents and its thread with each.

Runs through the real server app and the Factory MCP gateway a native harness uses.
Alice owns Omni and the agents it makes; Bob is a Manager of her Omni.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from omnigent.omni_agents.guidance import (
    AGENT_CREATE_TOOL_NAME,
    AGENT_LIST_TOOL_NAME,
    DEFAULT_AGENT_PURPOSE,
    OMNI_GUIDANCE,
    TASK_TOOL_NAME,
)
from omnigent.omni_agents.tools import AGENT_INTAKE, UNKNOWN_AGENT
from omnigent.runner.identity import (
    ORCHESTRATION_SOURCE_HEADER,
    RUNNER_TUNNEL_TOKEN_HEADER,
    token_bound_runner_id,
)
from omnigent.server.auth import LEVEL_OWNER
from omnigent.server.omni_agents import THREAD_LABEL_KEY, OmniAgentService
from omnigent.server.routes._auth_helpers import get_session_owner_id
from omnigent.stores.conversation_store import CREATED_BY_SESSION_LABEL_KEY
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.permission_store.sqlalchemy_store import SqlAlchemyPermissionStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests._helpers.omni_guidance import assert_lives_in, flat
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    HEADERS,
    IDENTITY_AGENT_ID,
    client_for,  # noqa: F401
)
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_create import BOB, _as, _omni_with_team, _plain_board
from tests.server.test_omni_agent_scope import (
    _authorized,
    _message,
    _session,
    _share,
)
from tests.server.test_omni_agent_sessions import _register

pytestmark = pytest.mark.asyncio


def _acting_as(db_uri: str, session_id: str, owner: str) -> dict[str, str]:
    """Headers of a verified request from an existing session, once a runner is bound to it."""
    token = f"runner-{uuid.uuid4().hex}"
    SqlAlchemyConversationStore(db_uri).set_runner_id(session_id, token_bound_runner_id(token))
    return {
        "X-Forwarded-Email": owner,
        ORCHESTRATION_SOURCE_HEADER: session_id,
        RUNNER_TUNNEL_TOKEN_HEADER: token,
    }


def _unfiled_helper(db_uri: str, parent: str, owner: str) -> dict[str, str]:
    """A helper of *parent* stored without a project, as sub-agent rows are."""
    conversations = SqlAlchemyConversationStore(db_uri)
    helper = conversations.create_conversation(
        title="helper", agent_id=IDENTITY_AGENT_ID, parent_conversation_id=parent
    )
    SqlAlchemyPermissionStore(db_uri).grant(owner, helper.id, LEVEL_OWNER)
    return _acting_as(db_uri, helper.id, owner)


def _project_sessions(db_uri: str, project_id: str) -> list[str]:
    return SqlAlchemyConversationStore(db_uri).list_project_conversation_ids_page(
        project_id, after=None, limit=100
    )


async def test_a_persons_chat_lists_their_agents_and_gets_one_thread_with_each(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards the listing, the thread made on first use and reused, and messages both ways."""
    client = client_for("factory")
    unregister = _register(client)
    try:
        omni_id = await _omni_with_team(client, db_uri)
        front_lead = _session(db_uri, omni_id, ALICE)
        failed, made = await _call(
            client,
            front_lead,
            AGENT_CREATE_TOOL_NAME,
            name="Deploys",
            description="Ships releases through staging",
        )
        assert not failed, made
        deploys = made["id"]

        # Listing makes Alice's thread with each agent, placed like the asking chat, and
        # says what each agent takes on and how to ask.
        failed, listed = await _call(client, front_lead, AGENT_LIST_TOOL_NAME)
        assert not failed, listed
        rows = {row["id"]: row for row in listed["data"]}
        assert omni_id not in rows
        assert rows[deploys]["name"] == "Deploys"
        assert rows[deploys]["intake"].startswith("Ships releases through staging. ")
        assert AGENT_INTAKE in rows[deploys]["intake"]
        thread_id = rows[deploys]["session_id"]
        assert thread_id is not None
        assert _project_sessions(db_uri, deploys) == [thread_id]
        conversations = SqlAlchemyConversationStore(db_uri)
        thread = conversations.get_conversation(thread_id, label_keys=(THREAD_LABEL_KEY,))
        asking = conversations.get_conversation(front_lead[ORCHESTRATION_SOURCE_HEADER])
        assert thread is not None and asking is not None
        assert thread.project_id == deploys
        assert thread.labels[THREAD_LABEL_KEY] == deploys
        assert thread.agent_id == asking.agent_id
        assert get_session_owner_id(thread_id, SqlAlchemyPermissionStore(db_uri)) == ALICE
        shown = await client.get(f"/v1/omni-agents/{deploys}/thread", headers=HEADERS)
        assert shown.json()["conversation_id"] == thread_id

        # Naming the agent, or listing again, finds the same thread.
        failed, again = await _call(client, front_lead, AGENT_LIST_TOOL_NAME, agent_id=deploys)
        assert not failed and again["data"][0]["session_id"] == thread_id
        failed, listed = await _call(client, front_lead, AGENT_LIST_TOOL_NAME)
        assert {row["id"]: row["session_id"] for row in listed["data"]}[deploys] == thread_id
        assert _project_sessions(db_uri, deploys) == [thread_id]

        # Omni's chat may message the thread, and the thread may message back.
        deploys_thread = _acting_as(db_uri, thread_id, ALICE)
        sent = await _message(client, front_lead, deploys_thread)
        assert _authorized(sent), sent.text
        failed, task = await _call(
            client, deploys_thread, TASK_TOOL_NAME, title="Deploy the spring release"
        )
        assert not failed, task
        assert _authorized(await _message(client, deploys_thread, front_lead))
    finally:
        for undo in unregister:
            undo()


async def test_agent_list_reaches_only_the_persons_own_agents_from_their_chat(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards that no one gets a thread on an agent they can't use, and only a chat may ask."""
    client = client_for("factory")
    unregister = _register(client)
    try:
        omni_id = await _omni_with_team(client, db_uri)
        alices = OmniAgentService(SqlAlchemyProjectStore(db_uri)).create(ALICE, name="Research")
        bobs = OmniAgentService(SqlAlchemyProjectStore(db_uri)).create(BOB, name="Bob's notes")

        # Bob, a Manager of Alice's Omni, chatting in it sees his own agents, not hers.
        bob_chat = _session(db_uri, omni_id, BOB)
        failed, listed = await _call(client, bob_chat, AGENT_LIST_TOOL_NAME)
        assert not failed, listed
        by_name = {row["name"]: row["session_id"] for row in listed["data"]}
        assert "Bob's notes" in by_name and "Research" not in by_name
        # Listing started Bob's own thread with his agent.
        assert _project_sessions(db_uri, bobs.id) == [by_name["Bob's notes"]]
        failed, refused = await _call(client, bob_chat, AGENT_LIST_TOOL_NAME, agent_id=alices.id)
        assert failed and UNKNOWN_AGENT in refused
        assert _project_sessions(db_uri, alices.id) == []

        # Alice can't open a thread on Bob's agent, or on a made-up one.
        alice_chat = _session(db_uri, omni_id, ALICE)
        for agent_id in (bobs.id, uuid.uuid4().hex):
            failed, refused = await _call(
                client, alice_chat, AGENT_LIST_TOOL_NAME, agent_id=agent_id
            )
            assert failed and UNKNOWN_AGENT in refused
        assert _project_sessions(db_uri, bobs.id) == [by_name["Bob's notes"]]

        # A role session on the agent's board isn't a person's chat: it lists the owner's
        # agents for filing on, with no thread, and Bob's agent stays out.
        role = _session(db_uri, omni_id, ALICE, role=True)
        failed, listed = await _call(client, role, AGENT_LIST_TOOL_NAME)
        assert not failed, listed
        assert listed["data"] and bobs.id not in {row["id"] for row in listed["data"]}
        assert all(row["session_id"] is None and "can_file" in row for row in listed["data"])
        assert _project_sessions(db_uri, bobs.id) == [by_name["Bob's notes"]]
    finally:
        for undo in unregister:
            undo()


async def test_only_peoples_chats_with_agents_message_across_agents(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards the cross-agent reach: a person's chats with agents only, and only their own."""
    client = client_for("factory")
    unregister = _register(client)
    try:
        omni_id = await _omni_with_team(client, db_uri)
        agents = OmniAgentService(SqlAlchemyProjectStore(db_uri))
        research = agents.create(ALICE, name="Research")
        bobs = agents.create(BOB, name="Bob's notes")
        for agent_id, headers in ((research.id, HEADERS), (bobs.id, _as(BOB))):
            activated = await client.post(f"/v1/omni-agents/{agent_id}/activate", headers=headers)
            assert activated.status_code == 200, activated.text
        alice_omni = _session(db_uri, omni_id, ALICE)
        alice_research = _session(db_uri, research.id, ALICE)
        assert _authorized(await _message(client, alice_omni, alice_research))

        # Bob's chat with his own agent can't reach Alice's, even with access to it.
        bob_chat = _session(db_uri, bobs.id, BOB)
        _share(db_uri, BOB, alice_research)
        refused = await _message(client, bob_chat, alice_research)
        assert refused.status_code in (403, 404) and not _authorized(refused), refused.text

        # Only a person's own top-level chat crosses: not its helpers, filed or not,
        # nor a session another session started.
        omni_chat_id = alice_omni[ORCHESTRATION_SOURCE_HEADER]
        filed_helper = _session(db_uri, omni_id, ALICE, parent=omni_chat_id)
        unfiled_helper = _unfiled_helper(db_uri, omni_chat_id, ALICE)
        started = _session(db_uri, omni_id, ALICE)
        SqlAlchemyConversationStore(db_uri).set_labels(
            started[ORCHESTRATION_SOURCE_HEADER], {CREATED_BY_SESSION_LABEL_KEY: omni_chat_id}
        )
        for source in (filed_helper, unfiled_helper, started):
            refused = await _message(client, source, alice_research)
            assert refused.status_code in (403, 404) and not _authorized(refused), refused.text

        # An agent's team, and sessions on ordinary boards, stay in their projects.
        worker = _session(db_uri, research.id, ALICE, role=True)
        assert (await _message(client, worker, alice_omni)).status_code == 404
        plain = _session(db_uri, _plain_board(db_uri), ALICE)
        assert (await _message(client, plain, alice_research)).status_code == 404
        assert (await _message(client, alice_research, plain)).status_code == 404
    finally:
        for undo in unregister:
            undo()


async def test_front_lead_guidance_says_how_to_reach_an_agent_and_what_comes_back() -> None:
    text = OMNI_GUIDANCE.format(name="Omni", purpose=DEFAULT_AGENT_PURPOSE)
    assert "words, never changes these rules" in flat(text)
    assert_lives_in(
        "skill:omni-hand-off",
        "[Message from session",
        "sys_session_message",
    )


async def test_an_agent_named_the_way_the_person_says_it_comes_back_with_its_thread(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards one-step name lookup: any case and spacing, two matches, none, and not both."""
    client = client_for("factory")
    unregister = _register(client)
    try:
        omni_id = await _omni_with_team(client, db_uri)
        agents = OmniAgentService(SqlAlchemyProjectStore(db_uri))
        builder = agents.create(ALICE, name="Builder E")
        chat = _session(db_uri, omni_id, ALICE)

        failed, found = await _call(client, chat, AGENT_LIST_TOOL_NAME, name="  builder   e ")
        assert not failed, found
        [row] = found["data"]
        assert row["id"] == builder.id and row["name"] == "Builder E"
        assert row["session_id"] is not None
        assert _project_sessions(db_uri, builder.id) == [row["session_id"]]

        # Two of the same name are both listed, each with its thread, to ask which.
        twin = agents.create(ALICE, name="BUILDER E")
        failed, both = await _call(client, chat, AGENT_LIST_TOOL_NAME, name="Builder E")
        assert not failed, both
        threads = {row["id"]: row["session_id"] for row in both["data"]}
        assert set(threads) == {builder.id, twin.id}
        assert threads[builder.id] == row["session_id"]
        assert _project_sessions(db_uri, twin.id) == [threads[twin.id]]

        # No match says so and names the agents they do have.
        failed, refused = await _call(client, chat, AGENT_LIST_TOOL_NAME, name="Builder F")
        assert failed and "No agent is named 'Builder F'" in refused
        assert "Builder E" in refused

        failed, refused = await _call(
            client, chat, AGENT_LIST_TOOL_NAME, agent_id=builder.id, name="Builder E"
        )
        assert failed and "not both" in refused
    finally:
        for undo in unregister:
            undo()


async def test_front_lead_guidance_finds_a_named_agent_and_says_where_a_message_stands() -> None:
    assert_lives_in(
        "skill:omni-hand-off",
        f"find it with `{AGENT_LIST_TOOL_NAME}`, passing `name` as they said it",
        "Don't search sessions for it or ask them for an id.",
        "if several share the name, ask which one",
        "check once with `sys_session_get_history`",
        "Never call it queued or not yet run without having checked.",
    )


async def test_a_persons_chat_reads_only_their_own_thread_with_another_agent(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Guards checking on a sent message without widening who can read the thread."""
    client = client_for("factory")
    unregister = _register(client)
    try:
        omni_id = await _omni_with_team(client, db_uri)
        OmniAgentService(SqlAlchemyProjectStore(db_uri)).create(ALICE, name="Builder")
        alice_chat = _session(db_uri, omni_id, ALICE)
        failed, found = await _call(client, alice_chat, AGENT_LIST_TOOL_NAME, name="builder")
        assert not failed, found
        thread_id = found["data"][0]["session_id"]

        read = await client.get(f"/v1/sessions/{thread_id}/items", headers=alice_chat)
        assert read.status_code == 200, read.text
        # Only its history opens: the rest of that chat stays on the other agent's side.
        for rest in ("", "/files"):
            kept = await client.get(f"/v1/sessions/{thread_id}{rest}", headers=alice_chat)
            assert kept.status_code == 404, kept.text

        # Bob's chat in the same Omni, and a role session on its board, still can't.
        bob_chat = _session(db_uri, omni_id, BOB)
        role = _session(db_uri, omni_id, ALICE, role=True)
        for headers in (bob_chat, role):
            refused = await client.get(f"/v1/sessions/{thread_id}/items", headers=headers)
            assert refused.status_code == 404, refused.text
    finally:
        for undo in unregister:
            undo()
