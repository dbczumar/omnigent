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

import logging
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, FastAPI

from omnigent.omni_agents.auditor import AuditActionRecord, AuditActionStore, RevertFn
from omnigent.omni_agents.auditor_passes import AuditorPasses, AuditorPassHost
from omnigent.omni_agents.auditor_routes import (
    AgentLevelFn,
    RevertResolver,
    create_omni_auditor_router,
)
from omnigent.omni_agents.guidance import LayerReader, OmniGuidanceProvider, SessionGuidanceTarget
from omnigent.omni_agents.learning_triggers import LearningLayer
from omnigent.omni_agents.learning_wiring import BuiltinSystemSkills
from omnigent.omni_agents.preferences import (
    OmniPreferencesInstructionsProvider,
    PreferenceContextSource,
    PreferenceReader,
)
from omnigent.omni_agents.skill_delivery import AgentSkillsProvider, SessionSkillResolver
from omnigent.omni_agents.skill_routes import SkillAccess, create_omni_skill_router
from omnigent.omni_agents.skill_tools import (
    OmniSkillTools,
    SharedSourceVerifier,
    SkillSessionContexts,
)

if TYPE_CHECKING:
    from omnigent.entities import Conversation
    from omnigent.omni_agents.memory import DocStore
    from omnigent.omni_agents.startup_text import GoalsContextProvider
    from omnigent.server.auth import AuthProvider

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


def build_layer_revert_dispatcher(
    *,
    revert_goal: RevertFn | None = None,
    revert_mandate: RevertFn | None = None,
    revert_skill: RevertFn | None = None,
    revert_memory: RevertFn | None = None,
    revert_preferences: RevertFn | None = None,
) -> RevertFn:
    """One :data:`RevertFn` that restores an edit in the layer it changed.

    :raises ValueError: from the returned function, for a layer with no handler here.
    """
    handlers: dict[LearningLayer, RevertFn | None] = {
        LearningLayer.GOAL: revert_goal,
        LearningLayer.MANDATE: revert_mandate,
        LearningLayer.SKILL: revert_skill,
        LearningLayer.SHARED_MEMORY: revert_memory,
        LearningLayer.PERSONAL_PREFERENCES: revert_preferences,
    }

    def revert(record: AuditActionRecord) -> None:
        handler = handlers.get(record.layer)
        if handler is None:
            raise ValueError(
                f"No revert handler for the {record.layer.value} layer; "
                f"self-edit {record.id} can't be restored"
            )
        handler(record)

    return revert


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


__all__ = [
    "SHARED_SOURCE_KINDS",
    "ArtifactExistsFn",
    "OmniLearningRuntime",
    "build_layer_revert_dispatcher",
    "build_omni_learning_runtime",
    "build_shared_source_verifier",
    "mount_omni_learning_routes",
]
