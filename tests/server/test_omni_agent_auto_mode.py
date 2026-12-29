"""Omni and every Omni Agent start in the harness's automatic reviewer, not manual approvals.

Claude Code starts in Auto and Codex in Approve for me: a reviewer, not a person, answers
approval prompts, and a risky action is still refused. Neither skips approval. A person's
pick in the composer still wins for that one chat.
"""

from __future__ import annotations

from typing import Any

import pytest

from omnigent.factory.role_launch import (
    ROLE_APPROVAL_REQUIRED_LABEL_KEY,
    factory_default_launch_args,
    role_relaunch_args,
)
from omnigent.native.permission_modes import PERMISSION_LAUNCH_ARGS
from omnigent.server.omni_agents import THREAD_LABEL_KEY
from omnigent.server.scheduled import fire
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from tests.server.routes.test_factory_identity_sessions import (
    HEADERS,
    NATIVE_AGENT_ID,
    client_for,  # noqa: F401
)

AUTO = PERMISSION_LAUNCH_ARGS["claude-native"]["auto"]
APPROVE_FOR_ME = PERMISSION_LAUNCH_ARGS["codex-native"]["approve-for-me"]


async def _agent(client: Any) -> dict[str, Any]:
    created = await client.post(
        "/v1/omni-agents",
        json={"name": "Release desk", "instructions": "Keep releases moving."},
        headers=HEADERS,
    )
    assert created.status_code == 200, created.text
    return created.json()


async def _omni(client: Any) -> dict[str, Any]:
    listed = await client.get("/v1/omni-agents", headers=HEADERS)
    assert listed.status_code == 200, listed.text
    omni = listed.json()["data"][0]
    assert omni["builtin"] == "omni"
    return omni


async def _chat(db_uri: str, client: Any, project_id: str, **body: Any) -> list[str] | None:
    """Start a chat in *project_id* as the composer does and return its launch args."""
    labels = body.pop("labels", {THREAD_LABEL_KEY: project_id})
    created = await client.post(
        "/v1/sessions",
        json={"project_id": project_id, "agent_id": NATIVE_AGENT_ID, "labels": labels, **body},
        headers=HEADERS,
    )
    assert created.status_code == 201, created.text
    stored = SqlAlchemyConversationStore(db_uri).get_conversation(created.json()["id"])
    assert stored is not None
    return stored.terminal_launch_args


@pytest.mark.asyncio
async def test_a_chat_with_omni_starts_in_auto(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    omni = await _omni(client)
    assert await _chat(db_uri, client, omni["project_id"]) == AUTO


@pytest.mark.asyncio
async def test_a_new_agents_first_chat_starts_in_auto(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    agent = await _agent(client)
    assert await _chat(db_uri, client, agent["project_id"]) == AUTO


@pytest.mark.asyncio
async def test_a_chat_with_an_agent_on_codex_starts_in_approve_for_me(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    agent = await _agent(client)
    args = await _chat(db_uri, client, agent["project_id"], harness_override="codex-native")
    assert args == APPROVE_FOR_ME


@pytest.mark.asyncio
async def test_the_persons_pick_wins_for_that_chat(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    agent = await _agent(client)
    plan = ["--permission-mode", "plan"]
    assert await _chat(db_uri, client, agent["project_id"], terminal_launch_args=plan) == plan
    # Picking the harness's Default asks for its explicit manual mode.
    manual = await _chat(db_uri, client, agent["project_id"], automatic_approval=False)
    assert manual == PERMISSION_LAUNCH_ARGS["claude-native"]["default"]


@pytest.mark.asyncio
async def test_an_ordinary_projects_chat_keeps_the_harness_default(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    created = await client.post("/v1/projects", json={"name": "Notes"}, headers=HEADERS)
    assert created.status_code in (200, 201), created.text
    assert await _chat(db_uri, client, created.json()["id"], labels={}) is None


def test_an_agents_team_worker_with_no_chosen_mode_starts_in_the_automatic_reviewer() -> None:
    # A role's create validates the Factory default through role_relaunch_args.
    for harness, expected in (("claude-native", AUTO), ("codex-native", APPROVE_FOR_ME)):
        fresh = factory_default_launch_args(harness)
        assert fresh == expected
        assert (
            role_relaunch_args(harness, {ROLE_APPROVAL_REQUIRED_LABEL_KEY: "1"}, fresh) == expected
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("harness", "expected"), [("claude-native", AUTO), ("codex-native", APPROVE_FOR_ME)]
)
async def test_an_agents_automation_with_no_saved_mode_starts_in_the_automatic_reviewer(
    harness: str, expected: list[str]
) -> None:
    task: Any = type("Task", (), {"permission_mode": None})()
    agent_run = await fire._permission_mode_launch_options(
        None,  # type: ignore[arg-type]
        task,
        agent=None,
        harness=harness,
        executor=None,
        omni_agent=True,
    )
    assert agent_run == (expected, {})
    other_run = await fire._permission_mode_launch_options(
        None,  # type: ignore[arg-type]
        task,
        agent=None,
        harness=harness,
        executor=None,
    )
    assert other_run == (None, {})


@pytest.mark.asyncio
async def test_only_the_owners_card_switch_outlasts_the_turn(db_uri: str) -> None:
    from omnigent._wrapper_labels import WRAPPER_LABEL_KEY
    from omnigent.harness_plugins import CLAUDE_NATIVE_CODING_AGENT
    from omnigent.server.auth import LEVEL_EDIT, LEVEL_OWNER
    from omnigent.server.routes._sessions.helpers import _persist_approval_card_permission_mode
    from omnigent.stores.permission_store.sqlalchemy_store import SqlAlchemyPermissionStore

    store = SqlAlchemyConversationStore(db_uri)
    permissions = SqlAlchemyPermissionStore(db_uri)
    session = store.create_conversation(
        labels={WRAPPER_LABEL_KEY: CLAUDE_NATIVE_CODING_AGENT.wrapper_label}
    )
    for user, level in (("owner@example.test", LEVEL_OWNER), ("editor@example.test", LEVEL_EDIT)):
        permissions.ensure_user(user)
        permissions.grant(user, session.id, level)
    card = {"params": {"allow_auto_mode": True}}
    answer = {"action": "accept", "content": {"allow_auto_mode": True}}

    async def answer_as(user: str) -> list[str] | None:
        await _persist_approval_card_permission_mode(
            session.id,
            card,
            answer,
            user_id=user,
            permission_store=permissions,
            conversation_store=store,
        )
        stored = store.get_conversation(session.id)
        assert stored is not None
        return stored.terminal_launch_args

    # A collaborator's switch applies to the live pane only.
    assert await answer_as("editor@example.test") is None
    assert await answer_as("owner@example.test") == AUTO
    stored = store.get_conversation(session.id)
    assert stored is not None
    assert stored.labels["omnigent.claude_native.permission_mode"] == "auto"
    assert stored.labels["omnigent.claude_native.launch_permission_mode"] == "auto"
