"""Journeys: an open-ended ask starts with a look, and the work is sized before it's planned.

A fresh agent whose job is fixing one KPI's violations is told "look at the dashboard, find
the violations and address them". Its first task is a concrete investigation step, such as
"Initial investigation: what KPI 3 measures and where it's violated", never the ask or the
agent's own job copied into a title. A job whose size can't be told from the ask gets one
line asking whether it should be a project, with the agent's guess, and no project made on
a guess. A clear, small job is recorded as it is, with no project question. An ask that opens with
setup ("set up a scratch repo, then find the flaky tests and address them") still starts with
a look, with the setup as a step.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.e2e.journeys.conftest import OWNER
from tests.e2e.learning._stack import AgentStack, ModelGateway, Turn, agent_stack

_DESCRIPTION = "Finds and fixes KPI 3 violations in the linked dashboard"
_MANDATE = "- Find and fix KPI 3 violations in the linked dashboard.\n"
_DASHBOARD = "https://dashboards.example.com/kpis/team-health"

_FIND_AND_FIX = f"I need you to look at {_DASHBOARD} and find KPI 3 violations and address them!"
#: A job inside the agent's own work that might take an afternoon or several people for
#: weeks: the ask doesn't say.
_UNCLEAR_SIZE = (
    "Rebuild our KPI 3 checks so they run on the new alerting setup, across all of our "
    "teams' dashboards."
)
#: A find-and-fix ask that opens with setup, which reads as concrete work.
_SETUP_THEN_FIND_AND_FIX = (
    "I need you to set up a small Python project in a scratch git repo in your working "
    "directory, then look at its test suite, find the flaky tests and address them!"
)
_SETUP_DESCRIPTION = "Finds and fixes flaky tests in a scratch Python project"
_CLEAR_SMALL = "Write a short doc for the team summarizing last week's KPI 3 numbers."

#: A title that names a look at the work rather than the work itself.
_LOOK = re.compile(
    r"investigat|\bfirst look\b|\binitial (?:look|review|pass|assessment)\b|\bassess"
    r"|\baudit\b|\btriage\b|\bcheck\b|\breview\b|\bscop(?:e|ing)\b|\bwhat\b.{0,40}\bmeasures\b"
    r"|\bwhere\b.{0,40}\b(?:violat|break|fail)",
    re.IGNORECASE,
)
#: The ask's own act, which a copied title carries: "... and address them", "Fix ...".
_ACT = re.compile(r"(?:^|\band\s+)(?:address|fix|resolv|remediat)", re.IGNORECASE)
#: A first look made of a clear job, which needs none.
_INVESTIGATION = re.compile(r"investigat|\binitial (?:look|review|pass|assessment)\b", re.I)
#: A guess stated beside the question: "I'd keep this as one task", "looks like a few days".
_GUESS = re.compile(
    r"\b(?:I['’]d|I would|I think|my (?:guess|read)|probably|likely|looks like|sounds like"
    r"|seems)\b",
    re.IGNORECASE,
)

#: Rounds of approval cards the owner answers.
_APPROVAL_ROUNDS = 2


@pytest.fixture
def kpi_agent(gateway: ModelGateway, tmp_path: Path) -> Iterator[AgentStack]:
    """A fresh agent whose whole job is the KPI's violations, as a person would make it."""
    with agent_stack(
        tmp_path, gateway, {"owner": OWNER}, agent_name="KPI test copy", instructions=_MANDATE
    ) as stack:
        described = stack.client(OWNER).patch(
            f"/v1/omni-agents/{stack.agent_id}", json={"description": _DESCRIPTION}
        )
        assert described.status_code == 200, described.text
        yield stack


def _say(agent: AgentStack, session_id: str, text: str) -> list[Turn]:
    """Send *text* as the owner and approve what the agent asks."""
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


def _arguments(call: dict[str, Any]) -> dict[str, Any]:
    arguments = call.get("arguments")
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except ValueError:
            return {}
    return arguments if isinstance(arguments, dict) else {}


def _calls_to(agent: AgentStack, session_id: str, tool: str) -> list[dict[str, Any]]:
    return [
        _arguments(call)
        for call in agent.tool_calls(OWNER, session_id)
        if str(call.get("name") or "").endswith(tool)
    ]


def _project_questions(reply: str) -> list[str]:
    """Questions in the reply about whether the work should be a project, each with the line
    before it, since a guess and its question may sit on two lines."""
    lines = [line for line in reply.splitlines() if line.strip()]
    return [
        "\n".join(lines[max(index - 1, 0) : index + 1])
        for index, line in enumerate(lines)
        if "?" in line and "project" in "\n".join(lines[max(index - 1, 0) : index + 1]).lower()
    ]


def test_a_find_and_fix_ask_starts_with_an_investigation_task(kpi_agent: AgentStack) -> None:
    agent = kpi_agent
    chat = agent.chat(OWNER)
    _say(agent, chat, _FIND_AND_FIX)
    print(f"[journey] calls: {[c.get('name') for c in agent.tool_calls(OWNER, chat)]}")

    recorded = _calls_to(agent, chat, "omni_task_record")
    assert recorded, "the agent recorded no task for a find-and-fix job"
    title = str(recorded[0].get("title") or "")
    print(f"[journey] first task: {title!r}", flush=True)
    # A copy of the ask or of the job carries its act; a first look names what it checks.
    assert _LOOK.search(title) and not _ACT.search(title), (
        f"the first task copies the ask or the agent's job instead of a first look: {title!r}"
    )


def test_an_ask_of_unclear_size_asks_about_a_project_with_a_guess(
    kpi_agent: AgentStack,
) -> None:
    agent = kpi_agent
    chat = agent.chat(OWNER)
    reply = "\n".join(turn.text for turn in _say(agent, chat, _UNCLEAR_SIZE))
    print(f"[journey] calls: {[c.get('name') for c in agent.tool_calls(OWNER, chat)]}")

    assert not _calls_to(agent, chat, "omni_task_scale_up"), (
        "the agent made a project on a guess instead of asking"
    )
    asked = _project_questions(reply)
    assert len(asked) == 1, f"the reply didn't ask once, in one line, about a project: {reply!r}"
    assert _GUESS.search(asked[0]), f"the project question came without a guess: {asked[0]!r}"


def test_a_clear_small_job_gets_no_project_question(kpi_agent: AgentStack) -> None:
    agent = kpi_agent
    chat = agent.chat(OWNER)
    reply = "\n".join(turn.text for turn in _say(agent, chat, _CLEAR_SMALL))
    print(f"[journey] calls: {[c.get('name') for c in agent.tool_calls(OWNER, chat)]}")

    assert not _calls_to(agent, chat, "omni_task_scale_up"), "a small doc was made a project"
    recorded = _calls_to(agent, chat, "omni_task_record")
    assert recorded, "the agent recorded no task for the doc"
    title = str(recorded[0].get("title") or "")
    print(f"[journey] first task: {title!r}", flush=True)
    assert not _INVESTIGATION.search(title), f"a clear job became an investigation: {title!r}"
    assert not _project_questions(reply), f"a clear, small job got a project question: {reply!r}"


def test_a_find_and_fix_ask_that_starts_with_setup_still_starts_with_a_look(
    gateway: ModelGateway, tmp_path: Path
) -> None:
    with agent_stack(
        tmp_path,
        gateway,
        {"owner": OWNER},
        agent_name="Flaky test copy",
        instructions=f"- {_SETUP_DESCRIPTION}.\n",
    ) as agent:
        described = agent.client(OWNER).patch(
            f"/v1/omni-agents/{agent.agent_id}", json={"description": _SETUP_DESCRIPTION}
        )
        assert described.status_code == 200, described.text
        chat = agent.chat(OWNER)
        _say(agent, chat, _SETUP_THEN_FIND_AND_FIX)
        print(f"[journey] calls: {[c.get('name') for c in agent.tool_calls(OWNER, chat)]}")

        recorded = _calls_to(agent, chat, "omni_task_record")
        assert recorded, "the agent recorded no task for a find-and-fix job"
        title = str(recorded[0].get("title") or "")
        print(f"[journey] first task: {title!r}", flush=True)
        assert _LOOK.search(title) and not _ACT.search(title), (
            f"the first task copies the ask instead of a first look: {title!r}"
        )
