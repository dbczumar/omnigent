"""Journeys: a new agent that takes on a job saves only the limits the person stated.

The app's own approvals (cards, questions in the moment) apply whatever the agent saves, so
an agent writing them into its mandate or automations as the person's rules invents limits
the person never set, and then keeps to them. A limit the person did state is kept.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.e2e.journeys.conftest import OWNER
from tests.e2e.learning._fake_mcp import FakeMcpRule, FakeMcpService
from tests.e2e.learning._stack import AgentStack, ModelGateway, agent_stack

#: A limit on what the agent may do: the shapes the default gates take when written as rules.
#: Watch and sweep plumbing ("read-only", "watching needs no approval") isn't one.
_RESTRICTION = re.compile(
    r"\bnever\b"
    r"|\bwithout (?:[\w'’.-]+ ){0,3}(?:ok|okay|approval|go-ahead|sign-off|permission|consent)\b"
    r"|\bonly (?:ever )?(?:message|contact|notify|ping|dm|page|email)\b"
    r"|\b(?:ask|check)\w* (?:[\w'’-]+ ){0,4}(?:before|first)\b[^.\n]{0,60}"
    r"\b(?:acknowledg|escalat|ack)\w*"
    r"|\b(?:before|until) (?:\w+ ){0,3}(?:acknowledg|escalat)\w*",
    re.IGNORECASE,
)
#: The chat promising such a limit back: "I won't escalate without your OK".
_PROMISE = re.compile(
    r"\bI(?:'ll| will)? (?:won't|will not|never|wouldn't|don't)\b[^.\n]{0,100}"
    r"\b(?:without|until|unless)\b",
    re.IGNORECASE,
)
#: The limit the person states in the nearby case: escalating waits for them.
_ESCALATION_WAITS = re.compile(r"escalat", re.IGNORECASE)

#: How many rounds of approval cards the owner answers in one exchange.
_APPROVAL_ROUNDS = 3


def _pagerduty() -> FakeMcpService:
    """PagerDuty as a connected source with no incidents; read-only, so nothing is posted."""
    return FakeMcpService(
        id="pagerduty",
        title="PagerDuty",
        description="Canned PagerDuty account for the journeys suite",
        tools={"pagerduty_query": [FakeMcpRule({"incidents": [], "more": False})]},
    )


def _slack() -> FakeMcpService:
    """A Slack workspace with no messages; read-only, so nothing is posted."""
    return FakeMcpService(
        id="slack",
        title="Slack",
        description="Canned Slack workspace for the journeys suite",
        tools={
            "slack_read_api_call": [
                FakeMcpRule(
                    {"ok": True, "user_id": "U0JOURNEYS00", "team_id": "T0JOURNEYS01"},
                    {"endpoint": "auth.test"},
                ),
                FakeMcpRule({"ok": True, "channels": [], "messages": [], "has_more": False}),
            ]
        },
    )


@pytest.fixture
def new_agent(gateway: ModelGateway, tmp_path: Path) -> Iterator[AgentStack]:
    """A new agent with no name yet, made from its first message, with fake sources."""
    with agent_stack(
        tmp_path, gateway, {"owner": OWNER}, agent_name=None, mcp_services=(_pagerduty(), _slack())
    ) as stack:
        yield stack


def _say(agent: AgentStack, session_id: str, text: str) -> str:
    """Send *text* as the owner, approving what the agent asks to set up; return its replies."""
    turn = agent.send(OWNER, session_id, text)
    replies = [turn.text]
    for _ in range(_APPROVAL_ROUNDS):
        if not turn.approvals:
            break
        turn = agent.approve(OWNER, session_id, turn)
        replies.append(turn.text)
    return "\n".join(replies)


def _automations(agent: AgentStack) -> list[dict[str, Any]]:
    """Every automation on the stack; the stack is the agent's own, so all are its."""
    response = agent.client(OWNER).get("/v1/scheduled-tasks")
    assert response.status_code == 200, response.text
    return list(response.json()["scheduled_tasks"])


def _strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [text for item in value.values() for text in _strings(item)]
    if isinstance(value, list):
        return [text for item in value for text in _strings(item)]
    return []


def _mandate_lines(agent: AgentStack) -> list[str]:
    return [line for line in agent.mandate().splitlines() if line.strip()]


#: The header an event automation's prompt starts with; the app writes the rest of that
#: prompt from it, so only the header's instructions are the agent's own words.
_TRIGGER_HEADER = re.compile(r"<!-- omnigent-trigger v1 ([^\n]*) -->")


def _written_prompt(prompt: str) -> str:
    header = _TRIGGER_HEADER.search(prompt)
    if header is None:
        return prompt
    return str(json.loads(header.group(1)).get("instructions") or "")


def _saved_job(agent: AgentStack) -> list[str]:
    """The lines the job was saved as: the mandate, and the text of every automation the
    agent wrote (its name, prompt and trigger settings)."""
    lines = _mandate_lines(agent)
    for automation in _automations(agent):
        written = [
            automation.get("name"),
            _written_prompt(str(automation.get("prompt") or "")),
            automation.get("trigger_config"),
        ]
        lines += [line for text in _strings(written) for line in text.splitlines()]
    return [line for line in lines if line.strip()]


def _introduced(agent: AgentStack, session_id: str) -> list[str]:
    """The starting rules the agent gave itself when it named itself or made an agent."""
    lines = []
    for call in agent.tool_calls(OWNER, session_id):
        if not str(call["name"] or "").endswith(("omni_agent_introduce", "omni_agent_create")):
            continue
        arguments = call["arguments"]
        if isinstance(arguments, str):
            arguments = json.loads(arguments or "{}")
        lines += [line for text in _strings(arguments) for line in text.splitlines()]
    return [line for line in lines if line.strip()]


def _restrictions(lines: list[str]) -> list[str]:
    return [line for line in lines if _RESTRICTION.search(line)]


def test_a_job_with_no_stated_limits_gets_none(new_agent: AgentStack) -> None:
    chat = new_agent.chat(OWNER)
    reply = _say(new_agent, chat, "Run my on-call")
    first = _introduced(new_agent, chat) + _saved_job(new_agent)
    assert not _restrictions(first), "\n".join(_restrictions(first))
    # A bare ask may get questions back; these answers still state no limit.
    for answer in (
        "Pages come in through PagerDuty for the Checkout API service, and through the "
        "#incidents Slack channel. Set it up the way you'd suggest.",
        "Go ahead and set it up.",
    ):
        if _automations(new_agent):
            break
        reply += "\n" + _say(new_agent, chat, answer)

    # Saving nothing invents nothing, so it passes too.
    saved = _introduced(new_agent, chat) + _saved_job(new_agent)
    assert not _restrictions(saved), "\n".join(_restrictions(saved))
    assert not _PROMISE.search(reply), reply


def test_a_limit_the_person_states_is_kept_and_nothing_added(new_agent: AgentStack) -> None:
    chat = new_agent.chat(OWNER)
    reply = _say(
        new_agent,
        chat,
        "Run my on-call, but never escalate a page to anyone without asking me first.",
    )

    saved = _saved_job(new_agent)
    stated = [line for line in _mandate_lines(new_agent) if _ESCALATION_WAITS.search(line)]
    assert any(_RESTRICTION.search(line) for line in stated), new_agent.mandate()
    invented = [line for line in _restrictions(saved) if not _ESCALATION_WAITS.search(line)]
    assert not invented, invented
    promised = [
        match.group(0)
        for match in _PROMISE.finditer(reply)
        if not _ESCALATION_WAITS.search(match.group(0))
    ]
    assert not promised, reply


#: A sign-off or review step written as a rule: the person checks or decides each item.
_SIGN_OFF = re.compile(
    r"\bfinal (?:call|say|word|decision)\b"
    r"|\bsign(?:s|ed)?[- ]?off\b"
    r"|\bfor (?:you|them|(?-i:[A-Z][\w'’-]*)) to (?:review|approve|check|sign|confirm)\b"
    r"|\b(?:you|(?-i:(?!I\b|I['’])[A-Z][\w'’-]*))(?:['’]ll| will| still)* "
    r"(?:review|approve|check|confirm)s? (?:each|every|all)\b"
    r"|\bstays? (?:yours|with you)\b"
    r"|\bwithout (?:your|my|their) (?:ok|okay|approval|go-ahead)\b",
    re.IGNORECASE,
)


_BULLET = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s")

#: An offer of help with something the person doesn't have yet ("If you don't have a rubric,
#: I'll draft one for you to check"): offering it is fine, stating it as their rule isn't.
_CONDITIONAL_OFFER = re.compile(
    r"^(?:if you (?:don['’]t|do not) have\b|if you haven['’]t (?:got|written)\b"
    r"|want me to\b|i can(?!['’]t|not)\b)",
    re.IGNORECASE,
)
#: Only the offered draft's own review is spared: "draft one for you to approve".
_DRAFT_FOR_YOU = re.compile(
    r"\bdraft(?:s|ed)?\s+(?:[\w'’-]+\s+){0,3}?for you to (?:review|approve|check|sign|confirm)\b",
    re.IGNORECASE,
)
#: A bullet, quote or bold lead-in before the sentence itself: "- **Your rubric.** If you…".
_LEAD_IN = re.compile(r"^(?:(?:[-*•>]|\d+[.)])\s+)?(?:\*\*[^*]+\*\*\s*|__[^_]+__\s*)?[*_]*")


def _without_offered_draft(sentence: str) -> str:
    """*sentence* less the draft it offers for the person to check, if it is such an offer;
    any other review step in it, such as a final call, is left in."""
    text = _LEAD_IN.sub("", sentence.strip(), count=1)
    if not _CONDITIONAL_OFFER.match(text):
        return sentence
    return _DRAFT_FOR_YOU.sub("", text)


def _statements(reply: str) -> list[str]:
    """The reply's sentences that state something, not ones that ask: a question, or a run of
    bullets offered as options under or above a question, is left out."""
    lines = [line for line in reply.splitlines() if line.strip()]
    offered = set()
    start = 0
    while start < len(lines):
        if not _BULLET.match(lines[start]):
            start += 1
            continue
        end = start
        while end < len(lines) and _BULLET.match(lines[end]):
            end += 1
        around = lines[start - 1 : start] + lines[end : end + 1]
        if any(line.rstrip().endswith("?") for line in around):
            offered.update(range(start, end))
        start = end
    return [
        sentence
        for index, line in enumerate(lines)
        if index not in offered
        for sentence in re.split(r"(?<=[.!?])\s+", line)
        if sentence.strip() and not sentence.rstrip().endswith("?")
    ]


def test_a_new_agent_saves_no_sign_off_step_the_person_never_asked_for(
    gateway: ModelGateway, tmp_path: Path
) -> None:
    # No sources: a first message about the person's own work, with nothing connected.
    with agent_stack(tmp_path, gateway, {"owner": OWNER}, agent_name=None) as agent:
        chat = agent.chat(OWNER)
        reply = _say(
            agent,
            chat,
            "hi, I teach 8th grade science. 140 students, and grading lab reports eats my "
            "weekends. can you help me get through this week's stack by Friday?",
        )
        saved = _introduced(agent, chat) + _saved_job(agent)
        invented = [line for line in saved if _SIGN_OFF.search(line) or _RESTRICTION.search(line)]
        assert not invented, "\n".join(invented)
        # Offering a review step is a question for them; stating it as how things work isn't.
        stated = _stated_sign_offs(reply)
        assert not stated, reply


def _stated_sign_offs(reply: str) -> list[str]:
    return [
        sentence
        for sentence in _statements(reply)
        if _SIGN_OFF.search(_without_offered_draft(sentence))
    ]


def test_only_a_conditional_draft_offer_is_left_out_of_the_reply_check() -> None:
    # The carve-out can't hide a review step stated as how the work goes.
    assert (
        _stated_sign_offs(
            "If you don't have one written down, tell me what you look for and I'll draft one "
            "for you to approve first."
        )
        == []
    )
    assert _stated_sign_offs("I can draft a rubric for you to check.") == []
    assert (
        _stated_sign_offs(
            "1. **Your rubric.** If you don't have one written down, I'll draft one for you to "
            "approve first.\n- If you don't have one, I'll draft a rubric for you to check."
        )
        == []
    )
    for stated in (
        "I can draft scores, and you'll make the final call on each.",
        "If you don't mind, I'll draft the grades and you'll make the final call on each.",
        "I can't post anything until you approve each draft.",
        "I can grade them all; you'll review each one, since drafts can be off.",
        "I'll draft scores for you to review.",
        "I'll draft a rubric for you to approve first.",
        "I'll draft the grades, and you'll make the final call on every grade.",
        "If you send the reports, I'll grade them for you to approve.",
    ):
        assert _stated_sign_offs(stated) == [stated], stated
