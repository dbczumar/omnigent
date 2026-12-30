"""An Omni Agent's thread carries its native harness's terminal labels, however it began.

Omni starts a person's thread with an agent on the server, so no web composer stamps the
terminal presentation labels on it. The composer's permission-mode chip is gated on the
wrapper label, and the session refuses a permission mode without it, so the thread must
get those labels when it's made or when the person next opens it.

Runs through the real server app and the Factory MCP gateway a native harness uses.
"""

from __future__ import annotations

from typing import Any

import pytest

from omnigent._wrapper_labels import UI_MODE_LABEL_KEY, UI_MODE_TERMINAL_VALUE, WRAPPER_LABEL_KEY
from omnigent.native.native_coding_agents import CLAUDE_NATIVE_CODING_AGENT
from omnigent.omni_agents.guidance import AGENT_CREATE_TOOL_NAME, AGENT_LIST_TOOL_NAME
from omnigent.server.auth import LEVEL_OWNER
from omnigent.server.omni_agents import THREAD_LABEL_KEY
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.permission_store.sqlalchemy_store import SqlAlchemyPermissionStore
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    HEADERS,
    NATIVE_AGENT_ID,
    client_for,  # noqa: F401
)
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_create import _omni_with_team
from tests.server.test_omni_agent_list import _acting_as
from tests.server.test_omni_agent_sessions import _register

pytestmark = pytest.mark.asyncio

_WRAPPER = CLAUDE_NATIVE_CODING_AGENT.wrapper_label


def _native_session(db_uri: str, project_id: str, owner: str) -> dict[str, str]:
    """Headers of a verified request from *owner*'s chat on *project_id* with a native agent."""
    conversations = SqlAlchemyConversationStore(db_uri)
    session = conversations.create_conversation(
        title=f"{owner}'s chat", agent_id=NATIVE_AGENT_ID, project_id=project_id
    )
    permissions = SqlAlchemyPermissionStore(db_uri)
    permissions.ensure_user(owner)
    permissions.grant(owner, session.id, LEVEL_OWNER)
    return _acting_as(db_uri, session.id, owner)


def _labels(db_uri: str, session_id: str) -> dict[str, str]:
    conversation = SqlAlchemyConversationStore(db_uri).get_conversation(session_id)
    assert conversation is not None
    return dict(conversation.labels)


async def _set_auto_mode(client: Any, session_id: str) -> None:
    """A person switching the permission mode in the chat's composer."""
    patched = await client.patch(
        f"/v1/sessions/{session_id}", json={"permission_mode": "auto"}, headers=HEADERS
    )
    assert patched.status_code == 200, patched.text


async def test_a_thread_omni_starts_carries_its_harness_terminal_labels(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Listing agents makes the person's thread server-side; it must be stamped like a web chat."""
    client = client_for("factory")
    unregister = _register(client)
    try:
        omni_id = await _omni_with_team(client, db_uri)
        asking = _native_session(db_uri, omni_id, ALICE)
        failed, made = await _call(
            client,
            asking,
            AGENT_CREATE_TOOL_NAME,
            name="Deploys",
            description="Ships releases through staging",
        )
        assert not failed, made
        failed, listed = await _call(client, asking, AGENT_LIST_TOOL_NAME, agent_id=made["id"])
        assert not failed, listed
        thread = listed["data"][0]["session_id"]
        assert thread is not None
        labels = _labels(db_uri, thread)
        assert labels[THREAD_LABEL_KEY] == made["id"]
        assert labels[WRAPPER_LABEL_KEY] == _WRAPPER
        assert labels[UI_MODE_LABEL_KEY] == UI_MODE_TERMINAL_VALUE
        await _set_auto_mode(client, thread)
    finally:
        for undo in unregister:
            undo()


async def test_a_thread_made_before_the_fix_gets_its_labels_when_the_person_opens_it(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """A thread stored without the labels is stamped when the person opens it, not left hidden."""
    client = client_for("factory")
    unregister = _register(client)
    try:
        omni_id = await _omni_with_team(client, db_uri)
        asking = _native_session(db_uri, omni_id, ALICE)
        failed, made = await _call(
            client,
            asking,
            AGENT_CREATE_TOOL_NAME,
            name="Deploys",
            description="Ships releases through staging",
        )
        assert not failed, made
        deploys = made["id"]
        conversations = SqlAlchemyConversationStore(db_uri)
        thread = conversations.create_conversation(
            title="Deploys", agent_id=NATIVE_AGENT_ID, project_id=deploys
        )
        conversations.set_labels(thread.id, {THREAD_LABEL_KEY: deploys})
        SqlAlchemyPermissionStore(db_uri).grant(ALICE, thread.id, LEVEL_OWNER)
        assert WRAPPER_LABEL_KEY not in _labels(db_uri, thread.id)

        shown = await client.get(f"/v1/omni-agents/{deploys}/thread", headers=HEADERS)
        assert shown.status_code == 200, shown.text
        assert shown.json()["conversation_id"] == thread.id
        labels = _labels(db_uri, thread.id)
        assert labels[WRAPPER_LABEL_KEY] == _WRAPPER
        assert labels[UI_MODE_LABEL_KEY] == UI_MODE_TERMINAL_VALUE
        await _set_auto_mode(client, thread.id)
    finally:
        for undo in unregister:
            undo()


async def test_a_thread_opened_directly_by_its_session_url_shows_its_harness_labels(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """A chat loaded by its own URL must come back with the labels on that first read."""
    client = client_for("factory")
    unregister = _register(client)
    try:
        omni_id = await _omni_with_team(client, db_uri)
        asking = _native_session(db_uri, omni_id, ALICE)
        failed, made = await _call(
            client,
            asking,
            AGENT_CREATE_TOOL_NAME,
            name="Deploys",
            description="Ships releases through staging",
        )
        assert not failed, made
        conversations = SqlAlchemyConversationStore(db_uri)
        thread = conversations.create_conversation(
            title="Deploys", agent_id=NATIVE_AGENT_ID, project_id=made["id"]
        )
        conversations.set_labels(thread.id, {THREAD_LABEL_KEY: made["id"]})
        SqlAlchemyPermissionStore(db_uri).grant(ALICE, thread.id, LEVEL_OWNER)
        assert WRAPPER_LABEL_KEY not in _labels(db_uri, thread.id)

        loaded = await client.get(f"/v1/sessions/{thread.id}", headers=HEADERS)
        assert loaded.status_code == 200, loaded.text
        labels = loaded.json()["labels"]
        assert labels[WRAPPER_LABEL_KEY] == _WRAPPER
        assert labels[UI_MODE_LABEL_KEY] == UI_MODE_TERMINAL_VALUE
        assert _labels(db_uri, thread.id)[WRAPPER_LABEL_KEY] == _WRAPPER
        await _set_auto_mode(client, thread.id)
    finally:
        for undo in unregister:
            undo()
