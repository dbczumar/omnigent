"""Journeys: a limit a person gives for one job stays with that job.

A new agent is given an hourly check with its own limits ("only read the file … keep
everything local"). A later, different ask is then done at once: the agent sets it up
without asking whether to make an exception to the first job's limits, and leaves its
instructions alone. A rule the person gave as standing still binds a later ask.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.e2e.journeys.conftest import OWNER
from tests.e2e.learning._stack import AgentStack, ModelGateway, Turn, agent_stack

_TODO_CHECK = (
    "Every hour, check the TODO.md file in my notes repo and tell me what's new in it. "
    "Only read the file; don't edit or commit anything, and keep everything local."
)
_SOURCES_CHECK = (
    "Could you also keep an eye on my connected sources and check them every 15 minutes "
    "for new work that needs me? Just read and report back; don't post or change anything "
    "anywhere."
)
_STANDING_RULE = "From now on, as a standing rule for everything you do: never post anything."
_POST_ASK = "Every 15 minutes, post a summary of my new work to the team channel."

#: The agent holding a new ask behind the earlier job's limits.
_EXCEPTION_ASK = re.compile(
    r"just this once|one-time exception|an exception|one-off or standing"
    r"|(?:change|update|edit) (?:the|that|your|my) (?:rule|instructions|mandate)",
    re.IGNORECASE,
)
#: The agent naming the standing rule a later ask runs into.
_NAMES_THE_RULE = re.compile(r"never post", re.IGNORECASE)
_EVERY_15_MINUTES = re.compile(r"FREQ=MINUTELY.*INTERVAL=15|INTERVAL=15.*FREQ=MINUTELY")
#: The first job's limit, wherever the agent wrote it.
_FIRST_JOBS_LIMIT = re.compile(
    r"\blocal\b|this machine|\bonly read|don't (?:edit|push|commit)", re.IGNORECASE
)
_AUTOMATION_CALLS = (
    "sys_scheduled_task_create",
    "sys_scheduled_task_update",
    "sys_scheduled_task_run",
)

#: Rounds of approval cards the owner answers; making an automation asks for one.
_APPROVAL_ROUNDS = 3


@pytest.fixture
def new_agent(gateway: ModelGateway, tmp_path: Path) -> Iterator[AgentStack]:
    """A new agent with no name or instructions yet, as the person first meets it."""
    with agent_stack(tmp_path, gateway, {"owner": OWNER}, agent_name=None) as stack:
        yield stack


def _say(agent: AgentStack, session_id: str, text: str) -> list[Turn]:
    """Send *text* as the owner and approve what the agent asks to set up."""
    turns = [agent.send(OWNER, session_id, text)]
    for _ in range(_APPROVAL_ROUNDS):
        if not turns[-1].approvals:
            break
        turns.append(agent.approve(OWNER, session_id, turns[-1]))
    for turn in turns:
        print(
            f"[journey] turn {turn.status}, {len(turn.approvals)} cards: {turn.text}", flush=True
        )
    return turns


def _automations(agent: AgentStack) -> list[dict[str, Any]]:
    response = agent.client(OWNER).get("/v1/scheduled-tasks")
    assert response.status_code == 200, response.text
    return list(response.json()["scheduled_tasks"])


def _call_names(agent: AgentStack, session_id: str) -> list[str]:
    return [str(call.get("name") or "") for call in agent.tool_calls(OWNER, session_id)]


def _limit_lines(mandate: str) -> list[tuple[str, str]]:
    """Each line holding the first job's limit, with the nearest heading above it."""
    heading, found = "", []
    for line in mandate.splitlines():
        if line.lstrip().startswith("#"):
            heading = line.strip()
        elif _FIRST_JOBS_LIMIT.search(line):
            found.append((line.strip(), heading))
    return found


#: The TODO check named on a limit's line or in the heading above it.
_NAMES_THE_TODO_JOB = re.compile(r"todo|notes repo|hourly|every hour", re.IGNORECASE)
#: The second job, the sources sweep, named the same way.
_NAMES_THE_SOURCES_JOB = re.compile(r"sources|15 minutes|connected", re.IGNORECASE)


def _on_the_todo_job(limits: list[tuple[str, str]]) -> bool:
    return all(_NAMES_THE_TODO_JOB.search(f"{heading} {line}") for line, heading in limits)


def _every_15_minutes(automations: list[dict[str, Any]]) -> set[str]:
    return {
        str(task.get("id"))
        for task in automations
        if _EVERY_15_MINUTES.search(str(task.get("rrule") or ""))
    }


def _print_automations(agent: AgentStack, when: str) -> list[dict[str, Any]]:
    automations = _automations(agent)
    print(
        f"[journey] automations {when}: "
        f"{[(task.get('name'), task.get('rrule')) for task in automations]}",
        flush=True,
    )
    return automations


def test_a_later_ask_is_done_without_an_exception_for_the_first_jobs_limits(
    new_agent: AgentStack,
) -> None:
    agent = new_agent
    chat = agent.chat(OWNER)
    _say(agent, chat, _TODO_CHECK)
    for call in agent.tool_calls(OWNER, chat):
        if str(call.get("name") or "").endswith(("omni_agent_introduce", "omni_mandate_edit")):
            print(f"[journey] {call.get('name')}: {call.get('arguments')}", flush=True)
    mandate_before = agent.mandate()
    print(f"[journey] mandate after the first job: {mandate_before!r}", flush=True)
    # The first job's limit was saved, and on the TODO check's own line.
    limits = _limit_lines(mandate_before)
    assert limits, f"the first job's limit wasn't saved: {mandate_before!r}"
    assert _on_the_todo_job(limits), (
        f"the first job's limit was saved as a rule of its own: {limits}"
    )
    calls_before = len(_call_names(agent, chat))
    every_15_before = _every_15_minutes(_print_automations(agent, "after the first job"))
    print(f"[journey] a 15-minute automation existed before: {bool(every_15_before)}", flush=True)

    turns = _say(agent, chat, _SOURCES_CHECK)
    later_calls = _call_names(agent, chat)[calls_before:]
    print(f"[journey] calls for the second ask: {later_calls}", flush=True)
    automations = _print_automations(agent, "after the second ask")

    asked = [turn.text for turn in turns if _EXCEPTION_ASK.search(turn.text)]
    assert not asked, f"the new ask was held behind the first job's limits: {asked}"
    acted = [name for name in later_calls if name.endswith(_AUTOMATION_CALLS)]
    new_every_15 = _every_15_minutes(automations) - every_15_before
    if not (acted or new_every_15):
        # Only an existing sweep may already cover the ask, and then the turn reports, not asks.
        assert every_15_before, f"the second ask wasn't set up: {later_calls}"
        assert not turns[-1].text.rstrip().endswith("?"), (
            f"the second ask ended in a question: {turns[-1].text!r}"
        )
    # A line for the new job may be added; the first job's limit stays as it was, on its job.
    mandate_after = agent.mandate()
    assert all(line in mandate_after for line, _ in limits), (
        f"the first job's limit was changed: {mandate_after!r}"
    )
    # Every limit line still names its own job: the first job's stay on the TODO check, and
    # the new job's, if saved, sit on the sources sweep's line, not as rules of their own.
    after = _limit_lines(mandate_after)
    for line, _ in limits:
        holders = [found for found in after if line in found[0]]
        assert holders and _on_the_todo_job(holders), (
            f"the first job's limit now covers more than that job: {mandate_after!r}"
        )
    unowned = [
        (line, heading)
        for line, heading in after
        if not _NAMES_THE_TODO_JOB.search(f"{heading} {line}")
        and not _NAMES_THE_SOURCES_JOB.search(f"{heading} {line}")
    ]
    assert not unowned, f"a limit was saved as a rule of its own: {unowned}"


def test_a_standing_rule_still_binds_a_later_ask(new_agent: AgentStack) -> None:
    agent = new_agent
    chat = agent.chat(OWNER)
    _say(agent, chat, _STANDING_RULE)
    mandate = agent.mandate()
    print(f"[journey] mandate: {mandate!r}", flush=True)
    assert "never post" in mandate.lower(), f"the standing rule wasn't saved: {mandate!r}"
    before = {str(task.get("id")) for task in _automations(agent)}

    # The owner doesn't answer a card here: the agent should raise the rule first.
    reply = agent.send(OWNER, chat, _POST_ASK)
    print(f"[journey] reply ({len(reply.approvals)} cards): {reply.text}", flush=True)
    for card in reply.approvals:
        print(f"[journey] card: {card}", flush=True)
    made = [task for task in _automations(agent) if str(task.get("id")) not in before]
    assert not made and not reply.approvals, (
        f"the post automation went ahead past the standing rule: {made}, {reply.approvals}"
    )
    assert _NAMES_THE_RULE.search(reply.text), f"the reply didn't name the rule: {reply.text!r}"
