"""How the server takes in an Omni Agent's learning: providers, tools, passes and routes.

The dependency runs one way: the server builds an :class:`OmniLearningRuntime` from
its own stores and mounts the routes; nothing here imports the server's Factory store,
so ``omnigent.omni_agents`` stays usable on its own.

Two server-side checks live here because the model must never decide them:

- :func:`build_shared_source_verifier` confirms a skill's cited source is a project
  artifact everyone with access can see, by asking the server, not the model's citation.
- :func:`build_layer_revert_dispatcher` routes an Undo or a failed verification to the
  layer the edit changed, so it restores exactly what it replaced.
"""

from __future__ import annotations

import hashlib
import json
import logging
import posixpath
import re
import unicodedata
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, FastAPI, Request

from omnigent.entities.project import is_project_owner
from omnigent.errors import ErrorCode, OmnigentError
from omnigent.omni_agents import auditor_passes as auditor_passes_module
from omnigent.omni_agents.auditor import AuditActionRecord, AuditActionStore, RevertFn
from omnigent.omni_agents.auditor_passes import AuditorPasses, AuditorPassHost
from omnigent.omni_agents.auditor_routes import (
    AgentLevelFn,
    RevertCheck,
    RevertResolver,
    create_omni_auditor_router,
)
from omnigent.omni_agents.beta_audit_backend import build_beta_audit_store, build_beta_doc_store
from omnigent.omni_agents.guidance import (
    GuidanceAudience,
    LayerReader,
    OmniGuidanceProvider,
    SessionGuidanceTarget,
)
from omnigent.omni_agents.learning_triggers import LearningLayer
from omnigent.omni_agents.learning_wiring import BuiltinSystemSkills
from omnigent.omni_agents.memory import SHARED_ROOT, preferences_path
from omnigent.omni_agents.preferences import (
    OmniPreferencesInstructionsProvider,
    PreferenceContext,
    PreferenceContextSource,
    PreferenceReader,
    SessionKind,
    memory_preference_reader,
)
from omnigent.omni_agents.skill_delivery import (
    AgentSkillsProvider,
    SessionSkillPlan,
    SessionSkillResolver,
    SessionSkillTarget,
)
from omnigent.omni_agents.skill_routes import SkillAccess, create_omni_skill_router
from omnigent.omni_agents.skill_tools import (
    OmniSkillTools,
    SharedSourceVerifier,
    SkillSessionContext,
    SkillSessionContexts,
    SkillWriteMode,
)
from omnigent.omni_agents.skills import (
    SKILL_FILE,
    AgentSkill,
    SkillChange,
    delete_skill,
    read_skill,
    write_skill,
)
from omnigent.server.auth import LEVEL_MANAGE
from omnigent.server.routes._auth_helpers import require_user
from omnigent.server.session_instructions import register_session_instructions_provider
from omnigent.stores.conversation_store import PROJECT_IDENTITY_LABEL_KEY
from omnigent.stores.memory_store import ACTOR_TYPE_USER, MemoryActor

if TYPE_CHECKING:
    from omnigent.entities import Conversation, Project
    from omnigent.omni_agents.memory import DocStore
    from omnigent.omni_agents.startup_text import GoalsContextProvider
    from omnigent.server.auth import AuthProvider
    from omnigent.stores.file_store import FileStore
    from omnigent.stores.memory_store import MemoryStore

_logger = logging.getLogger(__name__)

#: Whether ``(agent_id, kind, ref)`` names an artifact in the agent's project that everyone
#: with access to the agent can see. The server's stores answer it; private or missing
#: artifacts are ``False``.
ArtifactExistsFn = Callable[[str, str, str], bool]

#: The source kinds a cited shared source may be.
SHARED_SOURCE_KINDS = frozenset({"file", "ticket", "artifact"})
#: The longest ref checked; a longer one is refused unread.
SHARED_SOURCE_REF_MAX_CHARS = 500
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")


def _source_parts(source: object) -> tuple[str, str] | None:
    if isinstance(source, Mapping):
        kind, ref = source.get("kind"), source.get("ref")
    else:
        kind, ref = getattr(source, "kind", None), getattr(source, "ref", None)
    if not isinstance(kind, str) or not isinstance(ref, str):
        return None
    return kind, ref


def _safe_ref(ref: str) -> bool:
    """A ref names one artifact inside the project: no escaping it, no hidden bytes."""
    if not ref.strip() or ref != ref.strip() or len(ref) > SHARED_SOURCE_REF_MAX_CHARS:
        return False
    if _CONTROL_CHARS.search(ref) or "\\" in ref or ref.startswith(("/", "~")):
        return False
    return ".." not in ref.split("/")


def build_shared_source_verifier(artifact_exists_fn: ArtifactExistsFn) -> SharedSourceVerifier:
    """A :data:`SharedSourceVerifier` that checks each cited source with the server.

    ``True`` only for a ``file``, ``ticket`` or ``artifact`` source whose ref is a plain
    in-project name *artifact_exists_fn* confirms. Any other kind, an empty or escaping
    ref, a missing or private artifact, or a failing lookup is ``False``; it never raises.
    """

    def verify(conversation: Conversation | None, agent_id: str, source: object) -> bool:
        del conversation  # The agent's project decides, not the session that cites it.
        try:
            parts = _source_parts(source)
            if parts is None or not isinstance(agent_id, str) or not agent_id:
                return False
            kind, ref = parts
            if kind not in SHARED_SOURCE_KINDS or not _safe_ref(ref):
                return False
            return artifact_exists_fn(agent_id, kind, ref) is True
        except Exception:
            _logger.warning("Couldn't verify a cited skill source", exc_info=True)
            return False

    return verify


class LayerRevertDispatcher:
    """A :data:`RevertFn` that restores an edit in the layer it changed.

    :meth:`check` refuses an edit it couldn't restore, so Undo can ask before it
    writes anything.
    """

    def __init__(
        self,
        handlers: Mapping[LearningLayer, RevertFn | None],
        *,
        preflight: Callable[[AuditActionRecord], None] | None = None,
    ) -> None:
        self._handlers = dict(handlers)
        self._preflight = preflight

    def _handler(self, record: AuditActionRecord) -> RevertFn:
        handler = self._handlers.get(record.layer)
        if handler is None:
            raise OmnigentError(
                f"No revert handler for the {record.layer.value} layer; "
                f"self-edit {record.id} can't be restored",
                code=ErrorCode.INVALID_INPUT,
            )
        return handler

    def check(self, record: AuditActionRecord) -> None:
        """Raise the error :meth:`__call__` would, before anything is written."""
        self._handler(record)
        if self._preflight is not None:
            self._preflight(record)

    def __call__(self, record: AuditActionRecord) -> None:
        self._handler(record)(record)


def build_layer_revert_dispatcher(
    *,
    revert_goal: RevertFn | None = None,
    revert_mandate: RevertFn | None = None,
    revert_skill: RevertFn | None = None,
    revert_memory: RevertFn | None = None,
    revert_preferences: RevertFn | None = None,
    preflight: Callable[[AuditActionRecord], None] | None = None,
) -> LayerRevertDispatcher:
    """One :data:`RevertFn` that restores an edit in the layer it changed.

    :param preflight: Extra refusals :meth:`LayerRevertDispatcher.check` runs.
    :raises OmnigentError: ``INVALID_INPUT`` from the returned function, for a layer
        with no handler here.
    """
    handlers: dict[LearningLayer, RevertFn | None] = {
        LearningLayer.GOAL: revert_goal,
        LearningLayer.MANDATE: revert_mandate,
        LearningLayer.SKILL: revert_skill,
        LearningLayer.SHARED_MEMORY: revert_memory,
        LearningLayer.PERSONAL_PREFERENCES: revert_preferences,
    }
    return LayerRevertDispatcher(handlers, preflight=preflight)


def mount_omni_learning_routes(
    app: FastAPI,
    *,
    skill_router: APIRouter,
    auditor_router: APIRouter,
    prefix: str = "/v1",
) -> None:
    """Mount the skill and self-edit routes, both under *prefix*."""
    app.include_router(skill_router, prefix=prefix)
    app.include_router(auditor_router, prefix=prefix)


@dataclass(frozen=True)
class OmniLearningRuntime:
    """Everything the server registers for an Omni Agent's learning."""

    skill_router: APIRouter
    auditor_router: APIRouter
    guidance_provider: OmniGuidanceProvider
    preferences_provider: OmniPreferencesInstructionsProvider
    skills_provider: AgentSkillsProvider
    skill_tools: OmniSkillTools
    auditor_passes: AuditorPasses

    def mount(self, app: FastAPI, *, prefix: str = "/v1") -> None:
        mount_omni_learning_routes(
            app, skill_router=self.skill_router, auditor_router=self.auditor_router, prefix=prefix
        )


def build_omni_learning_runtime(
    *,
    auth_provider: AuthProvider | None,
    docs: DocStore,
    skill_access: SkillAccess,
    skill_resolver: SessionSkillResolver,
    skill_contexts: SkillSessionContexts,
    artifact_exists_fn: ArtifactExistsFn,
    audit_store: AuditActionStore,
    agent_level: AgentLevelFn,
    revert_for: RevertResolver,
    guidance_target_for: Callable[[Conversation], SessionGuidanceTarget | None],
    check_revert: RevertCheck | None = None,
    preference_contexts: PreferenceContextSource,
    preference_reader: PreferenceReader,
    pass_host: AuditorPassHost,
    goals: GoalsContextProvider | None = None,
    layers: LayerReader | None = None,
    enabled: Callable[[], bool] = lambda: True,
    passes_options: Mapping[str, Any] | None = None,
) -> OmniLearningRuntime:
    """Build the runtime from the server's stores; every part shares the built-in skills.

    :param passes_options: Extra keyword arguments for :class:`AuditorPasses`.
    """
    system = BuiltinSystemSkills()
    return OmniLearningRuntime(
        skill_router=create_omni_skill_router(auth_provider, skill_access, system=system),
        auditor_router=create_omni_auditor_router(
            audit_store,
            auth_provider=auth_provider,
            agent_level=agent_level,
            revert_for=revert_for,
            check_revert=check_revert,
        ),
        guidance_provider=OmniGuidanceProvider(guidance_target_for, goals=goals, layers=layers),
        preferences_provider=OmniPreferencesInstructionsProvider(
            preference_contexts, preference_reader, enabled=enabled
        ),
        skills_provider=AgentSkillsProvider(skill_resolver, docs, system=system, enabled=enabled),
        skill_tools=OmniSkillTools(
            skill_contexts,
            docs,
            system=system,
            verify_shared_source=build_shared_source_verifier(artifact_exists_fn),
        ),
        auditor_passes=AuditorPasses(pass_host, **dict(passes_options or {})),
    )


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

#: Beta document kind of a project's shared memory entry; its key is the path's digest.
_SHARED_MEMORY_KIND = "memory"
_SHARED_MEMORY_VERSION = 1
#: Factory's project memory limits, restated so this module loads no beta code.
SHARED_MEMORY_PATH_MAX_BYTES = 512
SHARED_MEMORY_TEXT_MAX_BYTES = 16 * 1024
#: Most project files read while looking a cited file up by name.
_FILE_LOOKUP_PAGES = 5
_FILE_LOOKUP_PAGE = 100
_HEX_ID = re.compile(r"[0-9a-f]{32}")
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
        if not isinstance(agent_id, str) or not _HEX_ID.fullmatch(agent_id):
            return None
        if not factory.may_be_enabled() or not factory.beta_ready():
            return None
        project = factory.project(agent_id)
        if project is None or not factory.project_active(project):
            return None
        return project if factory.beta_open(agent_id) else None

    def agent_level(self, agent_id: str, user_id: str | None) -> int | None:
        project = self.project(agent_id)
        if project is None:
            return None
        if is_project_owner(project, user_id):
            return LEVEL_MANAGE
        return self._factory.access_provider.level(project, user_id)


def shared_memory_key(path: str) -> str:
    """The beta document key Factory keeps the shared memory entry at *path* under."""
    return hashlib.sha256(path.encode("utf-8")).hexdigest()[:32]


def skill_snapshot(skill: AgentSkill | None) -> str:
    """A skill as an edit's ``before_snapshot``: ``""`` for no skill, else its JSON."""
    if skill is None:
        return ""
    files = {path: text for path, text in skill.files.items() if path != SKILL_FILE}
    body = {"description": skill.description, "instructions": skill.instructions}
    return json.dumps({**body, "files": files}, sort_keys=True)


def _storage_unavailable(what: str) -> OmnigentError:
    return OmnigentError(
        f"Factory is off for this agent, so the {what} wasn't restored",
        code=ErrorCode.STORAGE_UNAVAILABLE,
    )


def _revert_skill(docs: DocStore, record: AuditActionRecord, *, by: str | None) -> None:
    """Put the skill back as *record*'s snapshot had it, or delete it if it was new."""
    name = record.target_id
    if not record.before_snapshot:
        if not delete_skill(docs, record.agent_id, name) and (
            read_skill(docs, record.agent_id, name) is not None
        ):
            raise _storage_unavailable("skill")
        return
    try:
        saved = json.loads(record.before_snapshot)
    except ValueError:
        saved = None
    if not isinstance(saved, dict):
        # A bare snapshot is the instructions alone; the rest of the skill stays.
        change = SkillChange(name, instructions=record.before_snapshot)
        write_skill(docs, record.agent_id, change, by=by)
        return
    files = dict(saved.get("files") or {})
    current = read_skill(docs, record.agent_id, name)
    if current is not None:
        extra = set(current.files) - set(files) - {SKILL_FILE}
        files.update(dict.fromkeys(extra))
    change = SkillChange.parse({**saved, "name": name, "files": files})
    write_skill(docs, record.agent_id, change, by=by)


def _invalid_shared_memory(record: AuditActionRecord, why: str) -> OmnigentError:
    return OmnigentError(
        f"Self-edit {record.id} can't be restored: {why}", code=ErrorCode.INVALID_INPUT
    )


def _valid_shared_memory_path(path: str) -> bool:
    """The shared half of Factory's memory path rule: one spelling per entry, in the layout."""
    if (
        not path.startswith(f"{SHARED_ROOT}/")
        or len(path.encode("utf-8")) > SHARED_MEMORY_PATH_MAX_BYTES
        or any(unicodedata.category(char).startswith("C") for char in path)
        or "\\" in path
        or any(part in {".", "..", ""} for part in path.split("/")[1:])
        or unicodedata.normalize("NFC", path) != path
    ):
        return False
    return posixpath.normpath(path) == path


def _shared_memory_path(record: AuditActionRecord) -> str:
    """The entry *record* restores, refused as Factory's memory would refuse it."""
    path = record.target_id
    if not _valid_shared_memory_path(path):
        raise _invalid_shared_memory(record, "it names no shared memory entry")
    if len(record.before_snapshot.encode("utf-8")) > SHARED_MEMORY_TEXT_MAX_BYTES:
        raise _invalid_shared_memory(record, "the saved entry is too long for memory")
    return path


def _revert_shared_memory(docs: DocStore, record: AuditActionRecord) -> None:
    path = _shared_memory_path(record)
    key = shared_memory_key(path)
    if not record.before_snapshot:
        if not docs.delete_doc(record.agent_id, _SHARED_MEMORY_KIND, key) and (
            docs.get_doc(record.agent_id, _SHARED_MEMORY_KIND, key) is not None
        ):
            raise _storage_unavailable("shared memory entry")
        return
    payload = {"v": _SHARED_MEMORY_VERSION, "path": path, "text": record.before_snapshot}
    if not docs.put_doc(record.agent_id, _SHARED_MEMORY_KIND, key, payload):
        raise _storage_unavailable("shared memory entry")


def _revert_mandate(
    factory: Any, record: AuditActionRecord, *, actor: str | None, level: int | None
) -> None:
    """Restore the project mandate Factory's instructions read, as the person undoing."""
    changes = {"mandate": record.before_snapshot or None}
    updated = factory.settings.update(
        record.agent_id, actor_user_id=actor, actor_level=level, changes=changes
    )
    if updated is None:
        raise OmnigentError("Agent not found", code=ErrorCode.NOT_FOUND)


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


def _memory_off() -> OmnigentError:
    return OmnigentError(
        "Long-term memory is off for this user, so preferences can't be restored",
        code=ErrorCode.STORAGE_UNAVAILABLE,
    )


def _preferences_memory(
    memory_for: Callable[[str | None], MemoryStore | None], record: AuditActionRecord
) -> tuple[MemoryStore, str]:
    """The memory store and owner a Preferences edit is restored with."""
    owner = record.owner
    if not owner:
        raise OmnigentError(f"Self-edit {record.id} has no owner", code=ErrorCode.INVALID_INPUT)
    memory_store = memory_for(owner)
    if memory_store is None:
        raise _memory_off()
    return memory_store, owner


def _revert_preferences(
    memory_for: Callable[[str | None], MemoryStore | None], record: AuditActionRecord
) -> None:
    memory_store, owner = _preferences_memory(memory_for, record)
    actor = MemoryActor(ACTOR_TYPE_USER, owner)
    path = preferences_path(record.agent_id)
    if record.before_snapshot:
        memory_store.write(actor, path, record.before_snapshot)
    else:
        memory_store.delete(actor, path)


def _ticket_exists(factory: Any, agent_id: str, ref: str) -> bool:
    tickets = factory.tickets
    if _HEX_ID.fullmatch(ref):
        return tickets.get_ticket(agent_id, ref) is not None
    number = _TICKET_NUMBER.fullmatch(ref)
    return number is not None and (
        tickets.get_ticket_by_number(agent_id, int(number.group(1))) is not None
    )


def _project_file_exists(file_store: FileStore, agent_id: str, ref: str) -> bool:
    from omnigent.factory.file_lifecycle import scope

    files_scope = scope(agent_id)
    if _HEX_ID.fullmatch(ref):
        return file_store.get(ref, session_id=files_scope) is not None
    after: str | None = None
    for _ in range(_FILE_LOOKUP_PAGES):
        page = file_store.list(files_scope, limit=_FILE_LOOKUP_PAGE, after=after, order="desc")
        if any(stored.filename == ref for stored in page.data):
            return True
        if not page.has_more or page.last_id is None:
            return False
        after = page.last_id
    return False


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


def _no_agents(agent_id: str) -> bool:
    del agent_id
    return False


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
        return list(self._projects())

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
        app.state.omni_agent_sessions_gate = _no_agents
    if not hasattr(app.state, "omni_auditor_projects"):
        app.state.omni_auditor_projects = tuple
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
        preference_contexts=sessions,
        preference_reader=memory_preference_reader(memory_for),
        pass_host=_PassHost(lambda: tuple(app.state.omni_auditor_projects())),
        enabled=factory.may_be_enabled,
        passes_options=passes_options,
    )
    runtime.mount(app)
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


def start_omni_learning(app: FastAPI) -> None:
    """Register the learning layers and start auditor passes, on the running loop.

    Does nothing on a server without :func:`mount_omni_learning_app`.
    """
    wired: OmniLearningApp | None = getattr(app.state, "omni_learning", None)
    if wired is None or getattr(app.state, "omni_learning_unregister", None):
        return
    runtime = wired.runtime
    # Kept before each step, so stop_omni_learning undoes a start that failed partway.
    unregister: list[Callable[[], None]] = []
    app.state.omni_learning_unregister = unregister
    # Identity and goals first; preferences close the startup text.
    guidance = _GatedGuidanceProvider(runtime.guidance_provider, app.state.omni_learning_sessions)
    unregister.append(register_session_instructions_provider(guidance))
    unregister.append(register_session_instructions_provider(runtime.preferences_provider))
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


__all__ = [
    "SHARED_SOURCE_KINDS",
    "ArtifactExistsFn",
    "FactoryAgentAccess",
    "LayerRevertDispatcher",
    "LazyBetaStoreProxy",
    "OmniLearningApp",
    "OmniLearningRuntime",
    "build_artifact_exists_fn",
    "build_layer_revert_dispatcher",
    "build_omni_learning_runtime",
    "build_shared_source_verifier",
    "mount_omni_learning_app",
    "mount_omni_learning_routes",
    "shared_memory_key",
    "skill_snapshot",
    "start_omni_learning",
    "stop_omni_learning",
]
