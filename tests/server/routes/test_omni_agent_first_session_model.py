"""An agent's first chat runs on the model and effort saved for it, however the two raced.

The app starts a new agent's chat right after the agent is created, and saves the
agent's model and effort on its own request. A chat started before that save pins the
defaults it found, so the save must reach it. A chat started after the save starts on
it, as before. The move runs in the background after the save, so these tests await
the move task the route started rather than sleeping.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from omnigent.entities import NewConversationItem
from omnigent.entities.conversation import MessageData
from omnigent.stores.conversation_store import ConversationStore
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


@pytest.fixture
def moves(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[Any]]:
    """Collects the background move tasks a PATCH starts, so a test can await them."""
    started: list[Any] = []
    original = ConversationStore.create_background_task

    def capture(self: Any, coroutine: Any, *, name: str | None = None) -> Any:
        task = original(self, coroutine, name=name)
        started.append(task)
        return task

    monkeypatch.setattr(ConversationStore, "create_background_task", capture)
    yield started


async def _settled(started: list[Any]) -> None:
    while started:
        await started.pop(0)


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


async def _save(client: Any, agent_id: str, body: dict[str, Any]) -> None:
    saved = await client.patch(f"/v1/omni-agents/{agent_id}", json=body, headers=HEADERS)
    assert saved.status_code == 200, saved.text


async def test_chats_started_before_the_model_is_saved_run_on_the_saved_model(
    client_for: Any,  # noqa: F811
    db_uri: str,
    tmp_path: Path,
    moves: list[Any],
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

        await _save(client, agent["id"], {"model": "opus-5-5", "effort": "medium"})
        await _settled(moves)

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
    moves: list[Any],
) -> None:
    client = client_for("factory")
    app = client._transport.app
    chats = SqlAlchemyConversationStore(db_uri)
    async with _claude_host(app, db_uri, rows=SONNET_DEFAULT_ROWS) as (host_id, _launched):
        agent = (
            await client.post("/v1/omni-agents", json={"name": "Writer"}, headers=HEADERS)
        ).json()
        await _save(client, agent["id"], {"model": "opus-5-5", "effort": "medium"})
        await _settled(moves)
        chat_id = await _first_chat(client, agent["id"], host_id, tmp_path)
        first = chats.get_conversation(chat_id)
        assert first is not None
        assert (first.model_override, first.reasoning_effort) == ("opus-5-5", "medium")


async def test_a_model_or_effort_a_person_picked_before_sending_is_left_alone(
    client_for: Any,  # noqa: F811
    db_uri: str,
    tmp_path: Path,
    moves: list[Any],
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

        await _save(client, agent["id"], {"model": "opus-5-5", "effort": "medium"})
        await _settled(moves)

        both = chats.get_conversation(picked_both)
        assert both is not None
        assert (both.model_override, both.reasoning_effort) == ("claude-haiku-5-5", "low")
        # Only the effort was picked, so the model still follows the agent's default.
        effort_only = chats.get_conversation(picked_effort)
        assert effort_only is not None
        assert (effort_only.model_override, effort_only.reasoning_effort) == ("opus-5-5", "low")


async def test_a_chat_someone_sent_to_is_left_alone(
    client_for: Any,  # noqa: F811
    db_uri: str,
    tmp_path: Path,
    moves: list[Any],
) -> None:
    client = client_for("factory")
    app = client._transport.app
    chats = SqlAlchemyConversationStore(db_uri)
    async with _claude_host(app, db_uri, rows=SONNET_DEFAULT_ROWS) as (host_id, _launched):
        agent = (
            await client.post("/v1/omni-agents", json={"name": "Sent"}, headers=HEADERS)
        ).json()
        sent_id = await _first_chat(client, agent["id"], host_id, tmp_path)
        unsent_id = await _first_chat(client, agent["id"], host_id, tmp_path)
        chats.append(
            sent_id,
            [
                NewConversationItem(
                    type="message",
                    response_id=f"resp_{uuid.uuid4().hex}",
                    status="completed",
                    stable_id=uuid.uuid4().hex,
                    data=MessageData(
                        role="user", content=[{"type": "input_text", "text": "Hello"}]
                    ),
                )
            ],
        )

        await _save(client, agent["id"], {"model": "opus-5-5", "effort": "medium"})
        await _settled(moves)

        sent = chats.get_conversation(sent_id)
        assert sent is not None
        assert (sent.model_override, sent.reasoning_effort) == ("sonnet-5-5", "medium")
        # The chat nobody sent to moves, so the check is what keeps the sent one.
        unsent = chats.get_conversation(unsent_id)
        assert unsent is not None
        assert (unsent.model_override, unsent.reasoning_effort) == ("opus-5-5", "medium")


async def test_a_save_still_succeeds_when_the_unsent_chat_scan_raises(
    client_for: Any,  # noqa: F811
    db_uri: str,
    tmp_path: Path,
    moves: list[Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = client_for("factory")
    app = client._transport.app
    chats = SqlAlchemyConversationStore(db_uri)

    def broken_scan(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("scan failed")

    monkeypatch.setattr(
        SqlAlchemyConversationStore, "list_project_conversation_ids_page", broken_scan
    )
    async with _claude_host(app, db_uri, rows=SONNET_DEFAULT_ROWS) as (host_id, _launched):
        agent = (
            await client.post("/v1/omni-agents", json={"name": "Robust"}, headers=HEADERS)
        ).json()
        await _save(client, agent["id"], {"model": "opus-5-5", "effort": "medium"})
        # The move task swallows the scan error; awaiting it must not raise.
        await _settled(moves)
        monkeypatch.undo()
        # The save is what a new chat reads, so it went through despite the failed scan.
        chat_id = await _first_chat(client, agent["id"], host_id, tmp_path)
        chat = chats.get_conversation(chat_id)
        assert chat is not None
        assert (chat.model_override, chat.reasoning_effort) == ("opus-5-5", "medium")


async def test_an_effort_only_change_moves_unsent_chats_effort(
    client_for: Any,  # noqa: F811
    db_uri: str,
    tmp_path: Path,
    moves: list[Any],
) -> None:
    client = client_for("factory")
    app = client._transport.app
    chats = SqlAlchemyConversationStore(db_uri)
    async with _claude_host(app, db_uri, rows=SONNET_DEFAULT_ROWS) as (host_id, _launched):
        agent = (
            await client.post("/v1/omni-agents", json={"name": "Effort"}, headers=HEADERS)
        ).json()
        chat_id = await _first_chat(client, agent["id"], host_id, tmp_path)
        await _save(client, agent["id"], {"model": "opus-5-5", "effort": "medium"})
        await _settled(moves)
        await _save(client, agent["id"], {"effort": "high"})
        await _settled(moves)
        chat = chats.get_conversation(chat_id)
        assert chat is not None
        assert (chat.model_override, chat.reasoning_effort) == ("opus-5-5", "high")


async def test_clearing_the_saved_model_moves_unsent_chats_back_to_the_host_default(
    client_for: Any,  # noqa: F811
    db_uri: str,
    tmp_path: Path,
    moves: list[Any],
) -> None:
    client = client_for("factory")
    app = client._transport.app
    chats = SqlAlchemyConversationStore(db_uri)
    async with _claude_host(app, db_uri, rows=SONNET_DEFAULT_ROWS) as (host_id, _launched):
        agent = (
            await client.post("/v1/omni-agents", json={"name": "Clearer"}, headers=HEADERS)
        ).json()
        chat_id = await _first_chat(client, agent["id"], host_id, tmp_path)
        await _save(client, agent["id"], {"model": "opus-5-5", "effort": "medium"})
        await _settled(moves)
        chat = chats.get_conversation(chat_id)
        assert chat is not None and chat.model_override == "opus-5-5"

        await _save(client, agent["id"], {"model": None})
        await _settled(moves)
        chat = chats.get_conversation(chat_id)
        assert chat is not None
        assert (chat.model_override, chat.reasoning_effort) == ("sonnet-5-5", "medium")


async def test_a_model_id_saved_in_another_spelling_reaches_unsent_chats_as_a_fresh_chat_gets_it(
    client_for: Any,  # noqa: F811
    db_uri: str,
    tmp_path: Path,
    moves: list[Any],
) -> None:
    client = client_for("factory")
    app = client._transport.app
    chats = SqlAlchemyConversationStore(db_uri)
    async with _claude_host(app, db_uri, rows=SONNET_DEFAULT_ROWS) as (host_id, _launched):
        agent = (
            await client.post("/v1/omni-agents", json={"name": "Aliased"}, headers=HEADERS)
        ).json()
        chat_id = await _first_chat(client, agent["id"], host_id, tmp_path)
        await _save(client, agent["id"], {"model": "claude-opus-5-5"})
        await _settled(moves)
        fresh_id = await _first_chat(client, agent["id"], host_id, tmp_path)
        moved = chats.get_conversation(chat_id)
        fresh = chats.get_conversation(fresh_id)
        assert moved is not None and fresh is not None
        assert moved.model_override != "sonnet-5-5"
        assert moved.model_override == fresh.model_override


async def test_an_unsent_chat_kept_on_the_saved_spelling_still_follows_a_later_save(
    client_for: Any,  # noqa: F811
    db_uri: str,
    tmp_path: Path,
    moves: list[Any],
) -> None:
    client = client_for("factory")
    app = client._transport.app
    chats = SqlAlchemyConversationStore(db_uri)
    async with _claude_host(app, db_uri, rows=GATEWAY_ROWS) as (host_id, _launched):
        agent = (
            await client.post("/v1/omni-agents", json={"name": "Gateway"}, headers=HEADERS)
        ).json()
        await _save(client, agent["id"], {"model": "claude-sonnet-5-5"})
        chat_id = await _first_chat(client, agent["id"], host_id, tmp_path)
        # A chat made before this deploy holds the saved spelling, not the host's route.
        chats.update_conversation_with_changes(chat_id, model_override="claude-sonnet-5-5")
        await _save(client, agent["id"], {"model": "claude-opus-5-5"})
        await _settled(moves)
        moved = chats.get_conversation(chat_id)
        assert moved is not None
        assert moved.model_override == "gw.claude-opus-5-5"


# A gateway host whose default is its Opus. It lists Sonnet under the gateway's own id,
# which is how the saved bare "claude-sonnet-5-5" has to be found.
GATEWAY_ROWS = [
    {"id": "gw.claude-opus-5-5", "model": "gw.claude-opus-5-5", "isDefault": True},
    {"id": "gw.claude-sonnet-5-5", "model": "gw.claude-sonnet-5-5"},
]


async def test_chats_on_an_agent_saved_on_sonnet_run_on_sonnet_under_the_hosts_own_id(
    client_for: Any,  # noqa: F811
    db_uri: str,
    tmp_path: Path,
    moves: list[Any],
) -> None:
    client = client_for("factory")
    app = client._transport.app
    chats = SqlAlchemyConversationStore(db_uri)
    async with _claude_host(app, db_uri, rows=GATEWAY_ROWS) as (host_id, _launched):
        agent = (
            await client.post("/v1/omni-agents", json={"name": "Sonnet"}, headers=HEADERS)
        ).json()
        await _save(client, agent["id"], {"model": "claude-sonnet-5-5", "effort": "medium"})
        await _settled(moves)

        # The composer's chip reads the same default before anything is sent.
        shown = await client.get(
            f"/v1/hosts/{host_id}/harnesses/claude-native/agent-defaults",
            params={"project_id": agent["id"]},
            headers=HEADERS,
        )
        assert shown.status_code == 200, shown.text
        assert shown.json() == {"model": "gw.claude-sonnet-5-5", "effort": "medium"}

        for _ in range(2):
            chat_id = await _first_chat(client, agent["id"], host_id, tmp_path)
            chat = chats.get_conversation(chat_id)
            assert chat is not None
            assert (chat.model_override, chat.reasoning_effort) == (
                "gw.claude-sonnet-5-5",
                "medium",
            )


async def test_an_agent_created_then_saved_on_opus_runs_its_first_chat_on_opus(
    client_for: Any,  # noqa: F811
    db_uri: str,
    tmp_path: Path,
    moves: list[Any],
) -> None:
    client = client_for("factory")
    app = client._transport.app
    chats = SqlAlchemyConversationStore(db_uri)
    async with _claude_host(app, db_uri, rows=GATEWAY_ROWS) as (host_id, _launched):
        agent = (
            await client.post("/v1/omni-agents", json={"name": "Opus"}, headers=HEADERS)
        ).json()
        await _save(client, agent["id"], {"model": "claude-opus-5-5", "effort": "medium"})
        await _settled(moves)
        chat_id = await _first_chat(client, agent["id"], host_id, tmp_path)
        chat = chats.get_conversation(chat_id)
        assert chat is not None
        assert (chat.model_override, chat.reasoning_effort) == ("gw.claude-opus-5-5", "medium")
