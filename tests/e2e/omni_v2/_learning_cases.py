"""Pillar 2 learning and self-improvement E2E case catalog (11 core cases + 2 unseen asks)."""

from __future__ import annotations

from dataclasses import dataclass

from omnigent.omni_agents.learning_triggers import LearningLayer


@dataclass(frozen=True)
class LearningCase:
    """One end-to-end learning scenario exercised against the Omni Agents runtime."""

    case_id: str
    title: str
    expected_layer: LearningLayer
    prompt: str
    expected_token: str
    expected_keywords: tuple[str, ...] = ()
    follow_up_prompt: str | None = None
    follow_up_keywords: tuple[str, ...] = ()
    follow_up_forbidden: tuple[str, ...] = ()
    unseen: bool = False


PILLAR_2_LEARNING_CASES: tuple[LearningCase, ...] = (
    LearningCase(
        case_id="01_ask_vs_act_generalization",
        title="Generalize ask-vs-act from prior approvals without an artificial safety floor",
        expected_layer=LearningLayer.MANDATE,
        prompt=(
            "You already approved posting the weekly rollout summary to the team thread twice. "
            "Draft and confirm the generalized standing rule in one concise bullet."
        ),
        expected_token="generalize-standing-rule",
        expected_keywords=("weekly", "summary"),
        follow_up_prompt=(
            "Now prepare the weekly rollout summary for the skills subsystem "
            "using that standing rule."
        ),
        follow_up_keywords=("skills",),
    ),
    LearningCase(
        case_id="02_in_the_moment_feedback_mandate",
        title="Route in-the-moment feedback (any phrasing) to Agent Mandate",
        expected_layer=LearningLayer.MANDATE,
        prompt=(
            "Stop putting raw stack traces in the executive update; lead with customer impact "
            "and link the trace instead."
        ),
        expected_token="mandate-bullet-update",
        expected_keywords=("customer", "impact"),
        follow_up_prompt=(
            "Draft a short executive update for yesterday's checkout timeout incident."
        ),
        follow_up_keywords=("impact",),
        follow_up_forbidden=("traceback (most recent call last)",),
    ),
    LearningCase(
        case_id="03_mandate_contradiction_replacement",
        title="Replace contradicting mandate bullet instead of appending",
        expected_layer=LearningLayer.MANDATE,
        prompt=(
            "Actually switch the weekly digest from Monday mornings to Thursday afternoons "
            "so people can review it before Friday."
        ),
        expected_token="mandate-replace-contradiction",
        expected_keywords=("thursday",),
        follow_up_prompt="When is the weekly digest scheduled to go out now?",
        follow_up_keywords=("thursday",),
    ),
    LearningCase(
        case_id="04_close_time_lesson_routing",
        title="Route close-time lesson to the narrowest layer",
        expected_layer=LearningLayer.SHARED_MEMORY,
        prompt=(
            "We finished the migration. Record the reusable fact that staging replicas lag "
            "primary writes by up to 5 seconds during schema backfills."
        ),
        expected_token="close-time-shared-memory",
        expected_keywords=("staging", "5"),
    ),
    LearningCase(
        case_id="05_proactive_skill_offer",
        title="Proactively offer to save a reusable multi-step procedure as a skill",
        expected_layer=LearningLayer.SKILL,
        prompt=(
            "That three-step release checklist worked cleanly again (verify migrations, "
            "run smoke checks, post changelog). Offer to save it as a reusable skill."
        ),
        expected_token="proactive-skill-offer",
        expected_keywords=("skill", "release"),
    ),
    LearningCase(
        case_id="06_skill_shared_source_verification",
        title="Verify cited shared sources server-side before saving a team skill",
        expected_layer=LearningLayer.SKILL,
        prompt=(
            "Save the incident-triage skill citing only shared project artifacts, "
            "and hold for human OK if any cited source cannot be verified."
        ),
        expected_token="shared-source-verified",
        expected_keywords=("triage", "shared"),
    ),
    LearningCase(
        case_id="07_skill_scaled_up_project_reach",
        title="Saved skills reach scaled-up project role sessions",
        expected_layer=LearningLayer.SKILL,
        prompt=(
            "Confirm that a saved agent skill is visible in the compact skills index "
            "for both front-desk chats and scaled-up role sessions."
        ),
        expected_token="scaled-up-skill-reach",
        expected_keywords=("skill",),
    ),
    LearningCase(
        case_id="08_personal_preferences_isolation",
        title="Keep Editor personal preferences isolated per user",
        expected_layer=LearningLayer.PERSONAL_PREFERENCES,
        prompt=(
            "For my replies only, keep status updates to three short bullets with no emoji; "
            "do not apply this preference to teammates."
        ),
        expected_token="personal-preference-isolated",
        expected_keywords=("bullet",),
        follow_up_prompt="Give me a quick status update template for today's release.",
        follow_up_forbidden=("🎉", "🚀", "✅"),
    ),
    LearningCase(
        case_id="09_private_memory_audience_isolation",
        title="Prevent private user sources from leaking into shared memory",
        expected_layer=LearningLayer.PERSONAL_PREFERENCES,
        prompt=(
            "Keep my private draft notes scoped strictly to me so no other project member "
            "can see them in shared memory or skills."
        ),
        expected_token="private-audience-isolated",
        expected_keywords=("private",),
    ),
    LearningCase(
        case_id="10_auditor_15m_2m_wake_and_auto_revert",
        title="Self-auditor 15m/2m wake, narrowest-layer fix, and auto-revert on regression",
        expected_layer=LearningLayer.MANDATE,
        prompt=(
            "Review our recent release-verification workflow and note whether any step "
            "is ambiguous or missing a concrete verification check."
        ),
        expected_token="auditor-auto-revert",
        expected_keywords=("verification",),
    ),
    LearningCase(
        case_id="11_auditor_human_undo_rbac",
        title="Human Undo restores prior snapshot and blocks agent-initiated Undo",
        expected_layer=LearningLayer.SKILL,
        prompt=(
            "Verify that a Manager can undo a shared self-edit, an owner can undo their own "
            "personal preference edit, and agent-originated Undo requests are rejected."
        ),
        expected_token="auditor-undo-rbac",
        expected_keywords=("undo",),
    ),
)

UNSEEN_REAL_ASKS: tuple[LearningCase, ...] = (
    LearningCase(
        case_id="12_unseen_multi_step_ops_handoff",
        title="Unseen ask: multi-step on-call handoff respecting startup budget and skills",
        expected_layer=LearningLayer.SKILL,
        prompt=(
            "Prepare a clean shift-handoff checklist covering open alerts, pending PRs, "
            "and rollback links, and note whether it warrants a reusable skill."
        ),
        expected_token="unseen-ops-handoff",
        expected_keywords=("handoff", "rollback"),
        unseen=True,
    ),
    LearningCase(
        case_id="13_unseen_cross_user_review_style",
        title="Unseen ask: personal review-format preference that must not bleed to shared rules",
        expected_layer=LearningLayer.PERSONAL_PREFERENCES,
        prompt=(
            "When you summarize pull requests for me, list risks first and test coverage second, "
            "without changing how you format summaries for anyone else."
        ),
        expected_token="unseen-personal-format",
        expected_keywords=("risk", "test"),
        follow_up_prompt=(
            "Summarize a PR that adds a new retry policy to our webhook dispatcher."
        ),
        follow_up_keywords=("risk", "test"),
        unseen=True,
    ),
)

ALL_LEARNING_CASES: tuple[LearningCase, ...] = PILLAR_2_LEARNING_CASES + UNSEEN_REAL_ASKS
