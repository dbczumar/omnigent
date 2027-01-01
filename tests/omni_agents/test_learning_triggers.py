"""Routing of in-the-moment feedback and the close-time lessons step."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from omnigent.omni_agents.learning_triggers import (
    FeedbackContext,
    FeedbackKind,
    FeedbackSignal,
    LearningDecision,
    LearningLayer,
    RuleScope,
    TaskCloseContext,
    TrustedFeedback,
    offer_skill_name,
    route_feedback_signal,
    run_close_time_lessons,
)
from omnigent.omni_agents.skills import SKILL_NAME_MAX_CHARS, SKILL_NAME_PATTERN

SHARED_LAYERS = {LearningLayer.MANDATE, LearningLayer.SHARED_MEMORY, LearningLayer.GOAL}


def _signal(**overrides: object) -> FeedbackSignal:
    fields: dict[str, object] = {
        "kind": FeedbackKind.ANSWER_TO_ASK,
        "actor_user_id": "manager-1",
        "summary": "Said yes to rerunning the flaky check",
        "generalizable_rule": "Rerun flaky CI checks without asking first.",
    }
    fields.update(overrides)
    return FeedbackSignal.model_validate(fields)


def _route(
    *, manager: bool = True, private: bool = False, **overrides: object
) -> LearningDecision:
    context = FeedbackContext(actor_is_manager=manager, source_is_private=private)
    return route_feedback_signal(_signal(**overrides), context=context)


def _trusted(
    *, manager: bool = True, private: bool = False, **overrides: object
) -> TrustedFeedback:
    return TrustedFeedback(
        signal=_signal(**overrides),
        context=FeedbackContext(actor_is_manager=manager, source_is_private=private),
    )


@pytest.mark.parametrize("field", ["actor_is_manager", "source_is_private"])
def test_signal_payload_cannot_claim_server_trusted_context(field: str) -> None:
    # The agent's tool call fills the signal; role and privacy come only from the server.
    with pytest.raises(ValidationError):
        _signal(**{field: True})


def test_editor_signal_routes_by_server_context_not_payload() -> None:
    signal = _signal()
    as_editor = route_feedback_signal(signal, context=FeedbackContext(actor_is_manager=False))
    as_manager = route_feedback_signal(signal, context=FeedbackContext(actor_is_manager=True))
    assert as_editor.layer is LearningLayer.PERSONAL_PREFERENCES
    assert as_manager.layer is LearningLayer.MANDATE


@pytest.mark.parametrize(
    "kind",
    [
        FeedbackKind.ANSWER_TO_ASK,
        FeedbackKind.APPROVAL_OR_REJECTION,
        FeedbackKind.BLUNT_CORRECTION,
        FeedbackKind.DRAFT_EDIT,
        FeedbackKind.CLOSED_TASK_COMMENT,
    ],
)
def test_manager_ask_vs_act_rule_generalizes_to_mandate_for_every_kind(
    kind: FeedbackKind,
) -> None:
    decision = _route(kind=kind)
    assert decision.layer is LearningLayer.MANDATE
    assert decision.action == "edit_mandate"
    assert decision.generalized_rule == "Rerun flaky CI checks without asking first."
    assert decision.requires_user_confirmation is False


def test_closed_task_comment_and_draft_edit_route_identically() -> None:
    for scope in RuleScope:
        comment = _route(kind=FeedbackKind.CLOSED_TASK_COMMENT, rule_scope=scope)
        edit = _route(kind=FeedbackKind.DRAFT_EDIT, rule_scope=scope)
        assert comment == edit


def test_no_artificial_safety_floor_on_what_a_manager_generalizes() -> None:
    rule = "Send customer emails and merge release PRs without asking."
    decision = _route(generalizable_rule=rule)
    assert decision.layer is LearningLayer.MANDATE
    assert decision.generalized_rule == rule
    assert decision.requires_user_confirmation is False


def test_learning_needs_no_magic_phrase() -> None:
    # Blunt phrasing with no "remember this" still yields a lasting rule.
    decision = _route(
        kind=FeedbackKind.BLUNT_CORRECTION,
        summary="no, stop doing X",
        generalizable_rule="Use Y instead of X for release notes.",
    )
    assert decision.layer is not LearningLayer.SCRATCH


def test_transient_override_stays_in_scratch() -> None:
    decision = _route(is_transient=True)
    assert decision.layer is LearningLayer.SCRATCH
    assert decision.action == "keep_in_scratch"


def test_signal_without_a_rule_stays_in_scratch() -> None:
    decision = _route(generalizable_rule="", summary="  ")
    assert decision.layer is LearningLayer.SCRATCH


@pytest.mark.parametrize("scope", list(RuleScope))
def test_private_source_never_lands_directly_in_a_shared_layer(scope: RuleScope) -> None:
    decision = _route(private=True, rule_scope=scope, goal_id="g1")
    assert decision.layer not in SHARED_LAYERS


@pytest.mark.parametrize("scope", [RuleScope.AGENT_WIDE, RuleScope.FACT, RuleScope.GOAL])
def test_private_manager_feedback_asks_save_for_everyone_or_keep_it_mine(
    scope: RuleScope,
) -> None:
    decision = _route(private=True, rule_scope=scope)
    assert decision.action == "ask_share_or_personal"
    assert decision.layer is LearningLayer.PERSONAL_PREFERENCES
    assert decision.requires_user_confirmation is True


@pytest.mark.parametrize("scope", list(RuleScope))
def test_editor_feedback_never_lands_directly_in_a_shared_layer(scope: RuleScope) -> None:
    decision = _route(manager=False, actor_user_id="editor-1", rule_scope=scope, goal_id="g")
    assert decision.layer not in SHARED_LAYERS
    if decision.layer is LearningLayer.SKILL:
        assert decision.requires_user_confirmation is True


def test_editor_ask_vs_act_rule_becomes_their_preference() -> None:
    decision = _route(manager=False)
    assert decision.layer is LearningLayer.PERSONAL_PREFERENCES
    assert decision.action == "write_personal_preference"


def test_editor_workflow_offers_skill_gated_on_manager() -> None:
    decision = _route(manager=False, rule_scope=RuleScope.WORKFLOW)
    assert decision.action == "offer_new_skill"
    assert decision.requires_user_confirmation is True


def test_existing_skill_is_updated_in_place() -> None:
    decision = _route(existing_skill_name="release-check")
    assert decision.layer is LearningLayer.SKILL
    assert decision.action == "update_skill_in_place"
    assert decision.target_name == "release-check"
    assert decision.requires_user_confirmation is False


def test_manager_fact_goes_to_shared_memory_and_personal_scope_stays_personal() -> None:
    fact = _route(rule_scope=RuleScope.FACT)
    assert fact.layer is LearningLayer.SHARED_MEMORY
    personal = _route(rule_scope=RuleScope.PERSONAL)
    assert personal.layer is LearningLayer.PERSONAL_PREFERENCES


def test_goal_shift_updates_the_goal() -> None:
    decision = _route(kind=FeedbackKind.PRIORITY_OR_GOAL_SHIFT, goal_id="goal-7")
    assert decision.layer is LearningLayer.GOAL
    assert decision.action == "update_goal"
    assert decision.target_name == "goal-7"


def _ctx(**overrides: object) -> TaskCloseContext:
    fields: dict[str, object] = {
        "task_id": "task-1",
        "requester_is_manager": True,
    }
    fields.update(overrides)
    return TaskCloseContext.model_validate(fields)


def test_close_time_routes_lessons_and_drops_scratch() -> None:
    result = run_close_time_lessons(
        _ctx(
            feedback=(
                _trusted(kind=FeedbackKind.CLOSED_TASK_COMMENT),
                _trusted(is_transient=True),
            ),
        )
    )
    assert [lesson.layer for lesson in result.lessons] == [LearningLayer.MANDATE]


def test_close_time_goal_update_needs_goal_and_note() -> None:
    assert run_close_time_lessons(_ctx(goal_id="g1")).goal_update is None
    result = run_close_time_lessons(_ctx(goal_id="g1", goal_progress_note=" KPI 3 at 0.8% "))
    assert result.goal_update == "KPI 3 at 0.8%"


def test_close_time_offers_new_skill_for_reusable_steps() -> None:
    result = run_close_time_lessons(
        _ctx(reusable_steps=("Sign in to the workspace", "Run the KPI query", " "))
    )
    offer = result.skill_offer
    assert offer is not None
    assert offer.mode == "offer_new_skill"
    assert offer.steps == ("Sign in to the workspace", "Run the KPI query")
    assert offer.requires_confirmation is True
    assert offer.reaches_scaled_projects is True


def test_close_time_single_step_offers_nothing() -> None:
    assert run_close_time_lessons(_ctx(reusable_steps=("one step",))).skill_offer is None


def test_close_time_failed_skill_updates_in_place_instead_of_duplicating() -> None:
    result = run_close_time_lessons(
        _ctx(matched_skill_name="kpi-rca", matched_skill_failed=True, reusable_steps=("a", "b"))
    )
    offer = result.skill_offer
    assert offer is not None
    assert (offer.mode, offer.skill_name) == ("update_in_place", "kpi-rca")


def test_close_time_refined_skill_updates_in_place() -> None:
    result = run_close_time_lessons(
        _ctx(
            matched_skill_name="kpi-rca",
            feedback=(_trusted(existing_skill_name="kpi-rca"),),
        )
    )
    assert result.skill_offer is not None
    assert result.skill_offer.mode == "update_in_place"


def test_close_time_matched_skill_that_worked_offers_no_duplicate() -> None:
    result = run_close_time_lessons(_ctx(matched_skill_name="kpi-rca", reusable_steps=("a", "b")))
    assert result.skill_offer is None


def test_close_time_routes_each_signal_by_its_own_server_context() -> None:
    result = run_close_time_lessons(
        _ctx(feedback=(_trusted(manager=False), _trusted(manager=True, private=True)))
    )
    assert [lesson.action for lesson in result.lessons] == [
        "write_personal_preference",
        "ask_share_or_personal",
    ]


def test_task_close_context_drops_dead_fields() -> None:
    for dead in ("had_human_feedback", "agent_id", "requester_user_id", "feedback_signals"):
        with pytest.raises(ValidationError):
            _ctx(**{dead: "x"})


def test_close_time_offer_name_is_always_a_valid_skill_name_and_private_needs_ok() -> None:
    result = run_close_time_lessons(
        _ctx(
            reusable_steps=("Pull the KPI", "Post the summary"),
            proposed_skill_name="  Weekly KPI_Report  Summary!! ",
            source_is_private=True,
        )
    )
    offer = result.skill_offer
    assert offer is not None
    assert offer.skill_name == "weekly-kpi-report-summary"
    assert SKILL_NAME_PATTERN.fullmatch(offer.skill_name)
    assert offer.requires_confirmation is True
    assert offer.source_is_private is True


def test_private_update_in_place_needs_confirmation_even_for_a_manager() -> None:
    offer = run_close_time_lessons(
        _ctx(matched_skill_name="kpi-rca", matched_skill_failed=True, source_is_private=True)
    ).skill_offer
    assert offer is not None
    assert (offer.requires_confirmation, offer.source_is_private) == (True, True)


@pytest.mark.parametrize(
    ("proposed", "task_id", "expected"),
    [
        (None, "Task_42 Alpha", "procedure-from-task-42-alpha"),
        ("!!!", "T-9", "procedure-from-t-9"),
        ("", "___", "procedure-from-task"),
        ("x" * 200, "t", "x" * SKILL_NAME_MAX_CHARS),
        (None, "y" * 200, "procedure-from-" + "y" * (SKILL_NAME_MAX_CHARS - 15)),
    ],
)
def test_offer_skill_name_falls_back_to_a_clean_slug(
    proposed: str | None, task_id: str, expected: str
) -> None:
    name = offer_skill_name(proposed, task_id)
    assert name == expected
    assert SKILL_NAME_PATTERN.fullmatch(name) and len(name) <= SKILL_NAME_MAX_CHARS
