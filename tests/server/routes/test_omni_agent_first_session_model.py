"""An agent's first chat runs on the model and effort saved for it, however the two raced.

The app starts a new agent's chat right after the agent is created, and saves the
agent's model and effort on its own request. A chat started before that save pins the
defaults it found, so the save must reach it. A chat started after the save starts on
it, as before.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from tests.server.routes.test_factory_identity_sessions import (  # noqa: F401
    ALICE,
    NATIVE_AGENT_ID,
    client_for,
)
from tests.server.test_omni_agent_launch_defaults import _claude_host

# A host whose own default is Sonnet, so a chat started before the save lands on Sonnet.
SONNET_DEFAULT_ROWS = [
    {"id": "sonnet-5-5", "model": "claude-sonnet-5-5", "isDefault": True},
    {"id": "opus-5-5", "model": "claude-opus-5-5"},
]
HEADERS = {"X-Forwarded-Email": ALICE}


async def _first_chat(client: Any, project_id: str, host_id: str, workspace: Path) -> str:
    created = await client.post(
        "/v1/sessions",
        json={
            "project_id": project_id,
            "agent_id": NATIVE_AGENT_ID,
            "host_id": host_id,
            "workspace": str(workspace),
        },
        headers=HEADERS,
    )
    assert created.status_code == 201, created.text
    return str(created.json()["id"])


async def test_chats_started_before_the_model_is_saved_run_on_the_saved_model(
    client_for: Any,  # noqa: F811
    db_uri: str,
    tmp_path: Path,
) -> None:
    client = client_for("factory")
    app = client._transport.app
    chats = SqlAlchemyConversationStore(db_uri)
    async with _claude_host(app, db_uri, rows=SONNET_DEFAULT_ROWS) as (host_id, _launched):
        agent = (
            await client.post("/v1/omni-agents", json={"name": "Builder"}, headers=HEADERS)
        ).json()
        # Two new chats launch on the host's default, before the agent has a saved model.
        first_id = await _first_chat(client, agent["id"], host_id, tmp_path)
        second_id = await _first_chat(client, agent["id"], host_id, tmp_path)
        for chat_id in (first_id, second_id):
            before = chats.get_conversation(chat_id)
            assert before is not None and before.model_override == "sonnet-5-5"

        saved = await client.patch(
            f"/v1/omni-agents/{agent['id']}",
            json={"model": "opus-5-5", "effort": "medium"},
            headers=HEADERS,
        )
        assert saved.status_code == 200, saved.text

        for chat_id in (first_id, second_id):
            chat = chats.get_conversation(chat_id)
            assert chat is not None
            assert (chat.model_override, chat.reasoning_effort) == ("opus-5-5", "medium")

        # A third new chat, started after the save, starts on the saved model too.
        third_id = await _first_chat(client, agent["id"], host_id, tmp_path)
        third = chats.get_conversation(third_id)
        assert third is not None
        assert (third.model_override, third.reasoning_effort) == ("opus-5-5", "medium")


async def test_a_chat_started_after_the_model_is_saved_runs_on_the_saved_model(
    client_for: Any,  # noqa: F811
    db_uri: str,
    tmp_path: Path,
) -> None:
    client = client_for("factory")
    app = client._transport.app
    chats = SqlAlchemyConversationStore(db_uri)
    async with _claude_host(app, db_uri, rows=SONNET_DEFAULT_ROWS) as (host_id, _launched):
        agent = (
            await client.post("/v1/omni-agents", json={"name": "Writer"}, headers=HEADERS)
        ).json()
        saved = await client.patch(
            f"/v1/omni-agents/{agent['id']}",
            json={"model": "opus-5-5", "effort": "medium"},
            headers=HEADERS,
        )
        assert saved.status_code == 200, saved.text
        chat_id = await _first_chat(client, agent["id"], host_id, tmp_path)
        first = chats.get_conversation(chat_id)
        assert first is not None
        assert (first.model_override, first.reasoning_effort) == ("opus-5-5", "medium")


async def test_a_model_or_effort_a_person_picked_before_sending_is_left_alone(
    client_for: Any,  # noqa: F811
    db_uri: str,
    tmp_path: Path,
) -> None:
    client = client_for("factory")
    app = client._transport.app
    chats = SqlAlchemyConversationStore(db_uri)
    async with _claude_host(app, db_uri, rows=SONNET_DEFAULT_ROWS) as (host_id, _launched):
        agent = (
            await client.post("/v1/omni-agents", json={"name": "Reviewer"}, headers=HEADERS)
        ).json()
        # Both chats launch on the host default; then a person picks in each composer.
        picked_both = await _first_chat(client, agent["id"], host_id, tmp_path)
        picked_effort = await _first_chat(client, agent["id"], host_id, tmp_path)
        chats.update_conversation_with_changes(
            picked_both, model_override="claude-haiku-5-5", reasoning_effort="low"
        )
        chats.update_conversation_with_changes(picked_effort, reasoning_effort="low")

        saved = await client.patch(
            f"/v1/omni-agents/{agent['id']}",
            json={"model": "opus-5-5", "effort": "medium"},
            headers=HEADERS,
        )
        assert saved.status_code == 200, saved.text

        both = chats.get_conversation(picked_both)
        assert both is not None
        assert (both.model_override, both.reasoning_effort) == ("claude-haiku-5-5", "low")
        # Only the effort was picked, so the model still follows the agent's default.
        effort_only = chats.get_conversation(picked_effort)
        assert effort_only is not None
        assert (effort_only.model_override, effort_only.reasoning_effort) == ("opus-5-5", "low")


async def test_clearing_the_saved_model_moves_unsent_chats_back_to_the_host_default(
    client_for: Any,  # noqa: F811
    db_uri: str,
    tmp_path: Path,
) -> None:
    client = client_for("factory")
    app = client._transport.app
    chats = SqlAlchemyConversationStore(db_uri)
    async with _claude_host(app, db_uri, rows=SONNET_DEFAULT_ROWS) as (host_id, _launched):
        agent = (
            await client.post("/v1/omni-agents", json={"name": "Clearer"}, headers=HEADERS)
        ).json()
        chat_id = await _first_chat(client, agent["id"], host_id, tmp_path)
        saved = await client.patch(
            f"/v1/omni-agents/{agent['id']}",
            json={"model": "opus-5-5", "effort": "medium"},
            headers=HEADERS,
        )
        assert saved.status_code == 200, saved.text
        assert chats.get_conversation(chat_id).model_override == "opus-5-5"  # type: ignore[union-attr]

        cleared = await client.patch(
            f"/v1/omni-agents/{agent['id']}", json={"model": None}, headers=HEADERS
        )
        assert cleared.status_code == 200, cleared.text
        chat = chats.get_conversation(chat_id)
        assert chat is not None
        assert (chat.model_override, chat.reasoning_effort) == ("sonnet-5-5", "medium")


async def test_a_model_id_saved_in_another_spelling_reaches_unsent_chats_as_a_fresh_chat_gets_it(
    client_for: Any,  # noqa: F811
    db_uri: str,
    tmp_path: Path,
) -> None:
    client = client_for("factory")
    app = client._transport.app
    chats = SqlAlchemyConversationStore(db_uri)
    async with _claude_host(app, db_uri, rows=SONNET_DEFAULT_ROWS) as (host_id, _launched):
        agent = (
            await client.post("/v1/omni-agents", json={"name": "Aliased"}, headers=HEADERS)
        ).json()
        chat_id = await _first_chat(client, agent["id"], host_id, tmp_path)
        saved = await client.patch(
            f"/v1/omni-agents/{agent['id']}",
            json={"model": "claude-opus-5-5"},
            headers=HEADERS,
        )
        assert saved.status_code == 200, saved.text
        fresh_id = await _first_chat(client, agent["id"], host_id, tmp_path)
        moved = chats.get_conversation(chat_id)
        fresh = chats.get_conversation(fresh_id)
        assert moved is not None and fresh is not None
        assert moved.model_override != "sonnet-5-5"
        assert moved.model_override == fresh.model_override
