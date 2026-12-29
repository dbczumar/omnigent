"""An agent lists every session of its project that waits on an approval, for its Managers.

The agent's Waiting on you reads these sessions to show their tool approvals. A
paged, owner-scoped project list missed a waiting session past its first page and
any session someone else owns, so the route reads the outstanding prompts instead.
These tests drive the real route against file-backed SQLite stores with header auth.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from omnigent.runtime import pending_elicitations
from omnigent.server.auth import (
    LEVEL_EDIT,
    LEVEL_MANAGE,
    LEVEL_OWNER,
    LEVEL_READ,
    UnifiedAuthProvider,
)
from omnigent.server.routes.sessions import create_sessions_router
from omnigent.stores.agent_store.sqlalchemy_store import SqlAlchemyAgentStore
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.permission_store.sqlalchemy_store import SqlAlchemyPermissionStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore

ALICE = "alice@example.com"
BOB = "bob@example.com"
MALLORY = "mallory@example.com"
AGENT_ID = "4c1d0c6a9e0b4a5f8d2e7b3a1f6c9d20"
PROJECT_ID = "a" * 32
OTHER_PROJECT_ID = "c" * 32


def _request_event(elicitation_id: str) -> dict:
    return {
        "type": "response.elicitation_request",
        "elicitation_id": elicitation_id,
        "params": {"message": "Allow?", "mode": "form", "requestedSchema": {"type": "object"}},
    }


@pytest.fixture(autouse=True)
def _clear_pending() -> Iterator[None]:
    pending_elicitations.reset_for_tests()
    yield
    pending_elicitations.reset_for_tests()


class _Seed:
    def __init__(self, db_uri: str) -> None:
        self.conversations = SqlAlchemyConversationStore(db_uri)
        self.perms = SqlAlchemyPermissionStore(db_uri)
        projects = SqlAlchemyProjectStore(db_uri)
        SqlAlchemyAgentStore(db_uri).create(
            agent_id=AGENT_ID, name="test-agent", bundle_location=f"{AGENT_ID}/bundle"
        )
        projects.create(PROJECT_ID, "Alice's agent", ALICE)
        projects.create(OTHER_PROJECT_ID, "Elsewhere", ALICE)
        for user in (ALICE, BOB, MALLORY):
            self.perms.ensure_user(user)

    def session(
        self,
        owner: str = ALICE,
        project_id: str = PROJECT_ID,
        *,
        waiting: bool = False,
        parent_id: str | None = None,
    ) -> str:
        conv = self.conversations.create_conversation(
            title="session", agent_id=AGENT_ID, parent_conversation_id=parent_id
        )
        self.conversations.set_conversation_project(conv.id, project_id)
        self.perms.grant(owner, conv.id, LEVEL_OWNER)
        if waiting:
            pending_elicitations.record_publish(conv.id, _request_event(f"elicit_{conv.id}"))
        return conv.id


def _client(db_uri: str) -> TestClient:
    app = FastAPI()
    app.include_router(
        create_sessions_router(
            conversation_store=SqlAlchemyConversationStore(db_uri),
            agent_store=SqlAlchemyAgentStore(db_uri),
            auth_provider=UnifiedAuthProvider(source="header"),
            permission_store=SqlAlchemyPermissionStore(db_uri),
            project_store=SqlAlchemyProjectStore(db_uri),
        ),
        prefix="/v1",
    )
    return TestClient(app)


def _waiting(client: TestClient, user: str, project_id: str = PROJECT_ID) -> list[dict]:
    res = client.get(
        f"/v1/projects/{project_id}/waiting-sessions", headers={"X-Forwarded-Email": user}
    )
    assert res.status_code == 200, res.text
    return res.json()["data"]


def test_a_waiting_session_past_the_first_page_is_listed(db_uri: str) -> None:
    seed = _Seed(db_uri)
    oldest = seed.session(waiting=True)
    for _ in range(25):
        seed.session()
    client = _client(db_uri)

    first_page = client.get(
        "/v1/sessions?project=Alice%27s%20agent&limit=20&sort_by=updated_at",
        headers={"X-Forwarded-Email": ALICE},
    ).json()["data"]
    assert oldest not in {row["id"] for row in first_page}

    rows = _waiting(client, ALICE)
    assert [row["id"] for row in rows] == [oldest]
    assert rows[0]["pending_elicitations_count"] == 1
    assert rows[0]["pending_elicitations_revision"] > 0


def test_a_shared_session_someone_else_owns_is_listed_only_for_its_managers(
    db_uri: str,
) -> None:
    seed = _Seed(db_uri)
    bobs = seed.session(owner=BOB, waiting=True)
    seed.perms.grant(ALICE, bobs, LEVEL_MANAGE)
    seed.perms.grant(MALLORY, bobs, LEVEL_READ)
    alices = seed.session(waiting=True)
    seed.perms.grant(MALLORY, alices, LEVEL_EDIT)
    client = _client(db_uri)

    assert {row["id"] for row in _waiting(client, ALICE)} == {alices, bobs}
    assert [row["id"] for row in _waiting(client, BOB)] == [bobs]
    # A reader or editor of the agent's work doesn't decide what its workers may do.
    assert _waiting(client, MALLORY) == []


def test_the_projects_owner_sees_a_waiting_session_they_hold_no_grant_on(db_uri: str) -> None:
    seed = _Seed(db_uri)
    bobs = seed.session(owner=BOB, waiting=True)
    seed.perms.grant(ALICE, bobs, LEVEL_READ)
    client = _client(db_uri)

    assert [row["id"] for row in _waiting(client, ALICE)] == [bobs]


def test_only_this_projects_top_level_unarchived_waiting_sessions_are_listed(
    db_uri: str,
) -> None:
    seed = _Seed(db_uri)
    waiting = seed.session(waiting=True)
    seed.session()
    seed.session(project_id=OTHER_PROJECT_ID, waiting=True)
    seed.session(parent_id=waiting, waiting=True)
    archived = seed.session(waiting=True)
    seed.conversations.update_conversation(archived, archived=True)
    client = _client(db_uri)

    assert [row["id"] for row in _waiting(client, ALICE)] == [waiting]
    assert _waiting(client, ALICE, "f" * 32) == []


def test_a_prompt_parked_on_another_replica_is_listed_from_the_stored_count(
    db_uri: str,
) -> None:
    seed = _Seed(db_uri)
    elsewhere = seed.session()
    seed.conversations.set_runner_id(elsewhere, "runner_on_another_replica")
    seed.conversations.set_pending_elicitation_count(elsewhere, 1)
    # Without a runner, only this replica's index counts: a stored count can lag a resolve.
    unbound = seed.session()
    seed.conversations.set_pending_elicitation_count(unbound, 1)
    other_project = seed.session(project_id=OTHER_PROJECT_ID)
    seed.conversations.set_runner_id(other_project, "runner_on_another_replica")
    seed.conversations.set_pending_elicitation_count(other_project, 1)
    client = _client(db_uri)

    rows = _waiting(client, ALICE)
    assert [row["id"] for row in rows] == [elsewhere]
    assert rows[0]["pending_elicitations_count"] == 1


def test_an_agent_parked_on_a_terminal_only_prompt_is_listed_with_its_reason(
    db_uri: str,
) -> None:
    seed = _Seed(db_uri)
    parked = seed.session()
    seed.conversations.set_runner_id(parked, "runner_on_another_replica")
    seed.conversations.set_blocked_on(parked, "approve Write: notes.py")
    unblocked = seed.session()
    seed.conversations.set_runner_id(unblocked, "runner_on_another_replica")
    seed.conversations.set_blocked_on(unblocked, None)
    client = _client(db_uri)

    rows = _waiting(client, ALICE)
    assert [row["id"] for row in rows] == [parked]
    assert rows[0]["pending_elicitations_count"] == 0
    assert rows[0]["blocked_on"] == "approve Write: notes.py"


def test_a_terminal_block_is_dropped_when_the_session_loses_its_runner(db_uri: str) -> None:
    seed = _Seed(db_uri)
    released = seed.session()
    seed.conversations.set_runner_id(released, "runner_old")
    seed.conversations.set_blocked_on(released, "approve Write: notes.py")
    seed.conversations.clear_runner_id(released)
    moved = seed.session()
    seed.conversations.set_runner_id(moved, "runner_old")
    seed.conversations.set_blocked_on(moved, "approve Write: notes.py")
    seed.conversations.replace_runner_id(moved, "runner_new")
    client = _client(db_uri)

    assert _waiting(client, ALICE) == []
