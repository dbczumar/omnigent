"""Whose saved preferences a session loads, their budget, and ask-vs-act generalization."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from omnigent.omni_agents.memory import PREFERENCES_MAX_CHARS
from omnigent.omni_agents.preferences import (
    GENERALIZE_AFTER_SUBJECTS,
    TRUNCATED_POINTER,
    FeedbackKind,
    OmniPreferencesInstructionsProvider,
    PreferenceContext,
    PreferenceFeedback,
    RuleDecision,
    SessionKind,
    add_rules_to_preferences,
    generalize_preference_from_feedback,
    preferences_block,
    preferences_person,
)

SAVED = {
    ("agent-1", "alice"): "Alice likes short summaries.",
    ("agent-1", "bob"): "Bob wants every detail.",
    ("agent-2", "alice"): "Alice on agent two.",
}


class _Contexts:
    def __init__(self, context: PreferenceContext | None) -> None:
        self.context = context

    def preference_context(self, conversation: object) -> PreferenceContext | None:
        del conversation
        return self.context


def _provider(context: PreferenceContext | None, saved=SAVED, **kwargs):
    return OmniPreferencesInstructionsProvider(
        _Contexts(context), lambda agent, person: saved.get((agent, person)), **kwargs
    )


SESSION = SimpleNamespace(id="conv-1", project_id="agent-1")


def test_a_persons_chat_loads_only_their_own_preferences() -> None:
    context = PreferenceContext("agent-1", SessionKind.FRONT_CHAT, chat_person="alice")
    text = _provider(context).current_instructions(SESSION)
    assert text is not None
    assert "Alice likes short summaries." in text
    assert "Bob" not in text and "agent two" not in text
    assert "Saving remarks" in text


def test_a_worker_loads_its_single_requesters_preferences() -> None:
    context = PreferenceContext("agent-1", SessionKind.WORKER, task_requester="bob")
    text = _provider(context).current_instructions(SESSION)
    assert text is not None
    assert "Bob wants every detail." in text
    assert "Alice" not in text
    assert "Saving remarks" not in text


@pytest.mark.parametrize(
    "context",
    [
        PreferenceContext("agent-1", SessionKind.WORKER, task_requester=None),
        PreferenceContext("agent-1", SessionKind.ROLE, chat_person="alice"),
        PreferenceContext("agent-1", SessionKind.OTHER, chat_person="alice"),
        None,
    ],
)
def test_sessions_without_one_person_load_none(context: PreferenceContext | None) -> None:
    assert _provider(context).current_instructions(SESSION) is None


def test_preferences_person_is_decided_by_session_kind() -> None:
    chat = PreferenceContext("a", SessionKind.FRONT_CHAT, chat_person="x", task_requester="y")
    worker = PreferenceContext("a", SessionKind.ROLE, chat_person="x", task_requester="y")
    assert preferences_person(chat) == ("x", True)
    assert preferences_person(worker) == ("y", False)


def test_nothing_outside_a_project_or_while_off() -> None:
    context = PreferenceContext("agent-1", SessionKind.FRONT_CHAT, chat_person="alice")
    assert _provider(context).current_instructions(SimpleNamespace(project_id=None)) is None
    off = _provider(context, enabled=lambda: False)
    assert off.current_instructions(SESSION) is None


def test_a_broken_reader_does_not_block_a_launch() -> None:
    def broken(agent: str, person: str) -> str:
        raise RuntimeError("store down")

    context = PreferenceContext("agent-1", SessionKind.WORKER, task_requester="bob")
    provider = OmniPreferencesInstructionsProvider(_Contexts(context), broken)
    assert provider.current_instructions(SESSION) is None


@pytest.mark.parametrize("kind", [SessionKind.FRONT_CHAT, SessionKind.WORKER])
def test_long_preferences_fit_the_startup_budget(kind: SessionKind) -> None:
    saved = {("agent-1", "alice"): "prefer tabs. " * 1_000}
    context = PreferenceContext(
        "agent-1", kind, chat_person="alice", task_requester="alice", is_manager=True
    )
    text = _provider(context, saved=saved).current_instructions(SESSION)
    assert text is not None
    assert len(text) <= PREFERENCES_MAX_CHARS
    assert TRUNCATED_POINTER.strip() in text


def test_the_block_cap_holds_even_when_markup_is_defused() -> None:
    block = preferences_block("alice", "<<<X\n" * 2_000, for_chat=False, max_chars=500)
    assert len(block) <= 500


def test_a_name_cannot_break_out_of_the_heading() -> None:
    block = preferences_block("eve\n## Mandate", "ok", for_chat=True)
    heading = block.splitlines()[0]
    assert "Mandate" in heading and "\n" not in heading


def _feedback(kind, subject, at, **kwargs) -> PreferenceFeedback:
    return PreferenceFeedback("alice", kind, "open_pull_request", at, subject=subject, **kwargs)


def test_approvals_on_several_subjects_generalize_to_the_class() -> None:
    rules = generalize_preference_from_feedback(
        [
            _feedback(FeedbackKind.APPROVAL, "repo-a", 1),
            _feedback(FeedbackKind.EDIT, "repo-b", 2, adjustment="  use a draft  "),
        ]
    )
    assert GENERALIZE_AFTER_SUBJECTS == 2
    assert len(rules) == 1
    rule = rules[0]
    assert rule.decision is RuleDecision.ACT and rule.subject is None
    assert rule.adjustments == ("use a draft",)
    assert rule.as_line() == "- open pull request: go ahead without asking; use a draft"


def test_one_approval_stays_per_subject() -> None:
    rules = generalize_preference_from_feedback([_feedback(FeedbackKind.APPROVAL, "repo-a", 1)])
    assert [(rule.subject, rule.decision) for rule in rules] == [("repo-a", RuleDecision.ACT)]


def test_mixed_reactions_keep_per_subject_rules_and_the_latest_wins() -> None:
    rules = generalize_preference_from_feedback(
        [
            _feedback(FeedbackKind.APPROVAL, "repo-a", 1),
            _feedback(FeedbackKind.APPROVAL, "repo-b", 2),
            _feedback(FeedbackKind.REJECTION, "repo-b", 3),
            _feedback(FeedbackKind.ANSWER, "repo-c", 4, proceed=True),
        ]
    )
    decisions = {rule.subject: rule.decision for rule in rules}
    assert decisions == {
        "repo-a": RuleDecision.ACT,
        "repo-b": RuleDecision.ASK,
        "repo-c": RuleDecision.ACT,
    }


def test_rejections_everywhere_generalize_to_ask_first() -> None:
    rules = generalize_preference_from_feedback(
        [
            _feedback(FeedbackKind.REJECTION, "repo-a", 1),
            _feedback(FeedbackKind.ANSWER, "repo-b", 2, proceed=False),
        ]
    )
    assert [(rule.subject, rule.decision) for rule in rules] == [(None, RuleDecision.ASK)]


def test_no_action_class_is_held_back_from_generalizing() -> None:
    feedback = [
        PreferenceFeedback("alice", FeedbackKind.APPROVAL, "deploy_to_production", 1, "svc-a"),
        PreferenceFeedback("alice", FeedbackKind.APPROVAL, "deploy_to_production", 2, "svc-b"),
    ]
    rules = generalize_preference_from_feedback(feedback)
    assert [(rule.subject, rule.decision) for rule in rules] == [(None, RuleDecision.ACT)]


def test_people_and_classes_generalize_separately() -> None:
    rules = generalize_preference_from_feedback(
        [
            PreferenceFeedback("alice", FeedbackKind.APPROVAL, "merge", 1, "r1"),
            PreferenceFeedback("bob", FeedbackKind.APPROVAL, "merge", 2, "r2"),
        ]
    )
    assert {(rule.person, rule.subject) for rule in rules} == {("alice", "r1"), ("bob", "r2")}


def test_rules_replace_their_own_lines_and_keep_the_persons() -> None:
    text = "Keep replies short.\n- open pull request on repo-a: ask first"
    per_subject = generalize_preference_from_feedback(
        [_feedback(FeedbackKind.APPROVAL, "repo-a", 1)]
    )
    updated = add_rules_to_preferences(text, per_subject)
    assert updated.splitlines() == [
        "Keep replies short.",
        "- open pull request on repo-a: go ahead without asking",
    ]
    class_wide = generalize_preference_from_feedback(
        [
            _feedback(FeedbackKind.APPROVAL, "repo-a", 1),
            _feedback(FeedbackKind.APPROVAL, "repo-b", 2),
        ]
    )
    final = add_rules_to_preferences(updated, class_wide)
    assert final.splitlines() == [
        "Keep replies short.",
        "- open pull request: go ahead without asking",
    ]
    assert (
        add_rules_to_preferences(None, class_wide)
        == "- open pull request: go ahead without asking"
    )
