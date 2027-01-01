"""Where an Omni Agent's lessons go: in the moment, and when a task closes.

Both triggers take typed signals that the agent records with a structured tool call,
so routing never depends on how a person phrased a correction. Each lesson lands in
the narrowest of four layers (Goals, Mandate, Skills, Memory and Preferences), or
stays in the task's scratch when it was a one-off.

Audience isolation is decided here, in code: text from a private source, and
anything an Editor teaches, never goes straight into the agent's shared mandate or
shared memory.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

#: The fewest concrete steps that make a finished procedure worth offering as a skill.
SKILL_OFFER_MIN_STEPS = 2
#: The longest rule or step text a lesson keeps.
LESSON_TEXT_MAX_CHARS = 1_000


class FeedbackKind(StrEnum):
    """What a person did that taught the agent something."""

    ANSWER_TO_ASK = "answer_to_ask"
    BLUNT_CORRECTION = "blunt_correction"
    CLOSED_TASK_COMMENT = "closed_task_comment"
    DRAFT_EDIT = "draft_edit"
    APPROVAL_OR_REJECTION = "approval_or_rejection"
    PRIORITY_OR_GOAL_SHIFT = "priority_or_goal_shift"


class LearningLayer(StrEnum):
    """Where a lesson is kept, from most durable and shared to most transient."""

    GOAL = "goal"
    MANDATE = "mandate"
    SKILL = "skill"
    SHARED_MEMORY = "shared_memory"
    PERSONAL_PREFERENCES = "personal_preferences"
    SCRATCH = "scratch"


class RuleScope(StrEnum):
    """Who or what a generalized rule is about, as the agent classified it.

    ``AGENT_WIDE`` covers ask-vs-act and other standing behavior for everyone;
    ``PERSONAL`` one person's style or choices; ``WORKFLOW`` how a recurring
    procedure runs; ``FACT`` a durable fact; ``GOAL`` an outcome or priority.
    """

    AGENT_WIDE = "agent_wide"
    PERSONAL = "personal"
    WORKFLOW = "workflow"
    FACT = "fact"
    GOAL = "goal"


LearningAction = Literal[
    "update_goal",
    "edit_mandate",
    "update_skill_in_place",
    "offer_new_skill",
    "write_shared_memory",
    "ask_share_or_personal",
    "write_personal_preference",
    "keep_in_scratch",
]


class FeedbackSignal(BaseModel):
    """One piece of teaching, however it was phrased.

    :param generalizable_rule: The rule the agent drew from the feedback, stated so it
        covers similar cases and not only this one; empty when nothing generalizes.
    :param rule_scope: Who the rule is about; ``None`` lets the router infer it.
    """

    model_config = ConfigDict(frozen=True)

    kind: FeedbackKind
    actor_user_id: str
    actor_is_manager: bool
    source_is_private: bool = False
    is_transient: bool = False
    summary: str = ""
    generalizable_rule: str = ""
    existing_skill_name: str | None = None
    task_id: str | None = None
    goal_id: str | None = None
    rule_scope: RuleScope | None = None


class LearningDecision(BaseModel):
    """Where one lesson goes, and whether a person confirms it first."""

    model_config = ConfigDict(frozen=True)

    layer: LearningLayer
    action: LearningAction
    generalized_rule: str
    requires_user_confirmation: bool
    reason: str
    target_name: str | None = None


def _clean(text: str) -> str:
    return " ".join(text.split())[:LESSON_TEXT_MAX_CHARS]


def _scope(signal: FeedbackSignal) -> RuleScope:
    if signal.rule_scope is not None:
        return signal.rule_scope
    if signal.kind is FeedbackKind.PRIORITY_OR_GOAL_SHIFT:
        return RuleScope.GOAL
    if signal.existing_skill_name:
        return RuleScope.WORKFLOW
    # Answers, approvals, rejections, edits and corrections default to a standing
    # ask-vs-act rule, which is how the agent stops asking variations of one question.
    return RuleScope.AGENT_WIDE


def _decision(
    layer: LearningLayer,
    action: LearningAction,
    rule: str,
    reason: str,
    *,
    confirm: bool = False,
    target: str | None = None,
) -> LearningDecision:
    return LearningDecision(
        layer=layer,
        action=action,
        generalized_rule=rule,
        requires_user_confirmation=confirm,
        reason=reason,
        target_name=target,
    )


def _ask_share_or_personal(rule: str, what: str) -> LearningDecision:
    # Held as the person's own until they choose [Save for everyone].
    return _decision(
        LearningLayer.PERSONAL_PREFERENCES,
        "ask_share_or_personal",
        rule,
        f"{what} came from a private source; ask [Save for everyone] or [Keep it mine].",
        confirm=True,
    )


def route_feedback_signal(signal: FeedbackSignal) -> LearningDecision:
    """The narrowest layer for *signal*'s lesson.

    Every kind of feedback is a first-class teaching signal: a comment on a closed task
    routes exactly like a draft edit or a correction in chat. Generalization has no
    built-in floor: a Manager may teach the agent to act without asking on anything.
    """
    rule = _clean(signal.generalizable_rule) or _clean(signal.summary)
    if signal.is_transient:
        return _decision(
            LearningLayer.SCRATCH, "keep_in_scratch", rule, "A one-off for this task only."
        )
    if not rule:
        return _decision(
            LearningLayer.SCRATCH, "keep_in_scratch", "", "Nothing in it generalizes."
        )
    scope = _scope(signal)
    manager = signal.actor_is_manager
    private = signal.source_is_private

    if scope is RuleScope.GOAL:
        # Without a goal id, ``update_goal`` adds the outcome as a new goal.
        if not manager:
            return _decision(
                LearningLayer.PERSONAL_PREFERENCES,
                "write_personal_preference",
                rule,
                "Managers own the agent's goals; kept as this person's priority.",
            )
        if private:
            return _ask_share_or_personal(rule, "The goal change")
        return _decision(
            LearningLayer.GOAL,
            "update_goal",
            rule,
            "A Manager shifted a goal's priority or criteria.",
            target=signal.goal_id,
        )

    if scope is RuleScope.WORKFLOW:
        shared_ok = manager and not private
        if signal.existing_skill_name:
            return _decision(
                LearningLayer.SKILL,
                "update_skill_in_place",
                rule,
                "Refine the skill that covers this workflow instead of adding a near-copy.",
                confirm=not shared_ok,
                target=signal.existing_skill_name,
            )
        return _decision(
            LearningLayer.SKILL,
            "offer_new_skill",
            rule,
            "A reusable procedure: offer it on the skill save card"
            + ("." if manager else "; a Manager approves saving it."),
            confirm=True,
        )

    if scope is RuleScope.PERSONAL or not manager:
        return _decision(
            LearningLayer.PERSONAL_PREFERENCES,
            "write_personal_preference",
            rule,
            "About this person, or taught by an Editor: kept in their own preferences.",
        )

    if private:
        return _ask_share_or_personal(
            rule, "The fact" if scope is RuleScope.FACT else "The standing rule"
        )
    if scope is RuleScope.FACT:
        return _decision(
            LearningLayer.SHARED_MEMORY,
            "write_shared_memory",
            rule,
            "A durable fact a Manager shared in the open.",
        )
    return _decision(
        LearningLayer.MANDATE,
        "edit_mandate",
        rule,
        "A Manager's standing ask-vs-act rule for everyone: replace the bullet it "
        "contradicts instead of adding one.",
    )


class TaskCloseContext(BaseModel):
    """What a finished task leaves for its close-time lessons step."""

    model_config = ConfigDict(frozen=True)

    task_id: str
    agent_id: str
    requester_user_id: str
    requester_is_manager: bool
    had_human_feedback: bool = False
    feedback_signals: tuple[FeedbackSignal, ...] = ()
    reusable_steps: tuple[str, ...] = ()
    matched_skill_name: str | None = None
    matched_skill_failed: bool = False
    goal_id: str | None = None
    goal_progress_note: str | None = None
    source_is_private: bool = False
    proposed_skill_name: str | None = None
    proposed_skill_description: str = ""


class ProactiveSkillOffer(BaseModel):
    """A skill save card the agent shows without being asked.

    A saved skill is the agent's, so it reaches every worker and every project the
    agent scales up into.
    """

    model_config = ConfigDict(frozen=True)

    mode: Literal["update_in_place", "offer_new_skill"]
    skill_name: str
    description: str
    steps: tuple[str, ...]
    source_task_id: str
    requires_confirmation: bool
    reaches_scaled_projects: bool = True


class CloseTimeReviewResult(BaseModel):
    """The lessons, goal progress and skill offer a closed task produced."""

    model_config = ConfigDict(frozen=True)

    lessons: list[LearningDecision] = Field(default_factory=list)
    goal_update: str | None = None
    skill_offer: ProactiveSkillOffer | None = None


def _steps(ctx: TaskCloseContext) -> tuple[str, ...]:
    return tuple(step for step in (_clean(raw) for raw in ctx.reusable_steps) if step)


def _skill_offer(
    ctx: TaskCloseContext, lessons: list[LearningDecision]
) -> ProactiveSkillOffer | None:
    steps = _steps(ctx)
    matched = ctx.matched_skill_name
    if matched:
        refined = any(
            lesson.action == "update_skill_in_place" and lesson.target_name == matched
            for lesson in lessons
        )
        if not (ctx.matched_skill_failed or refined):
            # The skill already covers this and worked: offering another is a duplicate.
            return None
        return ProactiveSkillOffer(
            mode="update_in_place",
            skill_name=matched,
            description=_clean(ctx.proposed_skill_description)
            or "Refined from what this task learned.",
            steps=steps,
            source_task_id=ctx.task_id,
            requires_confirmation=not ctx.requester_is_manager or ctx.source_is_private,
        )
    if len(steps) < SKILL_OFFER_MIN_STEPS:
        return None
    name = _clean(ctx.proposed_skill_name or "") or f"procedure-from-{ctx.task_id}"
    return ProactiveSkillOffer(
        mode="offer_new_skill",
        skill_name=name,
        description=_clean(ctx.proposed_skill_description) or "A procedure that worked.",
        steps=steps,
        source_task_id=ctx.task_id,
        requires_confirmation=True,
    )


def run_close_time_lessons(ctx: TaskCloseContext) -> CloseTimeReviewResult:
    """Review a closed task: route its missed lessons, note goal progress, offer a skill.

    Signals that stay in scratch are not lessons and are dropped. A task whose matched
    skill caused a miss or was refined updates that skill in place; otherwise a
    procedure of at least :data:`SKILL_OFFER_MIN_STEPS` steps is offered as a new skill.
    """
    lessons = [
        decision
        for decision in (route_feedback_signal(signal) for signal in ctx.feedback_signals)
        if decision.layer is not LearningLayer.SCRATCH
    ]
    note = _clean(ctx.goal_progress_note or "")
    goal_update = note if ctx.goal_id and note else None
    return CloseTimeReviewResult(
        lessons=lessons, goal_update=goal_update, skill_offer=_skill_offer(ctx, lessons)
    )


__all__ = [
    "SKILL_OFFER_MIN_STEPS",
    "CloseTimeReviewResult",
    "FeedbackKind",
    "FeedbackSignal",
    "LearningAction",
    "LearningDecision",
    "LearningLayer",
    "ProactiveSkillOffer",
    "RuleScope",
    "TaskCloseContext",
    "route_feedback_signal",
    "run_close_time_lessons",
]
