"""The learning routes as the server mounts them: real HTTP, real levels, in person only."""

from __future__ import annotations

import ast
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from omnigent.errors import ErrorCode, OmnigentError
from omnigent.omni_agents import learning_server_wiring
from omnigent.omni_agents.auditor import (
    AuditActionRecord,
    AuditActionStatus,
    AuditEditRefusedError,
    InMemoryAuditActionStore,
)
from omnigent.omni_agents.auditor_passes import AuditorPasses
from omnigent.omni_agents.guidance import OmniGuidanceProvider
from omnigent.omni_agents.learning_server_wiring import (
    OmniLearningRuntime,
    build_layer_revert_dispatcher,
    build_omni_learning_runtime,
    build_shared_source_verifier,
    mount_omni_learning_routes,
)
from omnigent.omni_agents.learning_triggers import LearningLayer
from omnigent.omni_agents.preferences import OmniPreferencesInstructionsProvider
from omnigent.omni_agents.skill_delivery import AgentSkillsProvider
from omnigent.omni_agents.skill_tools import (
    WRITE_TOOL,
    OmniSkillTools,
    SkillSessionContext,
    SkillSource,
    SkillWriteMode,
)
from omnigent.omni_agents.skills import SkillChange, ask_person, read_skill, read_skills
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from omnigent.server.auth import LEVEL_EDIT, LEVEL_MANAGE, LEVEL_READ
from tests.omni_agents.test_memory_isolation import FakeDocs

AGENT = "a" * 32
ALICE, BOB, CAROL = "alice", "bob", "carol"
VIEWER, EDITOR, MANAGER = "viewer", "editor", "manager"
LEVELS = {
    VIEWER: LEVEL_READ,
    EDITOR: LEVEL_EDIT,
    MANAGER: LEVEL_MANAGE,
    ALICE: LEVEL_EDIT,
    BOB: LEVEL_READ,
    CAROL: LEVEL_MANAGE,
}
BODY = {"description": "Review a schema migration", "instructions": "Step 1"}
#: Project artifacts everyone with access can see, as the server's stores hold them.
SHARED_ARTIFACTS = {
    (AGENT, "file", "docs/runbook.md"),
    (AGENT, "ticket", "T-7"),
    (AGENT, "artifact", "release-notes"),
}


def _as(user: str, *, from_agent: bool = False) -> dict[str, str]:
    headers = {"x-user": user}
    if from_agent:
        headers[ORCHESTRATION_SOURCE_HEADER] = "tool"
    return headers


class _Auth:
    def get_user_id(self, request: Request) -> str | None:
        return request.headers.get("x-user")


class _SkillAccess:
    def __init__(self, docs: FakeDocs) -> None:
        self._docs = docs

    @property
    def docs(self) -> FakeDocs:
        return self._docs

    def agent_level(self, agent_id: str, user_id: str | None) -> int | None:
        return LEVELS.get(user_id or "") if agent_id == AGENT else None


class _Layers:
    """Each layer's text by target, and which handler restored what."""

    def __init__(self) -> None:
        self.text: dict[str, str] = {}
        self.calls: list[tuple[str, str]] = []

    def handler(self, layer: str):
        def revert(record: AuditActionRecord) -> None:
            self.calls.append((layer, record.id))
            self.text[record.target_id] = record.before_snapshot

        return revert


class _Contexts:
    def __init__(self, context: SkillSessionContext | None = None) -> None:
        self.context = context

    def skill_context(self, conversation: Any) -> SkillSessionContext | None:
        return self.context


class _PassHost:
    async def auditor_projects(self) -> list[str]:
        return []

    async def last_pass_at(self, project_id: str) -> float | None:
        return None

    async def record_pass(self, project_id: str, at: float) -> None:
        return None

    async def changed_since(self, project_id: str, since: float) -> bool:
        return False

    async def deliver_pass(self, project_id: str, idempotency_key: str, text: str) -> bool:
        return True


class _Server(SimpleNamespace):
    client: TestClient
    docs: FakeDocs
    store: InMemoryAuditActionStore
    layers: _Layers
    runtime: OmniLearningRuntime
    contexts: _Contexts


@pytest.fixture
def server() -> _Server:
    docs, store, layers, contexts = FakeDocs(), InMemoryAuditActionStore(), _Layers(), _Contexts()
    revert = build_layer_revert_dispatcher(
        revert_mandate=layers.handler("mandate"),
        revert_skill=layers.handler("skill"),
        revert_memory=layers.handler("memory"),
        revert_preferences=layers.handler("preferences"),
    )
    runtime = build_omni_learning_runtime(
        auth_provider=_Auth(),
        docs=docs,
        skill_access=_SkillAccess(docs),
        skill_resolver=SimpleNamespace(skill_plan=lambda conversation: None),
        skill_contexts=contexts,
        artifact_exists_fn=lambda agent_id, kind, ref: (agent_id, kind, ref) in SHARED_ARTIFACTS,
        audit_store=store,
        agent_level=lambda request, agent_id, user: (
            LEVELS.get(user or "") if agent_id == AGENT else None
        ),
        revert_for=lambda request, agent_id: revert,
        guidance_target_for=lambda conversation: None,
        preference_contexts=SimpleNamespace(preference_context=lambda conversation: None),
        preference_reader=lambda agent_id, person: None,
        pass_host=_PassHost(),
    )
    app = FastAPI()

    @app.exception_handler(OmnigentError)
    async def _handle(request: Request, exc: OmnigentError) -> JSONResponse:
        return JSONResponse({"message": exc.message}, status_code=exc.http_status)

    mount_omni_learning_routes(
        app, skill_router=runtime.skill_router, auditor_router=runtime.auditor_router
    )
    return _Server(
        client=TestClient(app, raise_server_exceptions=False),
        docs=docs,
        store=store,
        layers=layers,
        runtime=runtime,
        contexts=contexts,
    )


def _skill_url(name: str = "review-migrations") -> str:
    return f"/v1/omni-agents/{AGENT}/skills/{name}"


def _save_url(save_id: str) -> str:
    return f"/v1/omni-agents/{AGENT}/skill-saves/{save_id}"


def _hold(
    server: _Server, person: str, name: str = "review-migrations", *, delete: bool = False
) -> str:
    change = SkillChange(name) if delete else SkillChange(name, **BODY)
    pending = ask_person(
        server.docs, AGENT, change, person=person, session_id="conv-1", delete=delete
    )
    return pending.id


def _decide(server: _Server, save_id: str, user: str, *, from_agent: bool = False):
    return server.client.post(
        _save_url(save_id), json={"choice": "everyone"}, headers=_as(user, from_agent=from_agent)
    )


# ── The runtime and its boundary ────────────────────────────────────────────


def test_runtime_holds_every_learning_part(server: _Server) -> None:
    runtime = server.runtime
    assert isinstance(runtime.guidance_provider, OmniGuidanceProvider)
    assert isinstance(runtime.preferences_provider, OmniPreferencesInstructionsProvider)
    assert isinstance(runtime.skills_provider, AgentSkillsProvider)
    assert isinstance(runtime.skill_tools, OmniSkillTools)
    assert isinstance(runtime.auditor_passes, AuditorPasses)
    skills = server.client.get(f"/v1/omni-agents/{AGENT}/skills", headers=_as(VIEWER))
    actions = server.client.get(f"/v1/omni-agents/{AGENT}/audit-actions", headers=_as(VIEWER))
    assert (skills.status_code, actions.status_code) == (200, 200)


def test_omni_agents_never_imports_the_factory_beta_store() -> None:
    package = Path(learning_server_wiring.__file__).parent
    offenders = []
    for path in sorted(package.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(), filename=str(path))):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module] + [f"{node.module}.{a.name}" for a in node.names]
            if any(
                n == "omnigent.factory.beta" or n.startswith("omnigent.factory.beta.")
                for n in names
            ):
                offenders.append(path.name)
    assert offenders == []


# ── Skill routes ────────────────────────────────────────────────────────────


def test_a_viewer_reads_skills_but_changes_none(server: _Server) -> None:
    client = server.client
    assert client.put(_skill_url(), json=BODY, headers=_as(MANAGER)).status_code == 200
    listed = client.get(f"/v1/omni-agents/{AGENT}/skills", headers=_as(VIEWER))
    assert listed.status_code == 200
    assert [s["name"] for s in listed.json()["data"]] == ["review-migrations"]
    read = client.get(_skill_url(), headers=_as(VIEWER))
    assert read.status_code == 200 and read.json()["instructions"] == "Step 1"
    assert client.put(_skill_url(), json=BODY, headers=_as(VIEWER)).status_code == 403
    assert client.delete(_skill_url(), headers=_as(VIEWER)).status_code == 403
    assert _decide(server, _hold(server, VIEWER, "viewer-skill"), VIEWER).status_code == 403
    assert read_skill(server.docs, AGENT, "viewer-skill") is None


def test_an_editor_saves_only_new_or_own_skills_through_a_held_save(server: _Server) -> None:
    client = server.client
    assert client.put(_skill_url("new-one"), json=BODY, headers=_as(EDITOR)).status_code == 403
    assert client.put(_skill_url(), json=BODY, headers=_as(MANAGER)).status_code == 200
    assert client.delete(_skill_url(), headers=_as(EDITOR)).status_code == 403

    saved = _decide(server, _hold(server, EDITOR, "new-one"), EDITOR)
    assert saved.status_code == 200 and saved.json()["status"] == "saved"
    assert read_skill(server.docs, AGENT, "new-one").updated_by == EDITOR
    updated = _decide(server, _hold(server, EDITOR, "new-one"), EDITOR)
    assert updated.status_code == 200 and updated.json()["status"] == "saved"

    assert _decide(server, _hold(server, EDITOR), EDITOR).status_code == 403
    deletion = _hold(server, EDITOR, delete=True)
    assert _decide(server, deletion, EDITOR).status_code == 403
    assert read_skill(server.docs, AGENT, "review-migrations").updated_by == MANAGER


def test_a_manager_changes_any_skill(server: _Server) -> None:
    client = server.client
    created = client.put(_skill_url(), json=BODY, headers=_as(MANAGER))
    assert created.status_code == 200 and created.json()["status"] == "created"
    assert _decide(server, _hold(server, EDITOR, "editors"), EDITOR).status_code == 200
    replaced = _decide(server, _hold(server, MANAGER, "editors"), MANAGER)
    assert replaced.status_code == 200 and replaced.json()["status"] == "saved"
    deleted = _decide(server, _hold(server, MANAGER, "editors", delete=True), MANAGER)
    assert deleted.status_code == 200 and deleted.json()["status"] == "deleted"
    assert client.delete(_skill_url(), headers=_as(MANAGER)).status_code in (200, 204)
    assert read_skills(server.docs, AGENT) == []


def test_the_agent_itself_is_refused_even_with_a_managers_token(server: _Server) -> None:
    client = server.client
    agent = _as(MANAGER, from_agent=True)
    assert client.put(_skill_url(), json=BODY, headers=agent).status_code == 403
    assert client.put(_skill_url(), json=BODY, headers=_as(MANAGER)).status_code == 200
    assert client.delete(_skill_url(), headers=agent).status_code == 403
    held = _hold(server, MANAGER, "self-approved")
    assert _decide(server, held, MANAGER, from_agent=True).status_code == 403
    assert read_skill(server.docs, AGENT, "self-approved") is None
    assert read_skill(server.docs, AGENT, "review-migrations") is not None


def test_a_built_in_skill_name_is_reserved(server: _Server) -> None:
    response = server.client.put(_skill_url("omni-learning"), json=BODY, headers=_as(MANAGER))
    assert response.status_code == 403


# ── Self-edit routes ────────────────────────────────────────────────────────


def _shared_edit(server: _Server, after: str = "act on flaky reruns") -> AuditActionRecord:
    server.layers.text["mandate"] = after
    return server.store.record_action(
        AGENT,
        layer=LearningLayer.MANDATE,
        target_id="mandate",
        summary="Act without asking on flaky reruns",
        before_snapshot="ask first",
        after_snapshot=after,
    )


def _alices_edit(server: _Server) -> AuditActionRecord:
    server.layers.text["prefs:alice"] = "short replies"
    return server.store.record_action(
        AGENT,
        layer=LearningLayer.PERSONAL_PREFERENCES,
        target_id="prefs:alice",
        summary="Prefers short replies",
        before_snapshot="",
        after_snapshot="short replies",
        owner=ALICE,
    )


def _actions(server: _Server, user: str) -> list[dict[str, Any]]:
    response = server.client.get(f"/v1/omni-agents/{AGENT}/audit-actions", headers=_as(user))
    assert response.status_code == 200
    return response.json()["actions"]


def _undo(server: _Server, action_id: str, user: str, *, from_agent: bool = False):
    return server.client.post(
        f"/v1/omni-agents/{AGENT}/audit-actions/{action_id}/undo",
        headers=_as(user, from_agent=from_agent),
    )


def test_a_shared_edit_is_seen_by_all_and_undone_only_by_a_manager(server: _Server) -> None:
    record = _shared_edit(server)
    for user, can_undo in ((VIEWER, False), (EDITOR, False), (MANAGER, True)):
        [view] = _actions(server, user)
        assert view["id"] == record.id and view["undo_available"] is can_undo
    assert _undo(server, record.id, VIEWER).status_code == 403
    assert _undo(server, record.id, EDITOR).status_code == 403
    assert _undo(server, record.id, MANAGER, from_agent=True).status_code == 403
    assert server.layers.calls == []

    undone = _undo(server, record.id, MANAGER)
    assert undone.status_code == 200
    body = undone.json()
    assert body["status"] == AuditActionStatus.UNDONE.value and body["do_not_redo"] is True
    assert body["undone_by"] == MANAGER
    assert server.layers.calls == [("mandate", record.id)]
    assert server.layers.text["mandate"] == "ask first"
    with pytest.raises(AuditEditRefusedError):
        _shared_edit(server)
    again = _undo(server, record.id, MANAGER)
    assert again.status_code == 200 and server.layers.calls == [("mandate", record.id)]


def test_a_preferences_edit_is_its_owners_alone(server: _Server) -> None:
    record = _alices_edit(server)
    [view] = _actions(server, ALICE)
    assert view["id"] == record.id and view["after_snapshot"] == "short replies"
    assert view["undo_available"] is True
    assert _actions(server, BOB) == []
    assert _actions(server, CAROL) == []
    assert _undo(server, record.id, BOB).status_code == 404
    assert _undo(server, record.id, CAROL).status_code == 404
    assert server.layers.calls == []

    undone = _undo(server, record.id, ALICE)
    assert undone.status_code == 200 and undone.json()["do_not_redo"] is True
    assert server.layers.calls == [("preferences", record.id)]
    assert server.layers.text["prefs:alice"] == ""


@pytest.mark.parametrize(
    "action_id", ["nope", "../" + "0" * 29, "Z" * 32, "0" * 31, "0" * 33, "f" * 32]
)
def test_a_malformed_or_unknown_action_id_is_404_never_500(
    server: _Server, action_id: str
) -> None:
    _shared_edit(server)
    assert _undo(server, action_id, MANAGER).status_code == 404


def test_someone_without_access_gets_404_on_the_log(server: _Server) -> None:
    record = _shared_edit(server)
    listed = server.client.get(f"/v1/omni-agents/{AGENT}/audit-actions", headers=_as("stranger"))
    assert listed.status_code == 404
    assert _undo(server, record.id, "stranger").status_code == 404


# ── Revert dispatch ─────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("layer", "handler"),
    [
        (LearningLayer.MANDATE, "mandate"),
        (LearningLayer.SKILL, "skill"),
        (LearningLayer.SHARED_MEMORY, "memory"),
        (LearningLayer.PERSONAL_PREFERENCES, "preferences"),
    ],
)
def test_undo_dispatches_to_the_edited_layer(
    server: _Server, layer: LearningLayer, handler: str
) -> None:
    record = server.store.record_action(
        AGENT,
        layer=layer,
        target_id="target",
        summary="An edit",
        before_snapshot="before",
        after_snapshot="after",
        owner=MANAGER if layer is LearningLayer.PERSONAL_PREFERENCES else None,
    )
    assert _undo(server, record.id, MANAGER).status_code == 200
    assert server.layers.calls == [(handler, record.id)]
    assert server.store.get_action(AGENT, record.id).do_not_redo is True


def test_a_layer_without_a_handler_is_a_clear_error_and_nothing_changes() -> None:
    store = InMemoryAuditActionStore()
    revert = build_layer_revert_dispatcher(revert_mandate=lambda record: None)
    record = store.record_action(
        AGENT,
        layer=LearningLayer.SKILL,
        target_id="review-migrations",
        summary="Tighten step 2",
        before_snapshot="before",
        after_snapshot="after",
    )
    with pytest.raises(OmnigentError, match="skill layer") as refused:
        revert.check(record)
    assert refused.value.code == ErrorCode.INVALID_INPUT
    with pytest.raises(OmnigentError, match="skill layer"):
        store.undo_action(AGENT, record.id, actor_user_id=MANAGER, revert_fn=revert)
    assert store.get_action(AGENT, record.id).status is AuditActionStatus.APPLIED


# ── Shared-source verification ──────────────────────────────────────────────


def _verifier():
    return build_shared_source_verifier(
        lambda agent_id, kind, ref: (agent_id, kind, ref) in SHARED_ARTIFACTS
    )


@pytest.mark.parametrize(
    "source",
    [
        {"kind": "file", "ref": "docs/runbook.md"},
        {"kind": "ticket", "ref": "T-7"},
        {"kind": "artifact", "ref": "release-notes"},
        SkillSource(kind="file", ref="docs/runbook.md"),
    ],
)
def test_a_verified_shared_artifact_is_accepted(source: Any) -> None:
    assert _verifier()(None, AGENT, source) is True


@pytest.mark.parametrize(
    "source",
    [
        {"kind": "file", "ref": "docs/private-notes.md"},
        {"kind": "ticket", "ref": "T-999"},
        {"kind": "pr", "ref": "#12"},
        {"kind": "dm", "ref": "docs/runbook.md"},
        {"kind": "file", "ref": ""},
        {"kind": "file", "ref": "   "},
        {"kind": "file", "ref": "../other-project/docs/runbook.md"},
        {"kind": "file", "ref": "docs/../../runbook.md"},
        {"kind": "file", "ref": "/etc/passwd"},
        {"kind": "file", "ref": "docs\\runbook.md"},
        {"kind": "file", "ref": "docs/runbook.md\x00"},
        {"kind": "file", "ref": "x" * 501},
        {"kind": "file"},
        {"kind": 3, "ref": "T-7"},
        "docs/runbook.md",
        None,
    ],
)
def test_missing_private_or_escaping_refs_are_refused(source: Any) -> None:
    assert _verifier()(None, AGENT, source) is False


def test_another_agents_artifact_and_a_failing_lookup_are_refused() -> None:
    assert _verifier()(None, "b" * 32, {"kind": "file", "ref": "docs/runbook.md"}) is False

    def broken(agent_id: str, kind: str, ref: str) -> bool:
        raise RuntimeError("store down")

    verify = build_shared_source_verifier(broken)
    assert verify(None, AGENT, {"kind": "file", "ref": "docs/runbook.md"}) is False
    truthy = build_shared_source_verifier(lambda agent_id, kind, ref: "yes")  # type: ignore[arg-type, return-value]
    assert truthy(None, AGENT, {"kind": "file", "ref": "docs/runbook.md"}) is False


def _write_from_task(server: _Server, name: str, ref: str) -> dict[str, Any]:
    server.contexts.context = SkillSessionContext(AGENT, SkillWriteMode.TASK, ALICE, LEVEL_EDIT)
    arguments = {"name": name, **BODY, "source": {"kind": "file", "ref": ref}}
    session = SimpleNamespace(id="conv-1", project_id=AGENT)
    result = asyncio.run(server.runtime.skill_tools.call(session, WRITE_TOOL, arguments, None))
    assert result["isError"] is False
    return json.loads(result["result"]["output"])


def test_the_runtimes_skill_tools_trust_only_server_verified_sources(server: _Server) -> None:
    shared = _write_from_task(server, "from-runbook", "docs/runbook.md")
    assert shared["status"] == "created"
    assert read_skill(server.docs, AGENT, "from-runbook").updated_by == ALICE
    held = _write_from_task(server, "from-notes", "docs/private-notes.md")
    assert held["status"] == "needs_ok"
    assert read_skill(server.docs, AGENT, "from-notes") is None
    escaped = _write_from_task(server, "from-escape", "../docs/runbook.md")
    assert escaped["status"] == "needs_ok"
