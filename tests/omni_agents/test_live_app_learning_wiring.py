"""Omni Agent learning as the real server mounts it: create_app, SQLite, HTTP, lifespan.

No store doubles: skills and self-edits go through Factory's beta store, levels through
the project share provider, mandates through Factory settings and preferences through
long-term memory, all on one SQLite database.
"""

from __future__ import annotations

import asyncio
import contextlib
import subprocess
import sys
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from fastapi import FastAPI
from fastapi.testclient import TestClient

import omnigent
from omnigent.db.beta_factory_models import SqlBetaFactoryDoc
from omnigent.db.db_models import DEFAULT_WORKSPACE_ID, workspace_scope
from omnigent.db.utils import get_or_create_engine
from omnigent.entities import Conversation
from omnigent.factory.beta.kinds import DOC_KINDS
from omnigent.factory.beta.memory import MAX_PATH_BYTES, MAX_TEXT_BYTES, memory_key
from omnigent.factory.project_settings import SqlAlchemyFactorySettingsStore, factory_settings
from omnigent.factory.share_provider import SqlProjectShareProvider
from omnigent.omni_agents import auditor_passes
from omnigent.omni_agents.auditor import AuditActionRecord, AuditActionStatus
from omnigent.omni_agents.guidance import GuidanceAudience
from omnigent.omni_agents.learning_app_mount import _project_file_exists
from omnigent.omni_agents.learning_server_wiring import (
    SHARED_MEMORY_PATH_MAX_BYTES,
    SHARED_MEMORY_TEXT_MAX_BYTES,
    OmniLearningApp,
    shared_memory_key,
    skill_snapshot,
    start_omni_learning,
    stop_omni_learning,
)
from omnigent.omni_agents.learning_triggers import LearningLayer
from omnigent.omni_agents.memory import preferences_path
from omnigent.omni_agents.skills import SkillChange, read_skill, write_skill
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from omnigent.runtime import init as init_runtime
from omnigent.runtime.agent_cache import AgentCache
from omnigent.server import session_instructions
from omnigent.server.app import create_app
from omnigent.server.auth import (
    LEVEL_EDIT,
    LEVEL_MANAGE,
    LEVEL_OWNER,
    LEVEL_READ,
    UnifiedAuthProvider,
)
from omnigent.server.feature_flags import resolve_feature_flags
from omnigent.stores.agent_store.sqlalchemy_store import SqlAlchemyAgentStore
from omnigent.stores.artifact_store.local import LocalArtifactStore
from omnigent.stores.conversation_store import PROJECT_IDENTITY_LABEL_KEY
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.file_store.sqlalchemy_store import SqlAlchemyFileStore
from omnigent.stores.memory_store import ACTOR_TYPE_USER, MemoryActor
from omnigent.stores.memory_store.sqlalchemy_store import SqlAlchemyMemoryStore
from omnigent.stores.permission_store.sqlalchemy_store import SqlAlchemyPermissionStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore

OWNER = "owner@example.com"
#: Alice edits, Bob views, Carol manages; Dave has no access.
ALICE, BOB, CAROL, DAVE = "alice@example.com", "bob@example.com", "carol@example.com", "dave@x.io"
LEVELS = {ALICE: LEVEL_EDIT, BOB: LEVEL_READ, CAROL: LEVEL_MANAGE}
BODY = {"description": "Review a schema migration", "instructions": "Step 1"}
SKILL_CODE = DOC_KINDS["agent_skill"].code
BLOCK_CODE = DOC_KINDS["audit_do_not_redo"].code


def _as(user: str, *, from_agent: bool = False) -> dict[str, str]:
    headers = {"X-Forwarded-Email": user}
    if from_agent:
        headers[ORCHESTRATION_SOURCE_HEADER] = "tool"
    return headers


@dataclass
class Live:
    app: FastAPI
    client: TestClient
    agent: str
    db_uri: str
    memory: SqlAlchemyMemoryStore

    @property
    def learning(self) -> OmniLearningApp:
        return self.app.state.omni_learning

    def url(self, path: str, agent: str | None = None) -> str:
        return f"/v1/omni-agents/{agent or self.agent}/{path}"


def _build_app(
    db_uri: str, tmp_path: Path, memory: SqlAlchemyMemoryStore, *, features: str = "factory,memory"
) -> FastAPI:
    artifacts = LocalArtifactStore(str(tmp_path / "artifacts"))
    stores: dict[str, Any] = {
        "agent_store": SqlAlchemyAgentStore(db_uri),
        "file_store": SqlAlchemyFileStore(db_uri),
        "conversation_store": SqlAlchemyConversationStore(db_uri),
        "artifact_store": artifacts,
        "agent_cache": AgentCache(artifact_store=artifacts, cache_dir=tmp_path / "cache"),
    }
    # The lifespan's harness manager reads the process-wide runtime.
    init_runtime(**stores)
    return create_app(
        **stores,
        project_store=SqlAlchemyProjectStore(db_uri),
        permission_store=SqlAlchemyPermissionStore(db_uri),
        auth_provider=UnifiedAuthProvider(source="header"),
        feature_flags=resolve_feature_flags({"OMNIGENT_FEATURES": features}),
        project_access_provider=SqlProjectShareProvider(db_uri),
        memory_store=memory,
    )


def _new_project(client: TestClient, db_uri: str, *, opted_in: bool) -> str:
    name = f"Agent {uuid.uuid4().hex[:8]}"
    created = client.post("/v1/projects", json={"name": name}, headers=_as(OWNER))
    assert created.status_code in (200, 201), created.text
    project = created.json()["id"]
    if opted_in:
        settings = SqlAlchemyFactorySettingsStore(db_uri)
        settings.update(project, actor_user_id=OWNER, changes={"enabled": True})
    entity = SqlAlchemyProjectStore(db_uri).get(project, user_id=OWNER)
    assert entity is not None
    shares = SqlProjectShareProvider(db_uri)
    for user, level in LEVELS.items():
        shares.grant(entity, user, level, actor=OWNER)
    return project


@contextlib.contextmanager
def _serve(db_uri: str, tmp_path: Path, *, features: str = "factory,memory") -> Iterator[Live]:
    memory = SqlAlchemyMemoryStore(db_uri)
    app = _build_app(db_uri, tmp_path, memory, features=features)
    with TestClient(app, raise_server_exceptions=False) as client:
        agent = _new_project(client, db_uri, opted_in=True)
        # Direct store calls run in the default workspace, as the requests do.
        with workspace_scope(DEFAULT_WORKSPACE_ID):
            yield Live(app, client, agent, db_uri, memory)


@pytest.fixture
def live(db_uri: str, tmp_path: Path) -> Iterator[Live]:
    with _serve(db_uri, tmp_path) as served:
        yield served


def _docs(db_uri: str, agent: str, code: int) -> list[Any]:
    docs = SqlBetaFactoryDoc
    with get_or_create_engine(db_uri).connect() as connection:
        return list(
            connection.execute(
                sa.select(docs.doc_key, docs.expires_day).where(
                    docs.project_id == agent, docs.kind == code
                )
            )
        )


# ── Import and startup boundary ─────────────────────────────────────────────


def test_building_the_app_opens_no_beta_store(db_uri: str, tmp_path: Path) -> None:
    """Mounting the learning routes must leave the beta store closed until a doc call."""
    probe = (
        "import sys, omnigent.server.app, omnigent.omni_agents.learning_server_wiring; "
        "print(sorted(n for n in sys.modules if n.startswith('omnigent.factory.beta')))"
    )
    result = subprocess.run(
        [sys.executable, "-c", probe],
        capture_output=True,
        text=True,
        check=True,
        cwd=Path(omnigent.__file__).parent.parent,
    )
    assert result.stdout.strip().splitlines()[-1] == "[]"
    app = _build_app(db_uri, tmp_path, SqlAlchemyMemoryStore(db_uri))
    try:
        assert isinstance(app.state.omni_learning, OmniLearningApp)
        assert "beta" not in app.state.factory._stores
    finally:
        app.state.factory.close()


def test_lifespan_starts_and_stops_the_learning_layers(db_uri: str, tmp_path: Path) -> None:
    """Startup registers the providers and pass loop; shutdown removes every one."""
    app = _build_app(db_uri, tmp_path, SqlAlchemyMemoryStore(db_uri))
    passes = app.state.omni_learning.auditor_passes
    with TestClient(app):
        registered = app.state.omni_learning_unregister
        # 3 instruction providers + the held-deletion listener + skill tools + work
        # (goal & task) tools + proactive tools.
        assert registered and len(registered) == 7
        tool_names = {t["name"] for t in app.state.factory.tool_schemas()}
        assert {
            "sys_goal_create",
            "sys_task_create",
            "sys_sweep_report_outcome",
            "sys_live_watch_start",
            "sys_category_discover",
        }.issubset(tool_names)
        assert passes._task is not None and not passes._task.done()
        assert auditor_passes.installed() is passes
        assert session_instructions.has_session_instructions_providers()
        providers = list(session_instructions._providers)
        assert app.state.omni_learning.runtime.preferences_provider in providers
    assert passes._task is None
    assert auditor_passes.installed() is None
    assert app.state.omni_learning.runtime.preferences_provider not in (
        session_instructions._providers
    )


def test_a_start_that_fails_partway_is_fully_stopped(
    db_uri: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The providers registered before a failed step are removed on shutdown."""
    app = _build_app(db_uri, tmp_path, SqlAlchemyMemoryStore(db_uri))
    passes = app.state.omni_learning.auditor_passes
    preferences = app.state.omni_learning.runtime.preferences_provider

    def fail() -> None:
        raise RuntimeError("the pass loop couldn't start")

    # Fault injection: the real loop starts fine, so make its start fail.
    monkeypatch.setattr(passes, "start", fail)
    try:
        with pytest.raises(RuntimeError, match="pass loop"):
            start_omni_learning(app)
        assert preferences in session_instructions._providers
        asyncio.run(stop_omni_learning(app))
        assert preferences not in session_instructions._providers
        assert app.state.omni_learning_unregister is None
    finally:
        app.state.factory.close()


# ── Skill routes ────────────────────────────────────────────────────────────


def test_skill_routes_gate_by_level_and_persist_to_sqlite(live: Live) -> None:
    """Managers change skills in person only; reads need access; rows land in kind 150."""
    client, skill = live.client, live.url("skills/review-migrations")
    for user in (BOB, ALICE):
        assert client.put(skill, json=BODY, headers=_as(user)).status_code == 403
    assert client.put(skill, json=BODY, headers=_as(CAROL, from_agent=True)).status_code == 403
    assert _docs(live.db_uri, live.agent, SKILL_CODE) == []

    created = client.put(skill, json=BODY, headers=_as(CAROL))
    assert created.status_code == 200 and created.json()["status"] == "created"
    assert len(_docs(live.db_uri, live.agent, SKILL_CODE)) == 1

    for user in (BOB, ALICE, CAROL, OWNER):
        listed = client.get(live.url("skills"), headers=_as(user))
        assert listed.status_code == 200, user
        assert [s["name"] for s in listed.json()["data"]] == ["review-migrations"]
    assert client.get(skill, headers=_as(BOB)).json()["instructions"] == "Step 1"

    unknown = uuid.uuid4().hex
    not_opted_in = _new_project(client, live.db_uri, opted_in=False)
    assert client.get(live.url("skills"), headers=_as(DAVE)).status_code == 404
    for agent in (unknown, not_opted_in, "not-a-project"):
        assert client.get(live.url("skills", agent), headers=_as(CAROL)).status_code == 404

    for user in (BOB, ALICE):
        assert client.delete(skill, headers=_as(user)).status_code == 403
    assert client.delete(skill, headers=_as(CAROL, from_agent=True)).status_code == 403
    assert len(_docs(live.db_uri, live.agent, SKILL_CODE)) == 1
    assert client.delete(skill, headers=_as(CAROL)).status_code == 200
    assert _docs(live.db_uri, live.agent, SKILL_CODE) == []


# ── Self-edit routes ────────────────────────────────────────────────────────


def _actions(live: Live, user: str) -> list[dict[str, Any]]:
    response = live.client.get(live.url("audit-actions"), headers=_as(user))
    assert response.status_code == 200, response.text
    return response.json()["actions"]


def _undo(live: Live, record: AuditActionRecord, user: str, *, from_agent: bool = False):
    return live.client.post(
        live.url(f"audit-actions/{record.id}/undo"), headers=_as(user, from_agent=from_agent)
    )


def _mandate(live: Live) -> str | None:
    project = live.app.state.factory.project(live.agent)
    return factory_settings(project.config).get("mandate")


def test_a_shared_skill_edit_is_undone_by_a_manager_only(live: Live) -> None:
    """Undo restores the skill in SQLite and leaves a block that never expires."""
    docs = live.learning.docs
    before, _ = write_skill(docs, live.agent, SkillChange("triage", **BODY), by=CAROL)
    write_skill(docs, live.agent, SkillChange("triage", instructions="Skip step 1"), by=None)
    record = live.learning.audit_store.record_action(
        live.agent,
        layer=LearningLayer.SKILL,
        target_id="triage",
        summary="Skip the first step",
        before_snapshot=skill_snapshot(before),
        after_snapshot="Skip step 1",
    )
    for user, can_undo in ((BOB, False), (ALICE, False), (CAROL, True)):
        [view] = _actions(live, user)
        assert view["id"] == record.id and view["undo_available"] is can_undo
    for user in (BOB, ALICE):
        assert _undo(live, record, user).status_code == 403
    assert _undo(live, record, CAROL, from_agent=True).status_code == 403
    assert read_skill(docs, live.agent, "triage").instructions == "Skip step 1"
    assert _docs(live.db_uri, live.agent, BLOCK_CODE) == []

    undone = _undo(live, record, CAROL)
    assert undone.status_code == 200, undone.text
    body = undone.json()
    assert body["status"] == AuditActionStatus.UNDONE.value and body["do_not_redo"] is True
    assert read_skill(docs, live.agent, "triage").instructions == "Step 1"
    [(_key, expires_day)] = _docs(live.db_uri, live.agent, BLOCK_CODE)
    assert expires_day is None
    # Undoing again restores nothing twice and keeps the one block.
    assert _undo(live, record, CAROL).status_code == 200
    assert len(_docs(live.db_uri, live.agent, BLOCK_CODE)) == 1


def test_a_shared_mandate_edit_is_restored_in_factory_settings(live: Live) -> None:
    """A Manager's Undo writes the replaced mandate back where Factory reads it."""
    settings = SqlAlchemyFactorySettingsStore(live.db_uri)
    settings.update(live.agent, actor_user_id=OWNER, changes={"mandate": "Ask first."})
    settings.update(live.agent, actor_user_id=OWNER, changes={"mandate": "Act on reruns."})
    record = live.learning.audit_store.record_action(
        live.agent,
        layer=LearningLayer.MANDATE,
        target_id="mandate",
        summary="Act without asking on flaky reruns",
        before_snapshot="Ask first.",
        after_snapshot="Act on reruns.",
    )
    assert _undo(live, record, ALICE).status_code == 403
    assert _mandate(live) == "Act on reruns."
    assert _undo(live, record, CAROL).status_code == 200
    assert _mandate(live) == "Ask first."
    assert len(_docs(live.db_uri, live.agent, BLOCK_CODE)) == 1


def test_a_preferences_edit_is_its_owners_alone(live: Live) -> None:
    """Only Alice sees or undoes an edit to her Preferences; Undo clears her entry."""
    alice = MemoryActor(ACTOR_TYPE_USER, ALICE)
    path = preferences_path(live.agent)
    live.memory.write(alice, path, "short replies")
    record = live.learning.audit_store.record_action(
        live.agent,
        layer=LearningLayer.PERSONAL_PREFERENCES,
        target_id=path,
        summary="Prefers short replies",
        before_snapshot="",
        after_snapshot="short replies",
        owner=ALICE,
    )
    [view] = _actions(live, ALICE)
    assert view["id"] == record.id and view["undo_available"] is True
    assert _actions(live, BOB) == []
    assert _actions(live, CAROL) == []
    assert _undo(live, record, BOB).status_code == 404
    assert _undo(live, record, CAROL).status_code == 404
    assert _undo(live, record, ALICE, from_agent=True).status_code == 403
    assert live.memory.get(alice, path) is not None

    undone = _undo(live, record, ALICE)
    assert undone.status_code == 200 and undone.json()["do_not_redo"] is True
    assert live.memory.get(alice, path) is None


def test_a_shared_memory_edit_is_restored_in_project_memory(live: Live) -> None:
    """The revert writes the entry Factory's project memory routes read."""
    path = "/project/release-checklist"
    assert shared_memory_key(path) == memory_key(path)
    memory_url = f"/v1/projects/{live.agent}/memory/entry"
    body = {"path": path, "text": "Tag, then ship."}
    assert live.client.put(memory_url, json=body, headers=_as(OWNER)).status_code == 200
    changed = {"path": path, "text": "Ship."}
    assert live.client.put(memory_url, json=changed, headers=_as(OWNER)).status_code == 200
    record = live.learning.audit_store.record_action(
        live.agent,
        layer=LearningLayer.SHARED_MEMORY,
        target_id=path,
        summary="Drop the tag step",
        before_snapshot="Tag, then ship.",
        after_snapshot="Ship.",
    )
    assert _undo(live, record, CAROL).status_code == 200
    read = live.client.get(memory_url, params={"path": path}, headers=_as(BOB))
    assert read.json() == body


# ── Cited sources ───────────────────────────────────────────────────────────


def test_cited_sources_are_checked_against_the_projects_real_tickets(live: Live) -> None:
    """Only a ticket in the agent's open project counts; nothing else ever raises."""
    created = live.client.post(
        f"/v1/projects/{live.agent}/tickets", json={"title": "Fix login"}, headers=_as(OWNER)
    )
    assert created.status_code in (200, 201), created.text
    ticket = created.json()
    exists = live.learning.artifact_exists
    assert exists(live.agent, "ticket", ticket["id"]) is True
    assert exists(live.agent, "ticket", f"T-{ticket['number']}") is True
    assert exists(live.agent, "ticket", "T-999") is False
    assert exists(live.agent, "file", "docs/runbook.md") is False
    assert exists(uuid.uuid4().hex, "ticket", ticket["id"]) is False
    assert exists("not-a-project", "file", "x") is False


def test_a_cited_file_counts_only_in_its_own_project(live: Live) -> None:
    """A file uploaded to the project is found by id and name; another project's isn't."""
    uploaded = live.client.post(
        f"/v1/projects/{live.agent}/files",
        files={"file": ("runbook.md", b"# Runbook", "text/markdown")},
        headers=_as(OWNER),
    )
    assert uploaded.status_code == 201, uploaded.text
    file_id = uploaded.json()["id"]
    exists = live.learning.artifact_exists
    for kind in ("file", "artifact"):
        assert exists(live.agent, kind, "runbook.md") is True
        assert exists(live.agent, kind, file_id) is True
        assert exists(live.agent, kind, "missing.md") is False

    other = _new_project(live.client, live.db_uri, opted_in=True)
    ticket = live.client.post(
        f"/v1/projects/{other}/tickets", json={"title": "Elsewhere"}, headers=_as(OWNER)
    ).json()
    assert exists(other, "ticket", ticket["id"]) is True
    assert exists(live.agent, "ticket", ticket["id"]) is False
    assert exists(other, "file", "runbook.md") is False
    assert exists(other, "file", file_id) is False


class _LookupSpyFileStore(SqlAlchemyFileStore):
    """The real store, counting name lookups and refusing to be paged through."""

    name_lookups = 0

    def find_by_filename(self, session_id: str, filename: str) -> Any:
        self.name_lookups += 1
        return super().find_by_filename(session_id, filename)

    def list(self, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a cited file name is looked up directly, never by paging")


def test_a_cited_file_name_is_one_direct_lookup(db_uri: str) -> None:
    from omnigent.factory.file_lifecycle import scope

    agent = uuid.uuid4().hex
    files = _LookupSpyFileStore(db_uri)
    stored = files.create(filename="runbook.md", bytes=1, session_id=scope(agent))
    assert _project_file_exists(files, agent, "runbook.md") is True
    assert _project_file_exists(files, agent, "missing.md") is False
    assert _project_file_exists(files, uuid.uuid4().hex, "runbook.md") is False
    assert files.name_lookups == 3
    assert _project_file_exists(files, agent, stored.id) is True
    assert files.name_lookups == 3


# ── Sessions ────────────────────────────────────────────────────────────────


def _session(live: Live, owner: str, *, role: str | None = None) -> Conversation:
    conversations = SqlAlchemyConversationStore(live.db_uri)
    labels = {PROJECT_IDENTITY_LABEL_KEY: role} if role else None
    session = conversations.create_conversation(project_id=live.agent, labels=labels)
    SqlAlchemyPermissionStore(live.db_uri).grant(owner, session.id, LEVEL_OWNER)
    return session


def _open_sessions_gate(live: Live) -> None:
    agent = live.agent
    live.app.state.omni_agent_sessions_gate = lambda agent_id: agent_id == agent


def _preferences_text(live: Live, session: Conversation) -> str | None:
    return live.learning.runtime.preferences_provider.current_instructions(session)


def test_the_sessions_gate_gives_front_chats_and_role_sessions_their_layers(live: Live) -> None:
    """Front chat: guidance for its person and their preferences. Role: worker, none."""
    live.memory.write(
        MemoryActor(ACTOR_TYPE_USER, ALICE), preferences_path(live.agent), "short replies"
    )
    front, role = _session(live, ALICE), _session(live, ALICE, role=uuid.uuid4().hex)
    sessions = live.app.state.omni_learning_sessions
    assert sessions.guidance_target(front) is None
    assert _preferences_text(live, front) is None

    _open_sessions_gate(live)
    front_target = sessions.guidance_target(front)
    assert front_target.audience is GuidanceAudience.FRONT_CHAT
    assert (front_target.agent_id, front_target.person) == (live.agent, ALICE)
    role_target = sessions.guidance_target(role)
    assert role_target.audience is GuidanceAudience.WORKER and role_target.person is None
    guidance = live.learning.runtime.guidance_provider
    front_guidance = guidance.current_instructions(front)
    role_guidance = guidance.current_instructions(role)
    assert front_guidance and role_guidance and front_guidance != role_guidance

    front_text = _preferences_text(live, front)
    assert front_text is not None and "short replies" in front_text
    assert preferences_path(live.agent) in front_text
    # A role session works on many people's tickets, so it loads no one's.
    assert _preferences_text(live, role) is None


def test_default_sessions_gate_enables_active_omni_agent_projects_and_skill_tools(
    live: Live,
) -> None:
    """Real Omni Agent projects get guidance, skills index, and sys_skill_write by default."""
    projects = SqlAlchemyProjectStore(live.db_uri)
    omni_project = projects.create(
        project_id=uuid.uuid4().hex,
        name="Release Agent",
        user_id=OWNER,
        config={"omni_agent": {"deleted_at": None}},
    )
    conversations = SqlAlchemyConversationStore(live.db_uri)
    front = conversations.create_conversation(project_id=omni_project.id)
    SqlAlchemyPermissionStore(live.db_uri).grant(OWNER, front.id, LEVEL_OWNER)

    sessions = live.app.state.omni_learning_sessions
    target = sessions.guidance_target(front)
    assert target is not None
    assert (target.audience, target.agent_id, target.person) == (
        GuidanceAudience.FRONT_CHAT,
        omni_project.id,
        OWNER,
    )
    guidance = live.learning.runtime.guidance_provider.current_instructions(front)
    assert guidance is not None and "sys_skill_write" in guidance
    skills_text = live.learning.runtime.skills_index_provider.current_instructions(front)
    assert skills_text is not None and "sys_skill_write" in skills_text
    tool_names = {schema["name"] for schema in live.app.state.factory.tool_schemas(front)}
    assert "sys_skill_write" in tool_names

    # Plain Factory projects without omni_agent config remain gated off by default.
    plain_front = _session(live, ALICE)
    assert sessions.guidance_target(plain_front) is None
    plain_tool_names = {
        schema["name"] for schema in live.app.state.factory.tool_schemas(plain_front)
    }
    assert "sys_skill_write" not in plain_tool_names


def _preferences_record(live: Live, owner: str, before: str) -> AuditActionRecord:
    path = preferences_path(live.agent)
    live.memory.write(MemoryActor(ACTOR_TYPE_USER, owner), path, "short replies")
    return live.learning.audit_store.record_action(
        live.agent,
        layer=LearningLayer.PERSONAL_PREFERENCES,
        target_id=path,
        summary="Prefers short replies",
        before_snapshot=before,
        after_snapshot="short replies",
        owner=owner,
    )


def _assert_refused_untouched(live: Live, record: AuditActionRecord, code: str) -> None:
    refused = _undo(live, record, record.owner or CAROL)
    assert refused.status_code == (503 if code == "storage_unavailable" else 400), refused.text
    assert refused.json()["error"]["code"] == code
    assert live.learning.audit_store.get_action(live.agent, record.id).status is (
        AuditActionStatus.APPLIED
    )
    assert _docs(live.db_uri, live.agent, BLOCK_CODE) == []


def test_with_memory_off_preferences_are_neither_read_nor_restored(
    db_uri: str, tmp_path: Path
) -> None:
    """The memory flag off: no preferences in the startup text, and Undo is a 503."""
    with _serve(db_uri, tmp_path, features="factory") as live:
        assert live.app.state.memory_available() is False
        record = _preferences_record(live, ALICE, "long replies")
        _open_sessions_gate(live)
        text = _preferences_text(live, _session(live, ALICE))
        assert text is None or "short replies" not in text
        _assert_refused_untouched(live, record, "storage_unavailable")
        alice = MemoryActor(ACTOR_TYPE_USER, ALICE)
        assert live.memory.get(alice, preferences_path(live.agent)).content == "short replies"


def test_a_person_who_turned_memory_off_keeps_their_preferences_out(live: Live) -> None:
    """Alice opted out: nothing read, Undo refused. Bob, opted in, reads and undoes."""
    settings = live.app.state.user_settings_store
    settings.save_managed_memory_enabled(False, user_id=ALICE)
    assert settings.get_managed_memory_enabled(user_id=ALICE) is False
    path = preferences_path(live.agent)
    alice_edit = _preferences_record(live, ALICE, "long replies")
    bob_edit = _preferences_record(live, BOB, "")
    _open_sessions_gate(live)

    alice_text = _preferences_text(live, _session(live, ALICE))
    assert alice_text is None or "short replies" not in alice_text
    _assert_refused_untouched(live, alice_edit, "storage_unavailable")
    alice = MemoryActor(ACTOR_TYPE_USER, ALICE)
    assert live.memory.get(alice, path).content == "short replies"

    bob_text = _preferences_text(live, _session(live, BOB))
    assert bob_text is not None and "short replies" in bob_text
    undone = _undo(live, bob_edit, BOB)
    assert undone.status_code == 200, undone.text
    assert live.memory.get(MemoryActor(ACTOR_TYPE_USER, BOB), path) is None


# ── Edits Undo can't restore ────────────────────────────────────────────────


def test_an_edit_in_a_layer_without_a_revert_is_refused_before_any_block(live: Live) -> None:
    """A goal edit has no revert here: a 400, the edit stays applied, no block is left."""
    record = live.learning.audit_store.record_action(
        live.agent,
        layer=LearningLayer.GOAL,
        target_id="ship-v2",
        summary="Move the date",
        before_snapshot="June",
        after_snapshot="July",
    )
    _assert_refused_untouched(live, record, "invalid_input")


def test_the_shared_memory_limits_match_factory_memory() -> None:
    assert SHARED_MEMORY_PATH_MAX_BYTES == MAX_PATH_BYTES
    assert SHARED_MEMORY_TEXT_MAX_BYTES == MAX_TEXT_BYTES


@pytest.mark.parametrize(
    ("path", "before"),
    [
        ("/project/../identities/x", "text"),
        ("/project//double", "text"),
        ("/project/trailing/", "text"),
        ("/project/e\u0301", "text"),
        ("/project/tab\there", "text"),
        ("/identities/role/notes", "text"),
        ("/project/" + "a" * MAX_PATH_BYTES, "text"),
        ("/project/too-long", "x" * (MAX_TEXT_BYTES + 1)),
    ],
)
def test_a_shared_memory_edit_factory_would_refuse_is_a_400(
    live: Live, path: str, before: str
) -> None:
    record = live.learning.audit_store.record_action(
        live.agent,
        layer=LearningLayer.SHARED_MEMORY,
        target_id=path,
        summary="Bad entry",
        before_snapshot=before,
        after_snapshot="after",
    )
    _assert_refused_untouched(live, record, "invalid_input")


def test_auditor_passes_survive_repeated_lifespans_across_event_loops(live: Live) -> None:
    """Re-entering lifespan on a new event loop never awaits a task from an old loop."""
    with TestClient(live.app) as first:
        assert first.get("/health").status_code == 200
    with TestClient(live.app) as second:
        assert second.get("/health").status_code == 200
    # Simulate an unclosed task left behind on a dead loop before stopping on a fresh loop.
    passes = live.learning.auditor_passes
    assert passes is not None
    asyncio.run(_start_without_stop(passes))
    asyncio.run(passes.stop())


async def _start_without_stop(passes: Any) -> None:
    passes.start()
