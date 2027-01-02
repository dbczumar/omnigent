"""The live server integration of Omni Agent learning: Factory access, guidance, lifecycle."""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from fastapi import FastAPI, Request

from omnigent.entities.project import is_project_owner
from omnigent.omni_agents import auditor_passes as auditor_passes_module
from omnigent.omni_agents.auditor import AuditActionRecord, AuditActionStore, RevertFn
from omnigent.omni_agents.auditor_delivery import AuditorPassDelivery
from omnigent.omni_agents.auditor_passes import AuditorPasses
from omnigent.omni_agents.beta_audit_backend import build_beta_audit_store, build_beta_doc_store
from omnigent.omni_agents.delete_confirmation_routes import create_delete_confirmation_router
from omnigent.omni_agents.delete_confirmations import (
    ConfirmationStore,
    DeleteConfirmations,
    DocSkillDeletes,
    StoreGoalDeletes,
)
from omnigent.omni_agents.guidance import (
    GuidanceAudience,
    OmniGuidanceProvider,
    SessionGuidanceTarget,
)
from omnigent.omni_agents.learning_server_wiring import (
    ArtifactExistsFn,
    LayerRevertDispatcher,
    OmniLearningRuntime,
    _preferences_memory,
    _revert_mandate,
    _revert_preferences,
    _revert_shared_memory,
    _revert_skill,
    _shared_memory_path,
    build_layer_revert_dispatcher,
    build_omni_learning_runtime,
)
from omnigent.omni_agents.learning_triggers import LearningLayer
from omnigent.omni_agents.preferences import (
    PreferenceContext,
    SessionKind,
    memory_preference_reader,
)
from omnigent.omni_agents.skill_delivery import (
    SessionSkillPlan,
    SessionSkillTarget,
)
from omnigent.omni_agents.skill_tools import (
    SkillSessionContext,
    SkillWriteMode,
)
from omnigent.omni_agents.skills import add_held_delete_listener
from omnigent.omni_agents.startup_text import ActiveGoal
from omnigent.omni_agents.text_patterns import HEX_ID_PATTERN
from omnigent.omni_agents.work_tools import OmniWorkTools
from omnigent.server.auth import LEVEL_MANAGE
from omnigent.server.routes._auth_helpers import require_user
from omnigent.server.session_instructions import register_session_instructions_provider
from omnigent.stores.conversation_store import PROJECT_IDENTITY_LABEL_KEY

if TYPE_CHECKING:
    from omnigent.entities import Conversation, Project
    from omnigent.omni_agents.memory import DocStore
    from omnigent.server.auth import AuthProvider
    from omnigent.stores.file_store import FileStore
    from omnigent.stores.memory_store import MemoryStore

_logger = logging.getLogger(__name__)

# ── The live server ─────────────────────────────────────────────────────────
#
# Everything below reaches Factory through the server's ``FactoryRuntime`` object, never
# by importing Factory's stores, so importing this module (and the server app) loads no
# beta code. The beta store itself opens on the first document call.

#: Which Factory projects are Omni Agents whose sessions get the learning layers, asked
#: per session. Deployments replace ``app.state.omni_agent_sessions_gate``; by default
#: no session's startup text changes.
AgentSessionsGate = Callable[[str], bool]
#: The Factory projects whose auditor runs passes, asked each tick; none by default.
AuditorProjectsFn = Callable[[], Sequence[str]]


_TICKET_NUMBER = re.compile(r"(?:T-|#)?([1-9][0-9]{0,8})", re.IGNORECASE)


class LazyBetaStoreProxy:
    """The Factory beta store's document calls, opening the store on the first one.

    Reading ``factory.beta`` imports the beta package, so the proxy waits for a real
    read or write; building the learning runtime and mounting its routes touch nothing.
    """

    def __init__(self, factory: Any) -> None:
        self._factory = factory

    @property
    def store(self) -> Any:
        return self._factory.beta

    def get_doc(self, project_id: str, kind: str, key: str) -> Any:
        return self.store.get_doc(project_id, kind, key)

    def get_docs_across_projects(self, kind: str, refs: Sequence[tuple[str, str]]) -> Any:
        return self.store.get_docs_across_projects(kind, refs)

    def list_docs(
        self,
        project_id: str,
        kind: str,
        *,
        prefix: str = "",
        after: str | None = None,
        limit: int = 50,
    ) -> Any:
        return self.store.list_docs(project_id, kind, prefix=prefix, after=after, limit=limit)

    def put_doc(
        self,
        project_id: str,
        kind: str,
        key: str,
        payload: dict[str, Any],
        *,
        insert_only: bool = False,
    ) -> bool:
        return bool(self.store.put_doc(project_id, kind, key, payload, insert_only=insert_only))

    def update_doc(
        self,
        project_id: str,
        kind: str,
        key: str,
        change: Callable[[dict[str, Any]], dict[str, Any] | None],
        *,
        matches: Callable[[dict[str, Any]], bool] | None = None,
        take_quota: bool = True,
    ) -> bool:
        return bool(
            self.store.update_doc(
                project_id, kind, key, change, matches=matches, take_quota=take_quota
            )
        )

    def delete_doc(self, project_id: str, kind: str, key: str) -> bool:
        return bool(self.store.delete_doc(project_id, kind, key))


class FactoryAgentAccess:
    """An Omni Agent is a Factory project; who may reach it is Factory's answer.

    An agent exists for a caller only while Factory and beta storage are on for its
    project and the caller can open the project; otherwise it is ``None``, the same
    404 as a missing agent.
    """

    def __init__(self, factory: Any, docs: DocStore) -> None:
        self._factory = factory
        self._docs = docs

    @property
    def docs(self) -> DocStore:
        return self._docs

    def project(self, agent_id: str) -> Project | None:
        """The agent's project while its beta gate is open, else ``None``."""
        factory = self._factory
        if not isinstance(agent_id, str) or not HEX_ID_PATTERN.fullmatch(agent_id):
            return None
        if not factory.may_be_enabled() or not factory.beta_ready():
            return None
        project = factory.project(agent_id)
        if project is None:
            return None
        omni_block = project.config.get("omni_agent")
        omni_active = isinstance(omni_block, dict) and omni_block.get("deleted_at") is None
        if not factory.project_active(project) and not omni_active:
            return None
        return project if factory.beta_open(agent_id) else None

    def agent_level(self, agent_id: str, user_id: str | None) -> int | None:
        project = self.project(agent_id)
        if project is None:
            return None
        if is_project_owner(project, user_id):
            return LEVEL_MANAGE
        return self._factory.access_provider.level(project, user_id)


def _memory_store_for(
    app: FastAPI, memory_store: MemoryStore | None, person: str | None
) -> MemoryStore | None:
    """*memory_store* while long-term memory is on and *person* hasn't turned it off.

    The same two checks a session's memory headers make; an unreadable choice is off.
    """
    if memory_store is None or not person:
        return None
    memory_available = getattr(app.state, "memory_available", None)
    settings_store = getattr(app.state, "user_settings_store", None)
    try:
        if memory_available is None or not memory_available():
            return None
        if settings_store is not None and not settings_store.get_managed_memory_enabled(
            user_id=person
        ):
            return None
    except Exception:
        _logger.warning("Memory preference check failed; treating memory as off", exc_info=True)
        return None
    return memory_store


def _ticket_exists(factory: Any, agent_id: str, ref: str) -> bool:
    tickets = factory.tickets
    if HEX_ID_PATTERN.fullmatch(ref):
        return tickets.get_ticket(agent_id, ref) is not None
    number = _TICKET_NUMBER.fullmatch(ref)
    return number is not None and (
        tickets.get_ticket_by_number(agent_id, int(number.group(1))) is not None
    )


def _project_file_exists(file_store: FileStore, agent_id: str, ref: str) -> bool:
    from omnigent.factory.file_lifecycle import scope

    files_scope = scope(agent_id)
    if HEX_ID_PATTERN.fullmatch(ref):
        return file_store.get(ref, session_id=files_scope) is not None
    return file_store.find_by_filename(files_scope, ref) is not None


def build_artifact_exists_fn(
    access: FactoryAgentAccess, factory: Any, *, file_store: FileStore | None = None
) -> ArtifactExistsFn:
    """Whether a cited source is one of the agent's project tickets or files.

    Project tickets and files are shared with everyone who can open the project. A
    ticket is cited by number (``T-7``) or id, a file or artifact by id or file name.
    A closed gate, a missing source or a failed lookup is ``False``; it never raises.
    """

    def exists(agent_id: str, kind: str, ref: str) -> bool:
        try:
            if access.project(agent_id) is None:
                return False
            if kind == "ticket":
                return _ticket_exists(factory, agent_id, ref)
            files = file_store if file_store is not None else factory.file_store
            if kind in ("file", "artifact") and files is not None:
                return _project_file_exists(files, agent_id, ref)
            return False
        except Exception:
            _logger.warning("Couldn't look up a cited source", exc_info=True)
            return False

    return exists


class _FactoryAgentSessions:
    """How one session relates to its Omni Agent, for the providers and skill tools.

    A session with a Factory role is the agent's team at work; any other session on the
    project is its owner's chat with the agent. Only projects the gate names count.
    """

    def __init__(self, factory: Any, access: FactoryAgentAccess, gate: AgentSessionsGate) -> None:
        self._factory = factory
        self._access = access
        self._gate = gate

    def may_apply(self, conversation: Conversation) -> bool:
        """Reads nothing: only sessions in a project while Factory may be on."""
        return bool(conversation.project_id) and self._factory.may_be_enabled()

    def agent(self, conversation: Conversation) -> tuple[str, bool, str | None] | None:
        """``(agent_id, is_role_session, person)``, or ``None`` outside an Omni Agent."""
        from omnigent.db.db_models import current_workspace_id
        from omnigent.factory.background import background_scope

        agent_id = conversation.project_id
        if not agent_id or not self.may_apply(conversation):
            return None
        try:
            # Session inits read with no principal, as Factory's own instructions do.
            with background_scope(current_workspace_id()):
                if not self._gate(agent_id) or self._access.project(agent_id) is None:
                    return None
                role = bool((conversation.labels or {}).get(PROJECT_IDENTITY_LABEL_KEY))
                person = None if role else self._factory.owner_of_session(conversation)
        except Exception:
            _logger.warning(
                "Couldn't place session %s with its agent", conversation.id, exc_info=True
            )
            return None
        return agent_id, role, person

    def level(self, agent_id: str, person: str | None) -> int | None:
        from omnigent.db.db_models import current_workspace_id
        from omnigent.factory.background import background_scope

        if person is None:
            return None
        with background_scope(current_workspace_id()):
            return self._access.agent_level(agent_id, person)

    def guidance_target(self, conversation: Conversation) -> SessionGuidanceTarget | None:
        placed = self.agent(conversation)
        if placed is None:
            return None
        agent_id, role, person = placed
        audience = GuidanceAudience.WORKER if role else GuidanceAudience.FRONT_CHAT
        return SessionGuidanceTarget(audience=audience, agent_id=agent_id, person=person)

    def preference_context(self, conversation: Conversation) -> PreferenceContext | None:
        placed = self.agent(conversation)
        if placed is None:
            return None
        agent_id, role, person = placed
        if role:
            # A role session works on many people's tickets, so none of them is loaded.
            return PreferenceContext(agent_id, SessionKind.ROLE)
        level = self.level(agent_id, person)
        manager = level is not None and level >= LEVEL_MANAGE
        return PreferenceContext(
            agent_id, SessionKind.FRONT_CHAT, chat_person=person, is_manager=manager
        )

    def skill_plan(self, conversation: Conversation) -> SessionSkillPlan:
        placed = self.agent(conversation)
        if placed is None:
            return SessionSkillPlan(SessionSkillTarget.NONE)
        agent_id, role, _person = placed
        target = SessionSkillTarget.AGENT_TEAM if role else SessionSkillTarget.AGENT_CHAT
        return SessionSkillPlan(target, home_agent_id=agent_id)

    def skill_context(self, conversation: Conversation) -> SkillSessionContext | None:
        placed = self.agent(conversation)
        if placed is None:
            return None
        agent_id, role, person = placed
        if role:
            return SkillSessionContext(agent_id, SkillWriteMode.TASK)
        level = self.level(agent_id, person)
        return SkillSessionContext(agent_id, SkillWriteMode.PERSON_CHAT, person, level)


class _GatedGuidanceProvider:
    """:class:`OmniGuidanceProvider` with an ``applies`` check that reads nothing,
    so sessions outside a project start without a worker thread for it."""

    for_sdk_harnesses = True

    def __init__(self, provider: OmniGuidanceProvider, sessions: _FactoryAgentSessions) -> None:
        self._provider = provider
        self._sessions = sessions

    def applies(self, conversation: Conversation) -> bool:
        return self._sessions.may_apply(conversation)

    def current_instructions(self, conversation: Conversation) -> str | None:
        return self._provider.current_instructions(conversation)


def _default_omni_agent_sessions_gate(factory: Any) -> AgentSessionsGate:
    """Default gate: active Omni Agent projects (non-deleted ``omni_agent`` config)."""

    def _is_active_omni_agent(agent_id: str) -> bool:
        if not isinstance(agent_id, str) or not HEX_ID_PATTERN.fullmatch(agent_id):
            return False
        project = factory.project(agent_id)
        if project is None:
            return False
        omni_block = project.config.get("omni_agent")
        return isinstance(omni_block, dict) and omni_block.get("deleted_at") is None

    return _is_active_omni_agent


def _default_omni_auditor_projects(app: FastAPI, factory: Any) -> AuditorProjectsFn:
    """Default auditor project enumeration: active Omni Agents with non-retired auditors."""

    def _active_auditor_projects() -> Sequence[str]:
        import json

        from sqlalchemy import select

        from omnigent.db.db_models import SqlProject, current_workspace_id
        from omnigent.factory.background import background_scope
        from omnigent.omni_agents.auditor import auditor_retired

        if not factory.may_be_enabled():
            return ()
        project_store = getattr(app.state, "project_store", None) or getattr(
            factory, "_project_store", None
        )
        session_ctx = getattr(project_store, "_session", None)
        if session_ctx is None:
            return ()
        ids: list[str] = []
        try:
            ws_id = current_workspace_id()
            with background_scope(ws_id):
                stmt = (
                    select(SqlProject.id, SqlProject.config)
                    .where(SqlProject.workspace_id == ws_id)
                    .order_by(SqlProject.created_at, SqlProject.id)
                )
                with session_ctx("list_omni_auditor_projects") as session:
                    for project_id, raw_config in session.execute(stmt):
                        if not raw_config:
                            continue
                        try:
                            parsed = json.loads(raw_config)
                        except (TypeError, ValueError):
                            continue
                        if not isinstance(parsed, dict):
                            continue
                        omni_block = parsed.get("omni_agent")
                        if not isinstance(omni_block, dict):
                            continue
                        if omni_block.get("deleted_at") is not None:
                            continue
                        if bool(omni_block.get("archived")):
                            continue
                        if auditor_retired(parsed):
                            continue
                        ids.append(str(project_id))
        except Exception:
            _logger.warning("Couldn't enumerate active Omni Agent auditor projects", exc_info=True)
            return ()
        return tuple(ids)

    return _active_auditor_projects


class _PassHost:
    """The server's side of auditor passes: which agents, and when each last ran.

    Delivering a pass needs the auditor's own session, so until a deployment supplies
    *deliver* a due pass is reported undelivered and retried with backoff.
    """

    def __init__(
        self,
        projects: AuditorProjectsFn,
        deliver: Callable[[str, str, str], Awaitable[bool]] | None = None,
    ) -> None:
        self._projects = projects
        self._deliver = deliver
        self._last: dict[str, float] = {}

    async def auditor_projects(self) -> Sequence[str]:
        return list(await asyncio.to_thread(self._projects))

    async def last_pass_at(self, project_id: str) -> float | None:
        return self._last.get(project_id)

    async def record_pass(self, project_id: str, at: float) -> None:
        self._last[project_id] = at

    async def changed_since(self, project_id: str, since: float) -> bool:
        del project_id, since  # Without a change feed, every due pass looks.
        return True

    async def deliver_pass(self, project_id: str, idempotency_key: str, text: str) -> bool:
        if self._deliver is None:
            return False
        return await self._deliver(project_id, idempotency_key, text)


@dataclass(frozen=True)
class OmniLearningApp:
    """The learning runtime as one server wires it, with the stores its parts share."""

    runtime: OmniLearningRuntime
    docs: DocStore
    audit_store: AuditActionStore
    access: FactoryAgentAccess
    artifact_exists: ArtifactExistsFn

    @property
    def auditor_passes(self) -> AuditorPasses:
        return self.runtime.auditor_passes


def mount_omni_learning_app(
    app: FastAPI,
    *,
    factory: Any,
    auth_provider: AuthProvider | None,
    file_store: FileStore | None = None,
    memory_store: MemoryStore | None = None,
    passes_options: Mapping[str, Any] | None = None,
) -> OmniLearningApp:
    """Build the learning runtime over *factory*'s stores, mount its routes and keep it
    on ``app.state.omni_learning``. Runs no query and opens no beta store.

    The routes answer 404 unless Factory's beta gate is open for the agent's project and
    the caller can open it. Session layers apply only to the projects
    ``app.state.omni_agent_sessions_gate`` names, and passes only to those
    ``app.state.omni_auditor_projects`` returns; both name none until a deployment sets them.
    """
    proxy = LazyBetaStoreProxy(factory)
    docs = build_beta_doc_store(proxy)
    audit_store = build_beta_audit_store(proxy)
    access = FactoryAgentAccess(factory, docs)
    if not hasattr(app.state, "omni_agent_sessions_gate"):
        app.state.omni_agent_sessions_gate = _default_omni_agent_sessions_gate(factory)
    if not hasattr(app.state, "omni_auditor_projects"):
        app.state.omni_auditor_projects = _default_omni_auditor_projects(app, factory)
    sessions = _FactoryAgentSessions(
        factory, access, lambda agent_id: bool(app.state.omni_agent_sessions_gate(agent_id))
    )

    def agent_level(request: Request, agent_id: str, user_id: str | None) -> int | None:
        del request
        return access.agent_level(agent_id, user_id)

    def memory_for(person: str | None) -> MemoryStore | None:
        return _memory_store_for(app, memory_store, person)

    def preflight(record: AuditActionRecord) -> None:
        if record.layer is LearningLayer.PERSONAL_PREFERENCES:
            _preferences_memory(memory_for, record)
        elif record.layer is LearningLayer.SHARED_MEMORY:
            _shared_memory_path(record)

    def dispatcher(actor: str | None, level: int | None) -> LayerRevertDispatcher:
        return build_layer_revert_dispatcher(
            revert_mandate=lambda record: _revert_mandate(
                factory, record, actor=actor, level=level
            ),
            revert_skill=lambda record: _revert_skill(docs, record, by=actor),
            revert_memory=lambda record: _revert_shared_memory(docs, record),
            revert_preferences=lambda record: _revert_preferences(memory_for, record),
            preflight=preflight,
        )

    def revert_for(request: Request, agent_id: str) -> RevertFn:
        actor = require_user(request, auth_provider)
        return dispatcher(actor, access.agent_level(agent_id, actor))

    def check_revert(request: Request, record: AuditActionRecord) -> None:
        del request  # What can be restored doesn't depend on who asks.
        dispatcher(None, None).check(record)

    artifact_exists = build_artifact_exists_fn(access, factory, file_store=file_store)
    goals_provider = _AppGoalsContextProvider(app)

    def confirmation_store() -> ConfirmationStore | None:
        return getattr(getattr(app.state, "omni_agents", None), "store", None)

    def delete_confirmations() -> DeleteConfirmations | None:
        store = confirmation_store()
        if store is None:
            return None
        goal_store = getattr(app.state, "goal_store", None)
        goals = (
            StoreGoalDeletes(goal_store, getattr(app.state, "goal_access_resolver", None))
            if goal_store is not None
            else None
        )
        return DeleteConfirmations(
            store, goals=goals, skills=DocSkillDeletes(docs, access.agent_level)
        )

    runtime = build_omni_learning_runtime(
        auth_provider=auth_provider,
        docs=docs,
        skill_access=access,
        skill_resolver=sessions,
        skill_contexts=sessions,
        artifact_exists_fn=artifact_exists,
        audit_store=audit_store,
        agent_level=agent_level,
        revert_for=revert_for,
        check_revert=check_revert,
        guidance_target_for=sessions.guidance_target,
        goals=goals_provider,
        preference_contexts=sessions,
        preference_reader=memory_preference_reader(memory_for),
        pass_host=_PassHost(
            lambda: tuple(app.state.omni_auditor_projects()),
            deliver=AuditorPassDelivery(app, factory),
        ),
        enabled=factory.may_be_enabled,
        passes_options=passes_options,
        delete_confirmations=confirmation_store,
    )
    runtime.mount(app)
    app.include_router(
        create_delete_confirmation_router(auth_provider, delete_confirmations), prefix="/v1"
    )
    app.state.omni_delete_confirmations = delete_confirmations
    wired = OmniLearningApp(
        runtime=runtime,
        docs=docs,
        audit_store=audit_store,
        access=access,
        artifact_exists=artifact_exists,
    )
    app.state.omni_learning = wired
    app.state.omni_learning_sessions = sessions
    return wired


class _AppGoalsContextProvider:
    """Reads active Goals for an agent (and optional caller) from ``app.state.goal_store``."""

    def __init__(self, app: FastAPI) -> None:
        self._app = app

    def active_goals(self, agent_id: str, *, person: str | None) -> Sequence[ActiveGoal]:
        from datetime import UTC, datetime

        from sqlalchemy.exc import SQLAlchemyError

        from omnigent.errors import OmnigentError

        goal_store = getattr(self._app.state, "goal_store", None)
        if goal_store is None:
            return ()
        try:
            page = goal_store.list_agent_goals_page(agent_id, status="active", limit=20)
            goals = list(page.goals)
            if person:
                personal = goal_store.list_global_goals_page(
                    user_id=person,
                    accessible_agent_ids=(),
                    status="active",
                    limit=10,
                )
                seen = {g.id for g in goals}
                goals.extend(g for g in personal.goals if g.id not in seen)
        except (SQLAlchemyError, OmnigentError):
            _logger.warning("Could not load active goals for agent %s", agent_id, exc_info=True)
            return ()
        out: list[ActiveGoal] = []
        for g in goals:
            counts = getattr(g, "counts", None)
            progress = None
            if counts is not None:
                parts = [f"{counts.active_tasks} active"]
                if counts.done_tasks:
                    parts.append(f"{counts.done_tasks} done")
                if counts.needs_you_count:
                    parts.append(f"{counts.needs_you_count} needs you")
                progress = ", ".join(parts)
            target_date: str | None = None
            if isinstance(g.target_date, int):
                target_date = datetime.fromtimestamp(g.target_date, tz=UTC).strftime("%Y-%m-%d")
            elif isinstance(g.target_date, str):
                target_date = g.target_date
            out.append(
                ActiveGoal(
                    goal_id=g.id,
                    title=g.title,
                    success_criteria=g.description or None,
                    progress=progress,
                    target_date=target_date,
                )
            )
        return tuple(out)


def start_omni_learning(app: FastAPI) -> None:
    """Register the learning layers, skill/work tools, and auditor passes, on the running loop.

    Does nothing on a server without :func:`mount_omni_learning_app`.
    """
    wired: OmniLearningApp | None = getattr(app.state, "omni_learning", None)
    if wired is None or getattr(app.state, "omni_learning_unregister", None):
        return
    runtime = wired.runtime
    # Kept before each step, so stop_omni_learning undoes a start that failed partway.
    unregister: list[Callable[[], None]] = []
    app.state.omni_learning_unregister = unregister
    # Identity and goals first, then the compact skills index, then preferences.
    guidance = _GatedGuidanceProvider(runtime.guidance_provider, app.state.omni_learning_sessions)
    unregister.append(register_session_instructions_provider(guidance))
    unregister.append(register_session_instructions_provider(runtime.skills_index_provider))
    unregister.append(register_session_instructions_provider(runtime.preferences_provider))
    confirmations = getattr(app.state, "omni_delete_confirmations", None)
    if confirmations is not None:

        def settle_skill_save(agent_id: str, save_id: str, person: str, answer: str) -> None:
            service = confirmations()
            if service is not None:
                service.settle_skill_save(agent_id, save_id, person, answer)

        unregister.append(add_held_delete_listener(settle_skill_save))
    factory = getattr(app.state, "factory", None)
    if factory is not None:
        unregister.append(factory.register_tool_provider(runtime.skill_tools))
        goal_store = getattr(app.state, "goal_store", None)
        goal_resolver = getattr(app.state, "goal_access_resolver", None)
        omni_agents = getattr(app.state, "omni_agents", None)
        if goal_store is not None or omni_agents is not None:
            from omnigent.server.routes.sessions import announce_projects_changed

            agent_service = getattr(omni_agents, "agent_service", None)
            agent_threads = getattr(omni_agents, "agent_threads", None)
            conversation_store = getattr(agent_threads, "_conversations", None) or getattr(
                app.state, "conversation_store", None
            )
            project_store = getattr(factory, "project_store", None) or getattr(
                agent_service, "_projects", None
            )
            work_tools = OmniWorkTools(
                goal_store=goal_store,
                goal_access_resolver=goal_resolver,
                orchestration_store=getattr(omni_agents, "store", None),
                state_machine=getattr(omni_agents, "state_machine", None),
                agent_service=agent_service,
                agent_threads=agent_threads,
                conversation_store=conversation_store,
                permission_store=getattr(app.state, "permission_store", None),
                host_registry=getattr(app.state, "host_registry", None),
                host_store=getattr(app.state, "host_store", None),
                turn_delivery=getattr(app.state, "turn_delivery", None),
                project_store=project_store,
                announce_projects_changed=announce_projects_changed,
                session_owner=getattr(factory, "owner_of_session", None),
                sessions=app.state.omni_learning_sessions,
            )
            unregister.append(factory.register_tool_provider(work_tools))
        proactive_store = getattr(app.state, "omni_proactive_store", None)
        proactive_watches = getattr(app.state, "omni_proactive_watch_manager", None)
        proactive_discovery = getattr(app.state, "omni_proactive_discovery_engine", None)
        proactive_sink = getattr(app.state, "omni_proactive_notice_sink", None)
        if (
            proactive_store is not None
            and proactive_watches is not None
            and proactive_discovery is not None
            and proactive_sink is not None
        ):
            from omnigent.omni_agents.proactive_tools import OmniProactiveTools

            proactive_tools = OmniProactiveTools(
                store=proactive_store,
                discovery_engine=proactive_discovery,
                notice_sink=proactive_sink,
                watch_manager=proactive_watches,
                active_goal_titles=getattr(app.state, "omni_proactive_active_goal_titles", None),
                session_owner=getattr(factory, "owner_of_session", None),
                sessions=app.state.omni_learning_sessions,
            )
            unregister.append(factory.register_tool_provider(proactive_tools))
    runtime.auditor_passes.start()
    auditor_passes_module.install(runtime.auditor_passes)


async def stop_omni_learning(app: FastAPI) -> None:
    """Undo :func:`start_omni_learning`; safe to call when it never ran."""
    unregister = getattr(app.state, "omni_learning_unregister", None)
    wired: OmniLearningApp | None = getattr(app.state, "omni_learning", None)
    if unregister is None or wired is None:
        return
    app.state.omni_learning_unregister = None
    # Another app in this process may have installed its own loop since.
    if auditor_passes_module.installed() is wired.runtime.auditor_passes:
        auditor_passes_module.install(None)
    for stop in unregister:
        stop()
    await wired.runtime.auditor_passes.stop()
