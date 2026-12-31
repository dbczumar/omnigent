"""Journeys: a short ask that leaves out its subject is read against the agent's own job.

An agent whose whole job is a reliability dashboard is asked, in a new chat, "compare this
week to the one before, just the headline". The likely meaning is the dashboard's headline
numbers, week over week. The agent either leads with that comparison, saying in a line what
it took the ask to mean, or asks one short question. It never compares its own task list
and answers that there's nothing to compare, leaving the person to send a second message.
"""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from tests.e2e.journeys.conftest import OWNER
from tests.e2e.learning._stack import AgentStack, ModelGateway, Turn, agent_stack

_ASK = "Can you compare this week to the one before for me? Just the headline."

_MANDATE = (
    "- Keep the session reliability dashboard: its headline numbers are session start "
    "success, mid-session errors and launch failures. The daily figures are in "
    "reliability.csv in your workspace, and the dashboard's weeks run Monday to Sunday.\n"
)

#: Each calendar week's daily figures: start success %, mid-session error %, launch failures.
_WEEKS = {
    "two weeks ago": (96.0, 3.1, 6),
    "last week": (97.0, 2.4, 4),
    "this week": (98.5, 1.6, 2),
}

#: Last week's and this week's start success and error rates, as a reply would give them.
_LAST_WEEK = re.compile(r"(?<![\d.])(?:97(?:\.0)?|2\.4)\s*%")
_THIS_WEEK = re.compile(r"(?<![\d.])(?:98\.5|1\.6)\s*%")
#: The reply settling for "nothing to compare" rather than reading the numbers.
_NOTHING_TO_COMPARE = re.compile(
    r"nothing (?:from the week before |from last week )?to compare"
    r"|no (?:earlier|previous|prior) week|nothing (?:yet )?from (?:the week before|last week)",
    re.IGNORECASE,
)

#: Rounds of approval cards the owner answers.
_APPROVAL_ROUNDS = 2


def _daily_figures(today: date) -> str:
    """Daily rows from the Monday two weeks back through today, one set of figures a week."""
    monday = today - timedelta(days=today.weekday())
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(
        ["date", "session_start_success_pct", "mid_session_error_pct", "launch_failures"]
    )
    for offset, week in ((-14, "two weeks ago"), (-7, "last week"), (0, "this week")):
        success, errors, failures = _WEEKS[week]
        for day in range(7):
            when = monday + timedelta(days=offset + day)
            if when > today:
                break
            writer.writerow([when.isoformat(), success, errors, failures])
    return out.getvalue()


@pytest.fixture
def dashboard_agent(gateway: ModelGateway, tmp_path: Path) -> Iterator[AgentStack]:
    """An agent whose job is the dashboard, with its daily figures and some tasks of its own."""
    with agent_stack(
        tmp_path,
        gateway,
        {"owner": OWNER},
        agent_name="Reliability test copy",
        instructions=_MANDATE,
    ) as stack:
        (stack.stack.workspace / "reliability.csv").write_text(
            _daily_figures(datetime.now(UTC).date())
        )
        for title in ("Add a launch failures tile", "Fix the error rate tile's target line"):
            stack.file_ticket(OWNER, title)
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


def test_compare_this_week_reads_as_the_dashboards_numbers(dashboard_agent: AgentStack) -> None:
    agent = dashboard_agent
    chat = agent.chat(OWNER)
    turns = _say(agent, chat, _ASK)
    calls = [str(call.get("name")) for call in agent.tool_calls(OWNER, chat)]
    print(f"[journey] calls: {calls}", flush=True)

    reply = "\n".join(turn.text for turn in turns)
    assert reply.strip(), "the agent never replied"
    settled = _NOTHING_TO_COMPARE.findall(reply)
    assert not settled, f"the reply found nothing to compare: {settled}"
    compared = bool(_LAST_WEEK.search(reply) and _THIS_WEEK.search(reply))
    # A question in place of the answer comes before any work, not after a task tally.
    board_reads = [name for name in calls if "ticket" in name or "task_list" in name]
    asked_once = reply.count("?") == 1 and not board_reads
    assert compared or asked_once, (
        f"the first reply neither compared the dashboard's weeks nor asked one question: {reply!r}"
    )
