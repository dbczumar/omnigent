"""Agent asks that wait on a commit sign-off read as the sign-off the app's buttons answer."""

from __future__ import annotations

import pytest

from omnigent.factory.asks import (
    COMMIT_SIGN_OFF_QUESTION,
    QUESTION,
    Ask,
    commit_sign_off_ask,
)
from omnigent.factory.signoffs import APPROVED_LABEL, OWNER_OK_LABEL
from omnigent.factory.ticket_store import EventActor, TicketEvent

SHA = "9fd0a9b5b990c0cc4fc3c70cf44edd88fb1347ad"


def _ask_event(question: str, *, agent: bool = True, reason: str = QUESTION) -> TicketEvent:
    actor = EventActor(session_id="s1") if agent else EventActor(user_id="person@example.com")
    return TicketEvent(
        workspace_id=1,
        project_id="p",
        ticket_id="t",
        id="e",
        position=1,
        kind="ask",
        actor=actor,
        payload={"reason": reason, "responders": ["owner@example.com"], "question": question},
        created_at=1,
        notification_state=0,
    )


@pytest.mark.parametrize(
    "question",
    [
        f"Could you approve it by setting `approved` = {SHA} on this task?",
        f"To let me merge, please add the label `approved` with the value {SHA[:12]}.",
        f"Could you set `approved` = {SHA} here?",
        f"Please give the commit {SHA} a sign-off.",
    ],
)
def test_an_agent_question_asking_for_the_commit_sign_off_reads_as_one(question: str) -> None:
    reason, text = commit_sign_off_ask(QUESTION, question, (), agent=True)
    assert reason == APPROVED_LABEL
    assert text == COMMIT_SIGN_OFF_QUESTION
    assert "`approved`" not in text and SHA not in text


def test_the_stored_event_reads_as_the_sign_off_with_no_label_or_sha_in_its_question() -> None:
    ask = Ask.from_event(_ask_event(f"Could you set `approved` = {SHA} here?"))
    assert ask.reason == APPROVED_LABEL
    assert ask.question == COMMIT_SIGN_OFF_QUESTION
    assert ask.view(owner="owner@example.com")["deciders"] == ["owner@example.com"]


@pytest.mark.parametrize(
    "question, agent, options",
    [
        ("Which wording should we use?", True, ()),
        ("Merge PR #12 at 9fd0a9b5", True, ()),
        ("Please merge this PR at 9fd0a9b5b990c0cc4fc3c70cf44edd88fb1347ad.", True, ()),
        (f"Approve it at {SHA}?", True, ("Yes", "No")),
        (f"Could you set `approved` = {SHA} here?", False, ()),
        (f"Could you set `owner-ok` = {SHA} here?", True, ()),
        ("defaced", True, ()),
    ],
)
def test_other_questions_keep_their_reason_and_text(
    question: str, agent: bool, options: tuple[str, ...]
) -> None:
    assert commit_sign_off_ask(QUESTION, question, options, agent=agent) == (
        QUESTION,
        question,
    )


def test_a_stored_sign_off_reason_is_left_as_it_is() -> None:
    reason, text = commit_sign_off_ask(OWNER_OK_LABEL, "owner-ok", (), agent=True)
    assert (reason, text) == (OWNER_OK_LABEL, "owner-ok")
