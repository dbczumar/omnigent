"""Who may answer a prompt, and whose memory each person sees, on the real app.

Drives the real FastAPI app with the permission store and memory feature enabled, using
the same auth headers and helpers as the integration suites it mirrors. Each prompt is
raised by the person whose turn drove it, which is the identity the permission hook
carries, so the rule under test is the one a real session applies.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from omnigent.runtime import pending_elicitations
from omnigent.runtime.agent_cache import AgentCache
from omnigent.server._elicitation_registry import (
    _MAX_RUNNER_PROMPT_OWNERS,
    _runner_prompt_owners,
    parked_prompt_owner,
    pop_runner_prompt_owner,
    remember_runner_prompt_owner,
)
from omnigent.server._elicitation_registry import (
    reset_for_tests as reset_elicitation_registry,
)
from omnigent.server.app import create_app
from omnigent.server.auth import (
    LEVEL_EDIT,
    LEVEL_MANAGE,
    LEVEL_OWNER,
    LEVEL_READ,
    UnifiedAuthProvider,
)
from omnigent.server.feature_flags import FEATURES_ENV_VAR, resolve_feature_flags
from omnigent.server.routes._sessions.common import _TURN_ACTOR_LABEL
from omnigent.stores.agent_store.sqlalchemy_store import SqlAlchemyAgentStore
from omnigent.stores.artifact_store.local import LocalArtifactStore
from omnigent.stores.comment_store.sqlalchemy_store import SqlAlchemyCommentStore
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.file_store.sqlalchemy_store import SqlAlchemyFileStore
from omnigent.stores.host_store import HostStore
from omnigent.stores.memory_store.sqlalchemy_store import SqlAlchemyMemoryStore
from omnigent.stores.permission_store.sqlalchemy_store import SqlAlchemyPermissionStore
from tests.server.integration.test_sessions_attribution import _bind_runner
from tests.server.integration.test_sessions_elicitation_resolve_url import (
    _claude_permission_payload,
    _drain_until_elicitation,
)
from tests.server.integration.test_sessions_permissions import _create_session_as
from tests.server.routes.test_factory_identity_routes import (
    AS_BOB,
    LAUNCH_OVERRIDES,
    MANAGER_OVERRIDES,
    _create,
    _share,
    _url,
    board,  # noqa: F401 - pytest fixture, requested by name below
)

pytestmark = pytest.mark.asyncio

OWNER = {"X-Forwarded-Email": "alice"}
EDITOR = {"X-Forwarded-Email": "bob"}
MANAGER = {"X-Forwarded-Email": "carol"}
VIEWER = {"X-Forwarded-Email": "vera"}
OTHER_EDITOR = {"X-Forwarded-Email": "dan"}
STRANGER = {"X-Forwarded-Email": "mallory"}


@pytest.fixture
def auth_app(
    runtime_init: None,
    db_uri: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> FastAPI:
    """Auth-enabled app with permissions, a memory store and memory switched on."""
    monkeypatch.setenv("OMNIGENT_ADMIN_CREDENTIALS_PATH", str(tmp_path / "admin-credentials"))
    artifact_store = LocalArtifactStore(str(tmp_path / "artifacts"))
    return create_app(
        agent_store=SqlAlchemyAgentStore(db_uri),
        file_store=SqlAlchemyFileStore(db_uri),
        conversation_store=SqlAlchemyConversationStore(db_uri),
        artifact_store=artifact_store,
        agent_cache=AgentCache(artifact_store=artifact_store, cache_dir=tmp_path / "cache"),
        comment_store=SqlAlchemyCommentStore(db_uri),
        permission_store=SqlAlchemyPermissionStore(db_uri),
        auth_provider=UnifiedAuthProvider(source="header", local_single_user=False),
        host_store=HostStore(db_uri),
        memory_store=SqlAlchemyMemoryStore(db_uri),
        feature_flags=resolve_feature_flags({FEATURES_ENV_VAR: "memory"}),
    )


def _grant(db_uri: str, session_id: str, user: str, level: int) -> None:
    permissions = SqlAlchemyPermissionStore(db_uri)
    permissions.ensure_user(user)
    permissions.grant(user, session_id, level)


async def _park_permission_prompt(
    client: httpx.AsyncClient, session_id: str, raiser: dict[str, str]
) -> tuple[asyncio.Task[httpx.Response], str]:
    """Start a Claude permission hook for *raiser*'s turn; return it and its parked id."""
    subscribed = asyncio.Event()
    drain = asyncio.create_task(_drain_until_elicitation(session_id, subscribed=subscribed))
    await subscribed.wait()
    hook = asyncio.create_task(
        client.post(
            f"/v1/sessions/{session_id}/hooks/permission-request",
            json=_claude_permission_payload("Bash"),
            headers=raiser,
        )
    )
    return hook, await drain


async def _pending_state(client: httpx.AsyncClient, session_id: str, elicitation_id: str) -> Any:
    resp = await client.get(
        f"/v1/sessions/{session_id}/elicitations/{elicitation_id}", headers=OWNER
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["status"]


async def _answer(
    client: httpx.AsyncClient,
    session_id: str,
    elicitation_id: str,
    headers: dict[str, str],
    action: str = "accept",
) -> httpx.Response:
    return await client.post(
        f"/v1/sessions/{session_id}/elicitations/{elicitation_id}/resolve",
        json={"action": action},
        headers=headers,
    )


async def _decision(hook: asyncio.Task[httpx.Response]) -> str:
    resp = await asyncio.wait_for(hook, timeout=5)
    return resp.json()["hookSpecificOutput"]["decision"]["behavior"]


async def _cleanup(hook: asyncio.Task[httpx.Response]) -> None:
    if not hook.done():
        hook.cancel()
        await asyncio.gather(hook, return_exceptions=True)
    pending_elicitations.reset_for_tests()


async def test_editor_answers_a_prompt_raised_on_their_own_turn(
    auth_client: httpx.AsyncClient, db_uri: str
) -> None:
    session = await _create_session_as(auth_client, "", "alice")
    _grant(db_uri, session["id"], "bob", LEVEL_EDIT)
    hook, elicitation_id = await _park_permission_prompt(auth_client, session["id"], EDITOR)
    try:
        answered = await _answer(auth_client, session["id"], elicitation_id, EDITOR)
        assert answered.status_code == 202, answered.text
        assert await _decision(hook) == "allow"
    finally:
        await _cleanup(hook)


async def test_editor_cannot_answer_an_owners_prompt_and_it_stays_pending(
    auth_client: httpx.AsyncClient, db_uri: str
) -> None:
    session = await _create_session_as(auth_client, "", "alice")
    _grant(db_uri, session["id"], "bob", LEVEL_EDIT)
    hook, elicitation_id = await _park_permission_prompt(auth_client, session["id"], OWNER)
    try:
        refused = await _answer(auth_client, session["id"], elicitation_id, EDITOR, "decline")
        assert refused.status_code == 403, refused.text
        assert await _pending_state(auth_client, session["id"], elicitation_id) == "pending"
        assert not hook.done()

        answered = await _answer(auth_client, session["id"], elicitation_id, OWNER)
        assert answered.status_code == 202, answered.text
        assert await _decision(hook) == "allow"
    finally:
        await _cleanup(hook)


async def test_editor_cannot_answer_another_editors_prompt_through_the_events_route(
    auth_client: httpx.AsyncClient, db_uri: str
) -> None:
    """The in-band ``approval`` event resolves the same prompts, so it takes the same rule."""
    session = await _create_session_as(auth_client, "", "alice")
    _grant(db_uri, session["id"], "bob", LEVEL_EDIT)
    _grant(db_uri, session["id"], "dan", LEVEL_EDIT)
    hook, elicitation_id = await _park_permission_prompt(auth_client, session["id"], EDITOR)
    approval = {"type": "approval", "data": {"elicitation_id": elicitation_id, "action": "accept"}}
    try:
        refused = await auth_client.post(
            f"/v1/sessions/{session['id']}/events", json=approval, headers=OTHER_EDITOR
        )
        assert refused.status_code == 403, refused.text
        assert await _pending_state(auth_client, session["id"], elicitation_id) == "pending"

        answered = await auth_client.post(
            f"/v1/sessions/{session['id']}/events", json=approval, headers=EDITOR
        )
        assert answered.status_code < 300, answered.text
        assert await _decision(hook) == "allow"
    finally:
        await _cleanup(hook)


async def test_manager_answers_a_shared_prompt_and_viewer_and_stranger_cannot(
    auth_client: httpx.AsyncClient, db_uri: str
) -> None:
    session = await _create_session_as(auth_client, "", "alice")
    _grant(db_uri, session["id"], "carol", LEVEL_MANAGE)
    _grant(db_uri, session["id"], "vera", LEVEL_READ)
    hook, elicitation_id = await _park_permission_prompt(auth_client, session["id"], OWNER)
    try:
        viewer = await _answer(auth_client, session["id"], elicitation_id, VIEWER, "decline")
        assert viewer.status_code == 403, viewer.text
        stranger = await _answer(auth_client, session["id"], elicitation_id, STRANGER, "decline")
        assert stranger.status_code in (403, 404), stranger.text
        assert await _pending_state(auth_client, session["id"], elicitation_id) == "pending"

        answered = await _answer(auth_client, session["id"], elicitation_id, MANAGER)
        assert answered.status_code == 202, answered.text
        assert await _decision(hook) == "allow"
    finally:
        await _cleanup(hook)


@pytest.mark.parametrize("key", sorted(LAUNCH_OVERRIDES))
async def test_manager_is_refused_owner_only_identity_overrides_and_sets_tuning(
    board: Any,  # noqa: F811 - pytest resolves the fixture by name
    db_uri: str,
    key: str,
) -> None:
    """Real identity routes: a Manager cannot set an owner-only override, but can tune."""
    client, _, project_id = board
    _share(db_uri, project_id, LEVEL_MANAGE)
    pm = await _create(client, project_id, "PM")
    url = _url(project_id, f"/{pm}")
    value, _other = LAUNCH_OVERRIDES[key]

    refused = await client.patch(url, json={"session_overrides": {key: value}}, headers=AS_BOB)
    assert refused.status_code == 403, refused.text

    tuned = await client.patch(url, json={"session_overrides": MANAGER_OVERRIDES}, headers=AS_BOB)
    assert tuned.status_code == 200, tuned.text
    assert tuned.json()["session_overrides"] == MANAGER_OVERRIDES


async def test_each_users_memory_is_theirs_alone_for_every_role(
    auth_client: httpx.AsyncClient, db_uri: str
) -> None:
    session = await _create_session_as(auth_client, "", "alice")
    _grant(db_uri, session["id"], "bob", LEVEL_EDIT)
    _grant(db_uri, session["id"], "carol", LEVEL_MANAGE)
    written = await auth_client.put(
        "/v1/memory/entry",
        json={"path": "/notes/plan", "content": "alice only"},
        headers=OWNER,
    )
    assert written.status_code == 200, written.text

    editor_get = await auth_client.get(
        "/v1/memory/entry", params={"path": "/notes/plan"}, headers=EDITOR
    )
    assert editor_get.status_code == 404
    manager_get = await auth_client.get(
        "/v1/memory/entry", params={"path": "/notes/plan"}, headers=MANAGER
    )
    assert manager_get.status_code == 404
    viewer_list = await auth_client.get("/v1/memory/entries", headers=VIEWER)
    assert viewer_list.status_code == 200
    assert viewer_list.json()["entries"] == []
    manager_list = await auth_client.get("/v1/memory/entries", headers=MANAGER)
    assert manager_list.json()["entries"] == []

    owner_get = await auth_client.get(
        "/v1/memory/entry", params={"path": "/notes/plan"}, headers=OWNER
    )
    assert owner_get.json()["content"] == "alice only"


async def test_memory_tools_are_refused_in_a_session_shared_with_an_editor(
    auth_client: httpx.AsyncClient, db_uri: str
) -> None:
    session = await _create_session_as(auth_client, "", "alice")
    tool_headers = {
        **OWNER,
        **_bind_runner(db_uri, session["id"]),
        ORCHESTRATION_SOURCE_HEADER: session["id"],
    }
    assert (
        await auth_client.put(
            "/v1/memory/entry",
            json={"path": "/tool/before-share", "content": "x"},
            headers=tool_headers,
        )
    ).status_code == 200

    _grant(db_uri, session["id"], "bob", LEVEL_EDIT)
    refused = await auth_client.put(
        "/v1/memory/entry",
        json={"path": "/tool/after-share", "content": "y"},
        headers=tool_headers,
    )
    assert refused.status_code == 403, refused.text
    assert "cannot use the owner's private tools or data" in refused.text

    listed = await auth_client.get("/v1/memory/entries", headers=OWNER)
    paths = [entry["path"] for entry in listed.json()["entries"]]
    assert paths == ["/tool/before-share"]


async def test_hook_prompt_owner_uses_turn_actor_not_runner_http_credential(
    auth_client: httpx.AsyncClient, db_uri: str
) -> None:
    """Native hooks called with the owner/runner credential attribute prompts to the turn actor."""
    session = await _create_session_as(auth_client, "", "alice")
    _grant(db_uri, session["id"], "bob", LEVEL_EDIT)
    _grant(db_uri, session["id"], "dan", LEVEL_EDIT)
    _grant(db_uri, session["id"], "carol", LEVEL_MANAGE)

    store = SqlAlchemyConversationStore(db_uri)
    store.set_labels(session["id"], {_TURN_ACTOR_LABEL: "bob"})

    # Hook fires using the owner's runner credential while bob's turn is active.
    hook, elicitation_id = await _park_permission_prompt(auth_client, session["id"], OWNER)
    try:
        # Another editor is refused and the prompt stays pending.
        refused = await _answer(auth_client, session["id"], elicitation_id, OTHER_EDITOR)
        assert refused.status_code == 403, refused.text
        assert await _pending_state(auth_client, session["id"], elicitation_id) == "pending"

        # Turn actor bob can answer their own prompt.
        answered = await _answer(auth_client, session["id"], elicitation_id, EDITOR)
        assert answered.status_code == 202, answered.text
        assert await _decision(hook) == "allow"
    finally:
        await _cleanup(hook)

    # Owner and manager can also answer a prompt raised on bob's turn.
    for reviewer in (OWNER, MANAGER):
        hook, elicitation_id = await _park_permission_prompt(auth_client, session["id"], OWNER)
        try:
            answered = await _answer(auth_client, session["id"], elicitation_id, reviewer)
            assert answered.status_code == 202, answered.text
            assert await _decision(hook) == "allow"
        finally:
            await _cleanup(hook)


async def test_sub_agent_answer_role_walks_parent_and_ignores_child_direct_grants(
    auth_client: httpx.AsyncClient, db_uri: str
) -> None:
    """A child's direct grant cannot escalate an editor to owner or downgrade a parent manager."""
    parent = await _create_session_as(auth_client, "", "alice")
    _grant(db_uri, parent["id"], "bob", LEVEL_EDIT)
    _grant(db_uri, parent["id"], "carol", LEVEL_MANAGE)

    store = SqlAlchemyConversationStore(db_uri)
    child = store.create_conversation(
        kind="sub_agent",
        parent_conversation_id=parent["id"],
    )
    # Editor bob created the child (direct OWNER on child), while parent manager carol
    # has a stray direct READ grant on the child.
    _grant(db_uri, child.id, "bob", LEVEL_OWNER)
    _grant(db_uri, child.id, "carol", LEVEL_READ)
    store.set_labels(child.id, {_TURN_ACTOR_LABEL: "alice"})

    hook, elicitation_id = await _park_permission_prompt(auth_client, child.id, OWNER)
    try:
        # Bob is only an editor on the parent, so bob cannot answer alice's prompt on the child.
        refused = await _answer(auth_client, child.id, elicitation_id, EDITOR, "decline")
        assert refused.status_code == 403, refused.text
        assert await _pending_state(auth_client, child.id, elicitation_id) == "pending"

        # Carol manages the parent, so a stray direct READ on the child cannot downgrade her.
        answered = await _answer(auth_client, child.id, elicitation_id, MANAGER)
        assert answered.status_code == 202, answered.text
        assert await _decision(hook) == "allow"
    finally:
        await _cleanup(hook)


async def test_runner_prompt_owners_pop_bounded_eviction_and_test_reset() -> None:
    """Runner prompt owners pop on resolution, evict oldest-first at cap, and reset in tests."""
    reset_elicitation_registry()
    try:
        remember_runner_prompt_owner("sess-1", "elicit-a", "bob")
        assert parked_prompt_owner("sess-1", "elicit-a") == "bob"
        pop_runner_prompt_owner("elicit-a")
        assert parked_prompt_owner("sess-1", "elicit-a") is None

        # Overflowing the cap evicts the oldest entry first.
        for idx in range(_MAX_RUNNER_PROMPT_OWNERS + 2):
            remember_runner_prompt_owner("sess-1", f"elicit-{idx}", "bob")
        assert len(_runner_prompt_owners) == _MAX_RUNNER_PROMPT_OWNERS
        assert parked_prompt_owner("sess-1", "elicit-0") is None
        assert parked_prompt_owner("sess-1", "elicit-1") is None
        assert parked_prompt_owner("sess-1", f"elicit-{_MAX_RUNNER_PROMPT_OWNERS + 1}") == "bob"
    finally:
        reset_elicitation_registry()
    assert len(_runner_prompt_owners) == 0


async def test_input_policy_ask_attributes_prompt_to_message_sender_not_prior_turn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Input-phase ASK runs before _record_turn_actor, so owner is the sender, not prior turn."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from omnigent.policies.types import PolicyAction, PolicyResult
    from omnigent.server.routes._sessions import orchestration
    from omnigent.server.routes._sessions.common import _TURN_ACTOR_LABEL

    captured: dict[str, object] = {}

    async def _fake_hold_native_ask_gate(*args: object, **kwargs: object) -> bool:
        captured["prompt_owner_user_id"] = kwargs.get("prompt_owner_user_id")
        return True

    monkeypatch.setattr(orchestration, "_hold_native_ask_gate", _fake_hold_native_ask_gate)
    monkeypatch.setattr(
        orchestration,
        "_load_agent_spec_for_session",
        lambda *_a, **_kw: SimpleNamespace(guardrails=["confirm"]),
    )
    monkeypatch.setattr(
        orchestration,
        "_evaluate_policy_with_fresh_engine",
        AsyncMock(
            return_value=(
                SimpleNamespace(),
                PolicyResult(action=PolicyAction.ASK, reason="Confirm"),
            )
        ),
    )

    conv = SimpleNamespace(labels={_TURN_ACTOR_LABEL: OTHER_EDITOR})
    body = SimpleNamespace(data={"content": [{"type": "input_text", "text": "hello"}]})
    verdict = await orchestration._evaluate_input_policy(
        SimpleNamespace(),  # type: ignore[arg-type]
        "sess-input-ask",
        conv,  # type: ignore[arg-type]
        body,  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        None,
        actor={"run_as": EDITOR},
    )
    assert verdict is None
    assert captured["prompt_owner_user_id"] == EDITOR
