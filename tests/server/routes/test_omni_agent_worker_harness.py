"""An agent's worker harness: Managers set it, and only workers started afterwards use it."""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from omnigent.factory.identity_store import SqlAlchemyProjectIdentityStore
from omnigent.native.native_coding_agents import CLAUDE_NATIVE_AGENT_NAME, CODEX_NATIVE_AGENT_NAME
from omnigent.server.auth import LEVEL_EDIT, LEVEL_MANAGE
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.server.routes.test_factory_identity_sessions import (
    AGENT_SPECS,
    ALICE,
    HEADERS,
    NATIVE_AGENT_ID,
    PROJECT_AGENT_ID,
    _native_copy_id,
    _online_host,
    _project_without_agents,
    _start,
    client_for,  # noqa: F401 - fixture
)
from tests.server.routes.test_factory_routes import AS_BOB, BOB, _share

pytestmark = pytest.mark.asyncio

# A minimal agent block; only its presence makes the project an agent here.
AGENT_BLOCK = {"v": 1, "description": "", "instructions": "", "builtin": None}


async def _agent_board(client: Any, db_uri: str, monkeypatch: pytest.MonkeyPatch) -> tuple:
    """An agent's board with one agentless role on a host that has Claude and Codex."""
    app = client._transport.app
    project_id, role = await _project_without_agents(client, db_uri)
    SqlAlchemyProjectStore(db_uri).update(
        project_id,
        user_id=ALICE,
        config={"workspace": "/work/p", "omni_agent": dict(AGENT_BLOCK)},
    )
    host_id = _online_host(app, monkeypatch)
    app.state.host_store.upsert_on_connect(
        host_id,
        "Agent host",
        ALICE,
        configured_harnesses={"claude-native": True, "codex-native": True},
    )
    identities = SqlAlchemyProjectIdentityStore(db_uri)
    identities.update_identity(
        project_id,
        role,
        actor_user_id=ALICE,
        session_overrides={"workspace": "/work/reviewer", "host_id": host_id},
    )
    second = identities.create_identity(
        project_id,
        actor_user_id=ALICE,
        name="Engineer",
        agent_id=None,
        session_overrides={"workspace": "/work/engineer", "host_id": host_id},
    )
    return project_id, role, second.id


def _path(project_id: str) -> str:
    return f"/v1/projects/{project_id}/worker-harness"


async def test_new_workers_take_the_managers_choice_and_running_ones_keep_theirs(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Switching the worker harness moves the next worker to it, leaves the running
    worker on its harness, and is refused to an Editor but allowed to a Manager."""
    monkeypatch.setitem(
        AGENT_SPECS, uuid.uuid4().hex, (CODEX_NATIVE_AGENT_NAME, "harness: codex-native")
    )
    client = client_for("factory")
    app = client._transport.app
    store = app.state.factory.conversation_store
    project_id, first, second = await _agent_board(client, db_uri, monkeypatch)

    shown = await client.get(_path(project_id), headers=HEADERS)
    assert shown.status_code == 200, shown.text
    assert (shown.json()["worker_harness"], shown.json()["is_default"]) == ("claude-native", True)
    assert {o["harness"]: o["ready"] for o in shown.json()["options"]}["codex-native"] is None

    running = await _start(client, project_id, first)
    assert running.status_code == 200, running.text
    running_id = running.json()["session_id"]
    claude_copy = _native_copy_id(project_id, first, CLAUDE_NATIVE_AGENT_NAME)
    assert store.get_conversation(running_id).agent_id == claude_copy

    # An Editor can't change it; a Manager can.
    _share(db_uri, project_id, LEVEL_EDIT)
    refused = await client.put(_path(project_id), json={"harness": "codex"}, headers=AS_BOB)
    assert refused.status_code == 403, refused.text
    assert (await client.get(_path(project_id), headers=HEADERS)).json()["is_default"]
    _share(db_uri, project_id, LEVEL_MANAGE)
    switched = await client.put(_path(project_id), json={"harness": "codex"}, headers=AS_BOB)
    assert switched.status_code == 200, switched.text
    assert (switched.json()["worker_harness"], switched.json()["is_default"]) == (
        "codex-native",
        False,
    )

    # The running worker keeps Claude, even when its role is started again.
    joined = await _start(client, project_id, first)
    assert joined.status_code == 200, joined.text
    assert joined.json()["session_id"] == running_id
    assert store.get_conversation(running_id).agent_id == claude_copy

    # Workers started from now on run Codex: another role, and the first role's next one.
    fresh = await _start(client, project_id, second)
    assert fresh.status_code == 200, fresh.text
    assert store.get_conversation(fresh.json()["session_id"]).agent_id == _native_copy_id(
        project_id, second, CODEX_NATIVE_AGENT_NAME
    )
    assert await store.delete_conversation(running_id)
    restarted = await _start(client, project_id, first)
    assert restarted.status_code == 200, restarted.text
    assert store.get_conversation(restarted.json()["session_id"]).agent_id == _native_copy_id(
        project_id, first, CODEX_NATIVE_AGENT_NAME
    )


@pytest.mark.parametrize(
    ("codex_spec", "harness", "reason"),
    [
        ("harness: codex-native\n    yolo: true", "codex-native", "skips approval"),
        ("harness: codex-native", "claude-sdk", "not native"),
        ("harness: codex-native", "no-such-harness", "unknown"),
    ],
)
async def test_a_worker_harness_that_breaks_launch_rules_is_refused(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
    codex_spec: str,
    harness: str,
    reason: str,
) -> None:
    """The owner can't pick a harness that isn't native or whose agent skips approval."""
    monkeypatch.setitem(AGENT_SPECS, uuid.uuid4().hex, (CODEX_NATIVE_AGENT_NAME, codex_spec))
    client = client_for("factory")
    project_id, _, _ = await _agent_board(client, db_uri, monkeypatch)
    refused = await client.put(_path(project_id), json={"harness": harness}, headers=HEADERS)
    assert refused.status_code in (400, 422), (reason, refused.text)
    assert (await client.get(_path(project_id), headers=HEADERS)).json()["is_default"]


async def test_an_ordinary_project_has_no_worker_harness(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Only agents' boards have the setting; an ordinary project answers not found."""
    client = client_for("factory")
    project_id, _ = await _project_without_agents(client, db_uri)
    for call in (
        client.get(_path(project_id), headers=HEADERS),
        client.put(_path(project_id), json={"harness": "codex"}, headers=HEADERS),
    ):
        assert (await call).status_code == 404


@pytest.mark.parametrize(
    "reported",
    [None, {"claude-native": True, "codex-native": "needs-auth"}],
    ids=["unreported", "advisory"],
)
async def test_the_choice_applies_on_hosts_without_a_definite_report(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
    reported: dict[str, Any] | None,
) -> None:
    """A host that hasn't reported Codex as missing still gets the chosen harness: a save
    isn't refused and the next worker starts on it."""
    monkeypatch.setitem(
        AGENT_SPECS, uuid.uuid4().hex, (CODEX_NATIVE_AGENT_NAME, "harness: codex-native")
    )
    client = client_for("factory")
    app = client._transport.app
    project_id, role = await _project_without_agents(client, db_uri)
    host_id = _online_host(app, monkeypatch)
    if reported is not None:
        app.state.host_store.upsert_on_connect(
            host_id, "Agent host", ALICE, configured_harnesses=reported
        )
    SqlAlchemyProjectStore(db_uri).update(
        project_id,
        user_id=ALICE,
        config={"workspace": "/work/p", "host_id": host_id, "omni_agent": dict(AGENT_BLOCK)},
    )
    SqlAlchemyProjectIdentityStore(db_uri).update_identity(
        project_id, role, actor_user_id=ALICE, session_overrides={"workspace": "/work/reviewer"}
    )
    saved = await client.put(_path(project_id), json={"harness": "codex"}, headers=HEADERS)
    assert saved.status_code == 200, saved.text
    started = await _start(client, project_id, role)
    assert started.status_code == 200, started.text
    session = app.state.factory.conversation_store.get_conversation(started.json()["session_id"])
    assert session.agent_id == _native_copy_id(project_id, role, CODEX_NATIVE_AGENT_NAME)


async def test_an_editor_without_factory_of_their_own_cant_switch_a_shared_agents_thread(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A shared agent's Editor needn't opt in to Factory to chat in it; the harness
    switch refuses them all the same."""
    client = client_for("factory")
    factory = client._transport.app.state.factory
    created = await client.post("/v1/omni-agents", json={"name": "Ops"}, headers=HEADERS)
    assert created.status_code == 200, created.text
    agent = created.json()
    opened = await client.get(f"/v1/omni-agents/{agent['id']}/thread", headers=HEADERS)
    assert opened.status_code == 200, opened.text
    _share(db_uri, agent["project_id"], LEVEL_EDIT)
    thread = await client.post(
        "/v1/sessions",
        json={
            "agent_id": NATIVE_AGENT_ID,
            "project_id": agent["project_id"],
            "initial_items": [],
        },
        headers=AS_BOB,
    )
    assert thread.status_code == 201, thread.text
    enabled_for = factory._enabled_for
    monkeypatch.setattr(factory, "_enabled_for", lambda owner: owner != BOB and enabled_for(owner))

    refused = await client.post(
        f"/v1/sessions/{thread.json()['id']}/switch-harness",
        json={"agent_id": PROJECT_AGENT_ID},
        headers=AS_BOB,
    )
    assert refused.status_code == 403, refused.text
    assert "Managers" in refused.text
