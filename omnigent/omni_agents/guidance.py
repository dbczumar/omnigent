"""The always-loaded guidance an Omni Agent's sessions start with.

This text is the identity layer of the startup text
(:class:`~omnigent.omni_agents.startup_text.StartupLayer`): who the agent is, its voice,
the few rules no layer below may relax, and when to load each system skill. Procedures
live in the skills (``system_skills/*/SKILL.md``), never here, and anything code
enforces is left out. A CI test holds every string here, with any guidance it is
combined with, to :data:`ALWAYS_LOADED_GUIDANCE_MAX_CHARS`.

:class:`OmniGuidanceProvider` is a session-instructions provider (see
:mod:`omnigent.server.session_instructions`) that assembles the guidance with the
session's other layers in their fixed order.
"""

from __future__ import annotations

import enum
import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from omnigent.omni_agents.guidance_fragments import (
    autonomy,
    core,
    learning,
    proactive,
    structuring,
    ux_boundaries,
)
from omnigent.omni_agents.startup_text import (
    ALWAYS_LOADED_GUIDANCE_MAX_CHARS,
    GoalsContextProvider,
    StartupContext,
    assemble_startup_text,
    measure_startup_text,
    render_active_goals,
)

if TYPE_CHECKING:
    from omnigent.entities import Conversation

logger = logging.getLogger(__name__)

__all__ = [
    "ALWAYS_LOADED_GUIDANCE_MAX_CHARS",
    "NEW_AGENT_GUIDANCE",
    "OMNI_GUIDANCE",
    "WORKER_OMNI_GUIDANCE",
    "GuidanceAudience",
    "OmniGuidanceProvider",
    "SessionGuidanceTarget",
    "guidance_for",
]


def _join_nonempty(*parts: str, sep: str = "\n") -> str:
    return sep.join(part for part in parts if part)


#: For a person's chat with the agent, and the agent's own automation runs.
OMNI_GUIDANCE = (
    _join_nonempty(
        core.FRONT_IDENTITY_AND_VOICE,
        _join_nonempty(
            "### Hard rules",
            core.FRONT_CORE_RULES,
            ux_boundaries.FRONT_UX_BOUNDARY_RULES,
            learning.FRONT_LEARNING_RULES,
            structuring.FRONT_STRUCTURING_RULES,
            proactive.FRONT_PROACTIVE_RULES,
            autonomy.FRONT_AUTONOMY_RULES,
        ),
        _join_nonempty(
            core.FRONT_SKILLS_INTRO,
            structuring.FRONT_STRUCTURING_SKILL,
            learning.FRONT_LEARNING_SKILL,
            proactive.FRONT_PROACTIVE_SKILL,
            autonomy.FRONT_AUTONOMY_SKILL,
        ),
        sep="\n\n",
    )
    + "\n"
)

#: For an ephemeral worker running one task, and role sessions on the agent's work.
WORKER_OMNI_GUIDANCE = (
    _join_nonempty(
        core.WORKER_IDENTITY,
        _join_nonempty(
            "### How you work",
            core.WORKER_SCOPE_RULE,
            autonomy.WORKER_AUTONOMY_RULES,
            core.WORKER_CORE_RULES,
            ux_boundaries.WORKER_UX_BOUNDARY_RULES,
        ),
        learning.WORKER_BEFORE_CLOSE,
        _join_nonempty(
            core.WORKER_SKILLS_INTRO,
            autonomy.WORKER_AUTONOMY_SKILL,
            learning.WORKER_LEARNING_SKILL,
            structuring.WORKER_STRUCTURING_SKILL,
            proactive.WORKER_PROACTIVE_SKILL,
        ),
        sep="\n\n",
    )
    + "\n"
)

#: Added to :data:`OMNI_GUIDANCE` while the agent still has its placeholder name.
NEW_AGENT_GUIDANCE = core.NEW_AGENT_GUIDANCE


class GuidanceAudience(enum.Enum):
    """Which guidance a session gets."""

    #: A person's chat with the agent, or one of its automation runs.
    FRONT_CHAT = "front_chat"
    #: An ephemeral worker or role session doing one task.
    WORKER = "worker"


def guidance_for(audience: GuidanceAudience, *, new_agent: bool = False) -> str:
    """The identity layer's text for *audience*.

    *new_agent* adds :data:`NEW_AGENT_GUIDANCE` to a front chat's guidance; workers
    never name the agent.
    """
    if audience is GuidanceAudience.WORKER:
        return WORKER_OMNI_GUIDANCE
    if new_agent:
        return f"{OMNI_GUIDANCE}\n{NEW_AGENT_GUIDANCE}"
    return OMNI_GUIDANCE


@dataclass(frozen=True)
class SessionGuidanceTarget:
    """What the provider needs to know about one session."""

    audience: GuidanceAudience
    agent_id: str
    #: Who the session works for, whose personal goals and preferences apply.
    person: str | None = None
    new_agent: bool = False


#: The session's layers after identity and goals: mandate, skill index, memory and
#: preferences. Only the identity and goals fields of what it returns are ignored.
LayerReader = Callable[["Conversation", SessionGuidanceTarget], StartupContext]


class OmniGuidanceProvider:
    """Omni's startup text for an Omni Agent's sessions, layers in their fixed order.

    :param target_for: The session's audience and agent, or ``None`` for a session
        that isn't an Omni Agent's; it decides whether the provider has anything to say.
    :param goals: Where the active-goals layer comes from; without it, none is shown.
    :param layers: The mandate, skill index and memory layers; without it, only
        identity and goals are emitted and the other providers add theirs.
    """

    #: claude-sdk sessions get the same text as native ones.
    for_sdk_harnesses = True

    def __init__(
        self,
        target_for: Callable[[Conversation], SessionGuidanceTarget | None],
        *,
        goals: GoalsContextProvider | None = None,
        layers: LayerReader | None = None,
    ) -> None:
        self._target_for = target_for
        self._goals = goals
        self._layers = layers

    def startup_context(
        self, conversation: Conversation, target: SessionGuidanceTarget
    ) -> StartupContext:
        rest = self._layers(conversation, target) if self._layers else StartupContext()
        goals = (
            render_active_goals(self._goals.active_goals(target.agent_id, person=target.person))
            if self._goals
            else None
        )
        return StartupContext(
            identity_and_hard_rules=guidance_for(target.audience, new_agent=target.new_agent),
            active_goals=goals,
            agent_mandate=rest.agent_mandate,
            skill_index=rest.skill_index,
            memory_and_preferences=rest.memory_and_preferences,
        )

    def current_instructions(self, conversation: Conversation) -> str | None:
        target = self._target_for(conversation)
        if target is None:
            return None
        ctx = self.startup_context(conversation, target)
        # The guidance is a package constant, so an overrun is a build bug the CI gate
        # catches; checking it here keeps a bad build from launching sessions with it.
        # Only the identity layer is enforced: the others hold people's text, which must
        # never be able to stop a session from starting.
        measure_startup_text(
            assemble_startup_text(
                StartupContext(identity_and_hard_rules=ctx.identity_and_hard_rules)
            ),
            enforce=True,
        )
        text = assemble_startup_text(ctx)
        report = measure_startup_text(text)
        if not report.order_ok:
            # Assembly fences and demotes every layer body, so this is a bug there;
            # log it rather than fail the session.
            logger.error("Startup text for agent %s: %s", target.agent_id, report.problems)
        return text
