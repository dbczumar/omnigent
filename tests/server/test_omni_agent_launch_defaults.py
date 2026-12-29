"""An agent's sessions start on the host's strongest model at Medium effort.

Omni, a person's agents, their task workers and automation runs all belong to an
agent's project. The first time such a session launches on a host, it's pinned
to the strongest model that host's harness lists, chosen from the list, and to
Medium effort. Sessions outside an agent's project, and anything a person
already picked, are left alone.
"""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from omnigent.factory import tickets
from omnigent.factory.identity_store import SqlAlchemyProjectIdentityStore
from omnigent.factory.ticket_workers import TicketWorkers, open_ticket_worker
from omnigent.host.frames import (
    HOST_CAPABILITIES,
    HostHelloFrame,
    HostLaunchRunnerFrame,
    HostListWorktreesFrame,
    HostModelOptionsFrame,
    HostStatFrame,
    decode_host_frame,
)
from omnigent.omni_agents.launch_defaults import (
    DEFAULT_AGENT_EFFORT,
    DEFAULTS_APPLIED_LABEL_KEY,
    apply_agent_launch_defaults,
    register_project_reader,
    strongest_model,
)
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.host_store import HostStore
from tests.server.routes.test_factory_identity_routes import _NoSocket
from tests.server.routes.test_factory_identity_sessions import (  # noqa: F401
    ALICE,
    NATIVE_AGENT_ID,
    client_for,
)
from tests.server.test_factory_ticket_workers import _board, _caller, _settled

MALLORY = "mallory@example.com"

# What a Claude Code host lists when its own default is the lighter model.
CLAUDE_ROWS = [
    {"id": "haiku", "model": "claude-haiku-4-5", "displayName": "Haiku 4.5", "isDefault": True},
    {"id": "sonnet", "model": "claude-sonnet-4-6", "displayName": "Sonnet 4.6"},
    {"id": "opus", "model": "claude-opus-5-5", "displayName": "Opus 5.5"},
]


class TestStrongestModel:
    def test_the_strongest_family_beats_the_harness_default(self) -> None:
        assert strongest_model(CLAUDE_ROWS) == "opus"

    def test_without_opus_a_full_model_still_beats_the_default_haiku(self) -> None:
        # Claude Code runs no Auto mode on Haiku, so a fuller model must win.
        assert strongest_model([CLAUDE_ROWS[0], CLAUDE_ROWS[1]]) == "sonnet"

    def test_a_newer_model_wins_without_naming_it(self) -> None:
        rows = [
            {"id": "claude-opus-5-5", "model": "claude-opus-5-5"},
            {"id": "claude-opus-5-6", "model": "claude-opus-5-6"},
            {"id": "claude-sonnet-5-6", "model": "claude-sonnet-5-6"},
        ]
        assert strongest_model(rows) == "claude-opus-5-6"

    def test_codex_takes_the_newest_full_model_over_a_newer_mini(self) -> None:
        rows = [
            {"id": "gpt-5.4", "model": "gpt-5.4", "isDefault": True},
            {"id": "gpt-5.5", "model": "gpt-5.5"},
            {"id": "gpt-5.6-mini", "model": "gpt-5.6-mini"},
        ]
        assert strongest_model(rows) == "gpt-5.5"

    def test_date_stamps_dont_count_as_versions(self) -> None:
        rows = [
            {"id": "claude-opus-4-5-20251101", "model": "claude-opus-4-5-20251101"},
            {"id": "claude-opus-5-5", "model": "claude-opus-5-5"},
        ]
        assert strongest_model(rows) == "claude-opus-5-5"

    def test_opt_in_fable_only_when_its_all_there_is(self) -> None:
        fable = {"id": "fable", "model": "claude-fable-5-2"}
        assert strongest_model([fable, *CLAUDE_ROWS]) == "opus"
        assert strongest_model([fable]) == "fable"

    def test_a_concrete_row_beats_its_aliases(self) -> None:
        rows = [
            {"id": "default", "model": "claude-opus-5-5"},
            {"id": "opus[1m]", "model": "claude-opus-5-5"},
            {"id": "opus", "model": "claude-opus-5-5"},
        ]
        assert strongest_model(rows) == "opus"

    def test_no_usable_rows(self) -> None:
        assert strongest_model([]) is None
        assert strongest_model([{"model": "no-id"}, "junk", {"id": ""}]) is None


class _Conv:
    def __init__(self, **fields: Any) -> None:
        self.id = "conv"
        self.project_id = "agent"
        self.parent_conversation_id = None
        self.model_override = None
        self.reasoning_effort = None
        self.labels: dict[str, str] = {}
        self.__dict__.update(fields)


class _Store:
    """One session, and every write the defaults make to it."""

    def __init__(self, conv: _Conv) -> None:
        self.conv = conv
        self.updates: list[dict[str, Any]] = []

    def get_conversation(self, conversation_id: str) -> _Conv:
        return self.conv

    def update_conversation_with_changes(
        self, conversation_id: str, label_updates: dict[str, str] | None = None, **fields: Any
    ) -> None:
        self.updates.append(fields)
        self.conv.__dict__.update(fields)
        self.conv.labels.update(label_updates or {})


class _Project:
    def __init__(self, config: dict[str, Any]) -> None:
        self.config = config


@pytest.fixture
def agent_projects() -> Any:
    projects = {"agent": _Project({"omni_agent": {"v": 1}}), "plain": _Project({})}
    register_project_reader(projects.get)
    yield projects
    register_project_reader(None)


async def _rows(_harness: str) -> list[dict[str, Any]]:
    return CLAUDE_ROWS


async def _apply(store: _Store, rows: Any = _rows, **kwargs: Any) -> None:
    await apply_agent_launch_defaults(store.conv, store, "claude-native", rows, **kwargs)  # type: ignore[arg-type]


@pytest.mark.usefixtures("agent_projects")
class TestApplyDefaults:
    async def test_fills_the_model_and_effort_nobody_picked(self) -> None:
        store = _Store(_Conv())
        await _apply(store)
        assert store.updates == [{"reasoning_effort": "medium", "model_override": "opus"}]
        assert DEFAULTS_APPLIED_LABEL_KEY in store.conv.labels

    async def test_keeps_what_a_person_picked(self) -> None:
        store = _Store(_Conv(model_override="haiku"))
        await _apply(store)
        assert store.updates == [{"reasoning_effort": "medium"}]

    async def test_a_later_default_pick_survives_relaunches(self) -> None:
        store = _Store(_Conv())
        await _apply(store)
        store.conv.model_override = store.conv.reasoning_effort = None
        await _apply(store)
        assert (store.conv.model_override, store.conv.reasoning_effort) == (None, None)

    async def test_a_pick_made_while_the_host_listed_models_wins(self) -> None:
        store = _Store(_Conv())

        async def slow(_harness: str) -> list[dict[str, Any]]:
            store.conv.model_override = "haiku"
            return CLAUDE_ROWS

        await _apply(store, slow)
        assert store.conv.model_override == "haiku"

    async def test_leaves_sessions_outside_an_agent_alone(self) -> None:
        for conv in (
            _Conv(project_id="plain"),
            _Conv(project_id=None),
            _Conv(parent_conversation_id="p"),
        ):
            store = _Store(conv)
            await _apply(store)
            assert store.updates == []

    async def test_a_host_that_cant_list_models_yet_is_asked_again(self) -> None:
        async def cold(_harness: str) -> list[dict[str, Any]]:
            raise TimeoutError

        store = _Store(_Conv())
        await _apply(store, cold)
        assert store.updates == [{"reasoning_effort": DEFAULT_AGENT_EFFORT}]
        assert DEFAULTS_APPLIED_LABEL_KEY not in store.conv.labels
        await _apply(store)
        assert store.conv.model_override == "opus"

    async def test_a_harness_switch_pins_again(self) -> None:
        store = _Store(_Conv())
        await _apply(store)
        store.conv.model_override = store.conv.reasoning_effort = None
        await _apply(store, after_harness_switch=True)
        assert (store.conv.model_override, store.conv.reasoning_effort) == ("opus", "medium")

    async def test_an_unusable_model_id_is_not_saved(self) -> None:
        async def bad(_harness: str) -> list[dict[str, Any]]:
            return [{"id": "--dangerously-skip", "model": "claude-opus-9"}, *CLAUDE_ROWS[1:]]

        store = _Store(_Conv())
        await _apply(store, bad)
        assert store.conv.model_override == "opus"

    async def test_a_failing_store_never_fails_the_launch(self) -> None:
        store = _Store(_Conv())

        def broken(*_args: Any, **_kwargs: Any) -> None:
            raise RuntimeError("db down")

        store.update_conversation_with_changes = broken  # type: ignore[method-assign]
        await _apply(store)


@contextlib.asynccontextmanager
async def _claude_host(
    app: Any, db_uri: str, owner: str = ALICE
) -> AsyncIterator[tuple[str, list[str]]]:
    """A connected host of *owner*'s that lists Claude Code's models and launches runners."""
    host_id = uuid.uuid4().hex
    app.state.host_store = HostStore(db_uri)
    HostStore(db_uri).upsert_on_connect(host_id, f"{owner}-host", owner)
    hello = HostHelloFrame(
        version="0.1.0-test",
        frame_protocol_version=1,
        name=f"{owner}-host",
        capabilities=HOST_CAPABILITIES,
    )
    conn = app.state.host_registry.register(
        host_id=host_id, ws=_NoSocket(), hello=hello, owner=owner
    )
    launched: list[str] = []

    async def answer() -> None:
        while (queued := await conn.outbound_queue.get()) is not None:
            frame = decode_host_frame(queued.data)
            if isinstance(frame, HostStatFrame):
                pending, reply = conn.pending_stats, {"status": "ok", "exists": True}
                reply |= {"type": "directory", "canonical_path": frame.path, "error": None}
            elif isinstance(frame, HostListWorktreesFrame):
                pending = conn.pending_list_worktrees
                reply = {"status": "failed", "error": "not a git repository"}
            elif isinstance(frame, HostModelOptionsFrame):
                pending = conn.pending_model_options
                reply = {"status": "ok", "models": CLAUDE_ROWS, "routable_models": []}
            elif isinstance(frame, HostLaunchRunnerFrame):
                launched.append(frame.session_id or "")
                pending, reply = conn.pending_launches, {"status": "launched", "error": None}
            else:
                continue
            future = pending.pop(frame.request_id, None)
            if future is not None and not future.done():
                future.set_result(reply)

    task = asyncio.create_task(answer())
    try:
        yield host_id, launched
    finally:
        conn.outbound_queue.put_nowait(None)
        with contextlib.suppress(Exception):
            await asyncio.wait_for(task, timeout=1.0)
        task.cancel()


async def _launch(app: Any, db_uri: str, conversation_id: str, host_id: str) -> Any:
    from omnigent.server.routes._sessions.helpers import _launch_runner_on_host

    store = SqlAlchemyConversationStore(db_uri)
    conv = store.get_conversation(conversation_id)
    assert conv is not None
    conn = app.state.host_registry.get(host_id)
    await _launch_runner_on_host(conv, store, app.state.host_registry, conn)
    return store.get_conversation(conversation_id)


async def test_an_agents_task_worker_and_chat_start_on_the_strongest_model_at_medium(
    client_for: Any,  # noqa: F811
    db_uri: str,
    tmp_path: Path,
) -> None:
    app, project_id, role_id, _turns = await _board(client_for("factory"), db_uri, agent=True)
    factory = app.state.factory
    workspace = tmp_path / "work"
    workspace.mkdir()
    store = SqlAlchemyConversationStore(db_uri)
    async with _claude_host(app, db_uri) as (host_id, launched):
        SqlAlchemyProjectIdentityStore(db_uri).update_identity(
            project_id,
            role_id,
            actor_user_id=ALICE,
            session_overrides={"host_id": host_id, "workspace": str(workspace)},
        )
        workers = TicketWorkers(app, factory)
        workers.start()
        try:
            ticket = tickets.create_ticket(
                factory,
                _caller(app, project_id),
                title="Fix the login form",
                labels=[{"key": "assignee", "value": role_id}],
            )
            await _settled(workers)
        finally:
            await workers.stop()
        worker = open_ticket_worker(factory, factory.project(project_id), ticket["id"], role_id)
        assert worker is not None
        if worker.id not in launched:
            worker = await _launch(app, db_uri, worker.id, host_id)
        assert (worker.model_override, worker.reasoning_effort) == ("opus", "medium")

        # A person's chat with the agent, as the app makes it, launches the same way.
        chat = store.create_conversation(
            title="Chat",
            agent_id=worker.agent_id,
            host_id=host_id,
            workspace=str(workspace),
            project_id=project_id,
        )
        started = await _launch(app, db_uri, chat.id, host_id)
        assert (started.model_override, started.reasoning_effort) == ("opus", "medium")

        # A switch to another provider's harness drops the pin but keeps the
        # runner, so the switch itself re-pins from the host's list.
        from omnigent.server.routes._sessions.helpers import (
            apply_agent_defaults_after_harness_switch,
        )

        store.update_conversation(
            chat.id, _unset_model_override=True, _unset_reasoning_effort=True
        )
        await apply_agent_defaults_after_harness_switch(chat.id, store, app.state.host_registry)
        switched = store.get_conversation(chat.id)
        assert switched is not None
        assert (switched.model_override, switched.reasoning_effort) == ("opus", "medium")

        # Someone picks Haiku by hand: a relaunch keeps it.
        store.update_conversation(chat.id, model_override="haiku", reasoning_effort="low")
        relaunched = await _launch(app, db_uri, chat.id, host_id)
        assert (relaunched.model_override, relaunched.reasoning_effort) == ("haiku", "low")

        # A session outside any agent keeps its harness's own default.
        plain = store.create_conversation(
            title="Plain",
            agent_id=worker.agent_id,
            host_id=host_id,
            workspace=str(workspace),
        )
        untouched = await _launch(app, db_uri, plain.id, host_id)
        assert (untouched.model_override, untouched.reasoning_effort) == (None, None)


async def test_the_composer_reads_the_model_and_effort_the_first_launch_pins(
    client_for: Any,  # noqa: F811
    db_uri: str,
    tmp_path: Path,
) -> None:
    client = client_for("factory")
    app, project_id, _role_id, _turns = await _board(client, db_uri, agent=True)
    workspace = tmp_path / "work"
    workspace.mkdir()
    store = SqlAlchemyConversationStore(db_uri)
    async with _claude_host(app, db_uri) as (host_id, _launched):
        url = f"/v1/hosts/{host_id}/harnesses/claude-native/agent-defaults"
        alice = {"X-Forwarded-Email": ALICE}
        shown = (await client.get(url, params={"project_id": project_id}, headers=alice)).json()
        assert shown == {"model": "opus", "effort": "medium"}

        chat = store.create_conversation(
            title="Chat",
            agent_id=NATIVE_AGENT_ID,
            host_id=host_id,
            workspace=str(workspace),
            project_id=project_id,
        )
        started = await _launch(app, db_uri, chat.id, host_id)
        assert (started.model_override, started.reasoning_effort) == (
            shown["model"],
            shown["effort"],
        )

        unknown = await client.get(url, params={"project_id": "not-a-project"}, headers=alice)
        assert unknown.status_code == 404


async def test_only_a_caller_who_can_read_the_agent_sees_its_launch_defaults(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    app, project_id, _role_id, _turns = await _board(client, db_uri, agent=True)
    params = {"project_id": project_id}
    async with _claude_host(app, db_uri, owner=MALLORY) as (host_id, _launched):
        url = f"/v1/hosts/{host_id}/harnesses/claude-native/agent-defaults"
        refused = await client.get(url, params=params, headers={"X-Forwarded-Email": MALLORY})
        assert refused.status_code == 404
        assert (
            refused.json()
            == (
                await client.get(
                    url,
                    params={"project_id": "not-a-project"},
                    headers={"X-Forwarded-Email": MALLORY},
                )
            ).json()
        )
    async with _claude_host(app, db_uri) as (host_id, _launched):
        url = f"/v1/hosts/{host_id}/harnesses/claude-native/agent-defaults"
        owner = await client.get(url, params=params, headers={"X-Forwarded-Email": ALICE})
        assert owner.json() == {"model": "opus", "effort": "medium"}


async def test_a_plain_chat_reads_the_strongest_model_at_medium_on_its_own_host(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    app, _project_id, _role_id, _turns = await _board(client, db_uri, agent=True)
    async with _claude_host(app, db_uri) as (host_id, _launched):
        url = f"/v1/hosts/{host_id}/harnesses/claude-native/chat-defaults"
        shown = await client.get(url, headers={"X-Forwarded-Email": ALICE})
        assert shown.status_code == 200, shown.text
        assert shown.json() == {"model": "opus", "effort": "medium"}
        refused = await client.get(url, headers={"X-Forwarded-Email": MALLORY})
        assert refused.status_code == 403
