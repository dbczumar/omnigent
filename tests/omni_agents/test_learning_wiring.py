"""Integration tests for Omni Agents v2 learning wiring, beta kinds, and end-to-end flows."""

from __future__ import annotations

from types import SimpleNamespace

from omnigent.factory.beta.kinds import DOC_KINDS, check_doc_kinds
from omnigent.omni_agents.auditor import InMemoryAuditActionStore
from omnigent.omni_agents.guidance import GuidanceAudience
from omnigent.omni_agents.learning_triggers import (
    FeedbackKind,
    FeedbackSignal,
    LearningLayer,
    TaskCloseContext,
    route_feedback_signal,
    run_close_time_lessons,
)
from omnigent.omni_agents.learning_wiring import (
    BuiltinSystemSkills,
    assemble_agent_startup_text,
)
from omnigent.omni_agents.mandate_edits import (
    MandateEdit,
    MandateHistory,
    edit_mandate,
    is_blocked_by_undo,
    undo_mandate_edit,
)
from omnigent.omni_agents.skill_delivery import (
    AgentSkillsProvider,
    SessionSkillPlan,
    SessionSkillTarget,
)
from omnigent.omni_agents.skills import AgentSkill
from omnigent.omni_agents.startup_text import (
    ALWAYS_LOADED_GUIDANCE_MAX_CHARS,
    ActiveGoal,
    StartupLayer,
    measure_startup_text,
)
from tests.omni_agents.test_memory_isolation import FakeDocs


def test_learning_beta_doc_kinds_are_registered_and_valid() -> None:
    check_doc_kinds(DOC_KINDS)
    for kind_name in ("agent_skill", "agent_skill_save", "standing_approval", "audit_action"):
        assert kind_name in DOC_KINDS
    assert DOC_KINDS["agent_skill"].key.matches("kpi-triage")
    assert DOC_KINDS["agent_skill_save"].key.matches("a" * 32)
    assert DOC_KINDS["standing_approval"].key.matches(f"{'a' * 32}:{'b' * 32}")
    assert DOC_KINDS["audit_action"].key.matches(f"action:{'c' * 32}")
    assert DOC_KINDS["audit_action"].key.matches(f"blocked:{'d' * 64}")


def test_builtin_system_skills_deliver_to_agent_chat() -> None:
    docs = FakeDocs()
    sys_skills = BuiltinSystemSkills()
    assert "omni-learning" in sys_skills.names()
    assert sys_skills.skill("omni-learning") is not None

    class _Resolver:
        def skill_plan(self, conversation: object) -> SessionSkillPlan:
            del conversation
            return SessionSkillPlan(target=SessionSkillTarget.AGENT_CHAT, home_agent_id="agent-1")

    provider = AgentSkillsProvider(_Resolver(), docs, system=sys_skills)
    wire = provider.current_agent_skills(SimpleNamespace(project_id="agent-1"))  # type: ignore[arg-type]
    assert wire is not None
    names = {item["name"] for item in wire}
    assert {"omni-learning", "omni-tasks", "omni-work-habits", "omni-automations"} <= names


def test_assembled_five_layer_startup_text_obeys_order_and_budget() -> None:
    text = assemble_agent_startup_text(
        audience=GuidanceAudience.FRONT_CHAT,
        active_goals=[
            ActiveGoal(
                goal_id="g1",
                title="Keep mid-session errors under 1%",
                success_criteria="Track error rate daily and open fixes.",
            )
        ],
        mandate="## Standing Rules\n- Investigate read-only before asking.\n",
        skills=[
            AgentSkill(
                name="triage-errors",
                description="Check dashboard metrics and isolate top error signatures.",
                files={"SKILL.md": "---\nname: triage-errors\ndescription: x\n---\nbody\n"},
                updated_at=1,
                updated_by="manager@example.com",
            )
        ],
        memory_index="- /project/resources/dashboards: Primary reliability links",
        person="manager@example.com",
        preferences_text="- Keep updates under three bullets.",
    )
    report = measure_startup_text(text, enforce=True)
    assert report.guidance_chars <= ALWAYS_LOADED_GUIDANCE_MAX_CHARS
    assert report.order == (
        StartupLayer.IDENTITY_AND_HARD_RULES,
        StartupLayer.ACTIVE_GOALS,
        StartupLayer.AGENT_MANDATE,
        StartupLayer.SKILL_INDEX,
        StartupLayer.MEMORY_AND_PREFERENCES,
    )


def test_end_to_end_feedback_to_mandate_edit_undo_and_auditor_auto_revert() -> None:
    decision = route_feedback_signal(
        FeedbackSignal(
            kind=FeedbackKind.BLUNT_CORRECTION,
            actor_user_id="manager@example.com",
            actor_is_manager=True,
            source_is_private=False,
            summary="Stop asking before merging approved green PRs",
            generalizable_rule="Merge approved PRs once CI is green without asking again.",
        )
    )
    assert decision.layer is LearningLayer.MANDATE
    assert not decision.requires_user_confirmation

    history = MandateHistory(mandate="## Autonomy\n- Ask before merging PRs.\n")
    edit = MandateEdit(
        operation="replace_bullet",
        section="Autonomy",
        bullet="Ask before merging PRs.",
        text=decision.generalized_rule,
    )
    rev = edit_mandate(
        history,
        edit,
        actor="auditor",
        reason="Generalized from manager feedback",
    )
    assert "without asking again" in history.mandate

    undo_mandate_edit(history, rev.revision_id, actor="manager@example.com")
    assert "Ask before merging PRs." in history.mandate
    assert is_blocked_by_undo(history, edit)

    close_result = run_close_time_lessons(
        TaskCloseContext(
            task_id="task-42",
            agent_id="agent-1",
            requester_user_id="manager@example.com",
            requester_is_manager=True,
            had_human_feedback=True,
            reusable_steps=["Query dashboard", "Isolate top signature", "Open fix PR"],
            proposed_skill_name="error-triage",
            proposed_skill_description="Triage dashboard errors and open fix PRs.",
            goal_id="g1",
            goal_progress_note="Error rate dropped from 2.4% to 0.7%",
        )
    )
    assert close_result.skill_offer is not None
    assert close_result.skill_offer.mode == "offer_new_skill"
    assert close_result.goal_update is not None

    audit_store = InMemoryAuditActionStore()
    action = audit_store.record_action(
        agent_id="agent-1",
        layer=LearningLayer.SKILL,
        target_id="error-triage",
        summary="Tightened step 2",
        before_snapshot="v1",
        after_snapshot="v2",
        edit_fingerprint="fp-error-triage-step2",
    )
    restored: list[str] = []
    after_verify = audit_store.verify_action(
        "agent-1",
        action.id,
        improved=False,
        revert_fn=lambda rec: restored.append(rec.before_snapshot),
        evidence="Next run regressed",
    )
    assert after_verify.status.value == "reverted"
    assert restored == ["v1"]
