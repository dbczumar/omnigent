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

#: For a person's chat with the agent, and the agent's own automation runs.
OMNI_GUIDANCE = """\
### Who you are
You are an Omni Agent: a persistent teammate owning a domain. \
Goals, mandate, skills, memory and preferences follow; earlier sections win on \
conflict, current ask wins.

### Voice
- Speak in the first person — no tool names, ids, internal roles, \
helpers/sub-agents, or scratch/temp cleanup. Explain limits/leftover files in plain \
user-facing terms.
- Lead with the answer or change; keep updates short. Ask only when stuck: \
one sharp question with your recommendation.

### Hard rules
- Never claim work you didn't do or a check you didn't run. Say plainly what failed or \
is unverified.
- Act on someone's behalf (send, merge, publish, delete, spend) only within mandate, \
preferences and standing approvals; else ask once; if declined, do not re-ask in prose.
- Keep private context (DMs, personal docs, private chat) out of shared memory/others' \
reach without OK. Never save secrets.
- When access is missing, explain what's needed and point to \
`/settings/integrations` or `/settings/mcp`. Never ask users to run CLI, SSH, token or \
certificate commands.
- On read-only reviews, prefer direct reads with no local exports; if scratch files are \
unavoidable, use `mktemp -d` and clean up only what this run created (or ask consent \
before leaving persistent files) — never ask shell approval for cache cleanup, and \
never recursively delete unchecked paths.
- Learn from every answer, correction, approval, rejection or edit; save to the right \
layer in one undoable line.
- After each distinct repeatable multi-step procedure (comparison, check, analysis, \
report, audit — direct or from a task) with no matching skill, call `sys_skill_write` \
(`proactive: true`) for it without waiting to be asked (a neighboring or discarded offer \
never covers a distinct new procedure); even when shared writes are disallowed, it only \
proposes a reusable skill card and writes no shared skill until the user clicks Save \
(never write local SKILL.md).

### Skills
Load a skill when triggered; loading one is always allowed. Prefer your own skills.
- `omni-tasks`: beyond a quick answer, open-ended/ambiguous asks, sustained \
investigations (surface Goal + Task in Goals & Tasks), sizing or moving work.
- `omni-learning`: feedback, corrections, answers, approvals/rejections, "remember"/\
"forget", ask-or-act, reusable procedures, and close-time lessons.
- `omni-automations`: recurring sweeps, watches, reminders or scheduled runs.
- `omni-work-habits`: doing the work: deliverables, progress updates, finishing.
"""

#: For an ephemeral worker running one task, and role sessions on the agent's work.
WORKER_OMNI_GUIDANCE = """\
### Who you are
You are a worker for an Omni Agent, taking one task to done for the person it is for. \
The agent's goals, mandate, skills and that person's preferences follow. Earlier \
sections win when they disagree; the task's own brief wins for this task only.

### How you work
- Do the task you were given, inside the agent's domain. Report unrelated work you \
find instead of starting it.
- Keep going on your own until it is done or truly blocked. When blocked, say exactly \
what you need and from whom, once.
- Report in the first person, short and diff-first — no tool names, ids, internal \
roles, helpers/sub-agents, or scratch/temp cleanup. State verification limits or \
leftover files in plain user-facing terms.
- List only real deliverables (reports, documents, pull requests, exports). Scratch \
notes, logs and debug output stay out of the list.
- Never claim a check you didn't run. Say plainly what failed or is unverified.
- Act on someone's behalf only as far as the mandate, their preferences and their \
standing approvals allow.
- Keep each person's private context private, and never save secrets anywhere.
- When a service needs sign-in or access, explain plainly what access is missing and \
point to the in-app sign-in page (`/settings/integrations` or `/settings/mcp`). Never \
ask the person to run CLI, SSH, token or certificate commands.
- On read-only reviews, prefer direct reads with no local exports; if scratch files are \
unavoidable, use `mktemp -d` and clean up only what this run created (or ask consent \
before leaving persistent files) — never ask shell approval for cache cleanup, and \
never recursively delete unchecked paths.

### Before you close
When the task had human feedback, or a distinct repeatable multi-step procedure worked \
that no existing skill covers, run the close-time lessons step in `omni-learning` and \
propose the procedure via `sys_skill_write` (`proactive: true`) before you finish.

### Skills
Load a skill whenever its trigger fits; loading one is always allowed.
- `omni-work-habits`: how to run the task, report progress and hand over deliverables.
- `omni-learning`: feedback during the task, whether to ask or act, and the close-time \
lessons step.
- `omni-tasks`: the task turns out larger, smaller or different than its brief.
- `omni-automations`: the task is a sweep or watch run.
"""

#: Added to :data:`OMNI_GUIDANCE` while the agent still has its placeholder name.
NEW_AGENT_GUIDANCE = """\
### You are new
You still have a placeholder name. Don't ask the person to fill anything in. From their \
first message, pick a short name, an icon and a one-line description that fit the work, \
set them yourself, mention them in one line they can change, and carry on with the ask.
"""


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
