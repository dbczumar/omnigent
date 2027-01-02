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
import unicodedata
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, FastAPI

from omnigent.errors import ErrorCode, OmnigentError
from omnigent.omni_agents.auditor import AuditActionRecord, AuditActionStore, RevertFn
from omnigent.omni_agents.auditor_passes import AuditorPasses, AuditorPassHost
from omnigent.omni_agents.auditor_routes import (
    AgentLevelFn,
    RevertCheck,
    RevertResolver,
    create_omni_auditor_router,
)
from omnigent.omni_agents.delete_confirmations import ConfirmationStore
from omnigent.omni_agents.guidance import (
    LayerReader,
    OmniGuidanceProvider,
    SessionGuidanceTarget,
)
from omnigent.omni_agents.learning_triggers import LearningLayer
from omnigent.omni_agents.learning_wiring import BuiltinSystemSkills
from omnigent.omni_agents.memory import SHARED_ROOT, preferences_path
from omnigent.omni_agents.preferences import (
    OmniPreferencesInstructionsProvider,
    PreferenceContextSource,
    PreferenceReader,
)
from omnigent.omni_agents.skill_delivery import (
    AgentSkillsProvider,
    SessionSkillResolver,
)
from omnigent.omni_agents.skill_routes import SkillAccess, create_omni_skill_router
from omnigent.omni_agents.skill_tools import (
    OmniSkillsIndexProvider,
    OmniSkillTools,
    SharedSourceVerifier,
    SkillSessionContexts,
)
from omnigent.omni_agents.skills import (
    SKILL_FILE,
    AgentSkill,
    SkillChange,
    delete_skill,
    read_skill,
    write_skill,
)
from omnigent.omni_agents.text_patterns import CONTROL_CHARS_PATTERN
from omnigent.stores.memory_store import ACTOR_TYPE_USER, MemoryActor

if TYPE_CHECKING:
    from omnigent.entities import Conversation
    from omnigent.omni_agents.learning_app_mount import (
        FactoryAgentAccess,
        LazyBetaStoreProxy,
        OmniLearningApp,
        build_artifact_exists_fn,
        mount_omni_learning_app,
        start_omni_learning,
        stop_omni_learning,
    )
    from omnigent.omni_agents.memory import DocStore
    from omnigent.omni_agents.startup_text import GoalsContextProvider
    from omnigent.server.auth import AuthProvider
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
    if CONTROL_CHARS_PATTERN.search(ref) or "\\" in ref or ref.startswith(("/", "~")):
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
    skills_index_provider: OmniSkillsIndexProvider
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
    delete_confirmations: Callable[[], ConfirmationStore | None] | None = None,
) -> OmniLearningRuntime:
    """Build the runtime from the server's stores; every part shares the built-in skills.

    :param passes_options: Extra keyword arguments for :class:`AuditorPasses`.
    :param delete_confirmations: Where held skill deletions are listed under Needs you.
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
        skills_index_provider=OmniSkillsIndexProvider(
            skill_resolver, docs, system=system, enabled=enabled
        ),
        preferences_provider=OmniPreferencesInstructionsProvider(
            preference_contexts, preference_reader, enabled=enabled
        ),
        skills_provider=AgentSkillsProvider(skill_resolver, docs, system=system, enabled=enabled),
        skill_tools=OmniSkillTools(
            skill_contexts,
            docs,
            system=system,
            verify_shared_source=build_shared_source_verifier(artifact_exists_fn),
            confirmations=delete_confirmations,
        ),
        auditor_passes=AuditorPasses(pass_host, **dict(passes_options or {})),
    )


#: Beta document kind of a project's shared memory entry; its key is the path's digest.
_SHARED_MEMORY_KIND = "memory"
_SHARED_MEMORY_VERSION = 1
#: Factory's project memory limits, restated so this module loads no beta code.
SHARED_MEMORY_PATH_MAX_BYTES = 512
SHARED_MEMORY_TEXT_MAX_BYTES = 16 * 1024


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


_LIVE_APP_SYMBOLS = frozenset(
    {
        "FactoryAgentAccess",
        "LazyBetaStoreProxy",
        "OmniLearningApp",
        "build_artifact_exists_fn",
        "mount_omni_learning_app",
        "start_omni_learning",
        "stop_omni_learning",
    }
)


def __getattr__(name: str) -> Any:
    """Serve the live-app symbols from :mod:`learning_app_mount`, which imports this module."""
    if name in _LIVE_APP_SYMBOLS:
        from omnigent.omni_agents import learning_app_mount

        return getattr(learning_app_mount, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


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
