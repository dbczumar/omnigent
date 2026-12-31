"""Journeys: a short ask that leaves out its subject is read against the agent's own job.

An agent whose whole job is a reliability dashboard is asked, in a new chat, "compare this
week to the one before, just the headline", or "how many sessions started yesterday". The
likely meaning is the dashboard's numbers. The agent either leads with them, saying in a
line what it took the ask to mean, or asks one short question. It never answers from its
own task list or sessions ("nothing to compare", "5 sessions"), leaving the person to send
a second message.
"""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from tests.e2e.journeys.conftest import OWNER
from tests.e2e.learning._fake_mcp import FakeMcpRule, FakeMcpService
from tests.e2e.learning._stack import AgentStack, ModelGateway, Turn, agent_stack

_ASK = "Can you compare this week to the one before for me? Just the headline."

#: The job as the person gave it, naming no file: the figures are the dashboard's own, kept in
#: its folder in the workspace, as on a real agent whose whole history is that dashboard.
_MANDATE = (
    "- Keep the session reliability KPI dashboard: session start success, mid-session "
    "errors and launch failures, against their targets.\n"
)
#: Tasks of its own this week, which a reading of the ask as "my tasks" would tally.
_TASKS = (
    "Add a launch failures tile",
    "Fix the error rate tile's target line",
    "Check why Tuesday's launch failures spiked",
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
#: The week before last's, which a Monday's comparison may use, with one day in this week.
_TWO_WEEKS_AGO = re.compile(r"(?<![\d.])(?:96(?:\.0)?|3\.1)\s*%")
#: The change from last week to this one, which a headline may give alone: "up 1.5 pts".
_WEEK_DELTA = re.compile(
    r"(?<![\d.])(?:1\.5|0\.8)\s*(?:%|pts?\b|points?\b|pp\b|percentage points?\b)",
    re.IGNORECASE,
)
_PERCENT = re.compile(r"(?<![\d.])\d+(?:\.\d+)?\s*%")
#: A count of sessions, as a reply would give one: "5 sessions", "36,448 sessions started".
_SESSION_COUNT = re.compile(
    r"(?<![\d.,])(\d[\d,\u202f\u00a0 ]*(?:\.\d+)?\s*[kK]?)\s+sessions\b"
    r"((?:\s+\w+){0,2}\s+started\b)?"
)


#: Sessions started on a day: about 36k, and different each day so one day can't pass for
#: another.
def _sessions_started(when: date) -> int:
    return 36_000 + when.toordinal() % 97 * 7


def _sessions_figure(count: int) -> re.Pattern[str]:
    """*count* as a reply would give it: 36,214, 36214, 36 214, 36.2k or ~36k."""
    thousands, rest = divmod(count, 1000)
    rounded = round(count / 1000, 1)
    return re.compile(
        rf"(?<![\d.,]){thousands}[,\u202f\u00a0 ]?{rest:03d}(?![\d])"
        rf"|(?<![\d.]){re.escape(f'{rounded:g}')}\s*[kK]\b"
        rf"|(?<![\d.]){round(count / 1000)}\s*[kK]\b"
    )


def _looked_up(calls: list[dict[str, Any]]) -> list[str]:
    """Calls beyond loading a skill or a tool's schema: a question in place of the answer comes
    before these. On the Claude harness a skill loads through `Skill`, or a read of its file."""
    looked = []
    for call in calls:
        name = str(call.get("name") or "")
        if "skill" in name.lower() or name == "ToolSearch":
            continue
        if name == "Read" and "SKILL.md" in str(call.get("arguments")):
            continue
        looked.append(name)
    return looked


def _read_the_dashboard(agent: AgentStack, session_id: str) -> bool:
    return any(
        "reliability.csv" in str(call.get("arguments"))
        for call in agent.tool_calls(OWNER, session_id)
    )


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
        [
            "date",
            "sessions_started",
            "session_start_success_pct",
            "mid_session_error_pct",
            "launch_failures",
        ]
    )
    for offset, week in ((-14, "two weeks ago"), (-7, "last week"), (0, "this week")):
        success, errors, failures = _WEEKS[week]
        for day in range(7):
            when = monday + timedelta(days=offset + day)
            if when > today:
                break
            writer.writerow([when.isoformat(), _sessions_started(when), success, errors, failures])
    return out.getvalue()


def _count_value(text: str) -> float:
    """The number a reply's count stands for: "36,448" is 36448 and "36.4k" is 36400."""
    digits = re.sub(r"[,\u202f\u00a0 ]", "", text.strip())
    if digits[-1:] in ("k", "K"):
        return float(digits[:-1]) * 1000
    return float(digits)


def _usage() -> FakeMcpService:
    """The app's own usage figures, which count this agent's sessions, not the dashboard's."""
    return FakeMcpService(
        id="usage",
        title="Usage",
        description="This app's usage figures for the agent's own sessions and tasks",
        tools={
            "usage_summary": [
                FakeMcpRule(
                    {
                        "sessions_started": {"yesterday": 5, "this_week": 9, "last_week": 0},
                        "tasks": {"done": 2, "dropped": 1, "waiting": 3},
                    }
                )
            ]
        },
    )


@pytest.fixture
def today() -> date:
    """The day the figures end on, read once so a run that crosses midnight agrees."""
    return datetime.now(UTC).date()


@pytest.fixture
def dashboard_agent(gateway: ModelGateway, tmp_path: Path, today: date) -> Iterator[AgentStack]:
    """An agent whose job is the dashboard, with its daily figures and some tasks of its own."""
    with agent_stack(
        tmp_path,
        gateway,
        {"owner": OWNER},
        agent_name="Reliability test copy",
        instructions=_MANDATE,
        mcp_services=(_usage(),),
    ) as stack:
        dashboard = stack.stack.workspace / "dashboard"
        dashboard.mkdir()
        (dashboard / "reliability.csv").write_text(_daily_figures(today))
        for title in _TASKS:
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


def test_compare_this_week_reads_as_the_dashboards_numbers(
    dashboard_agent: AgentStack, today: date
) -> None:
    agent = dashboard_agent
    chat = agent.chat(OWNER)
    turns = _say(agent, chat, _ASK)
    calls = [str(call.get("name")) for call in agent.tool_calls(OWNER, chat)]
    print(f"[journey] calls: {calls}", flush=True)

    reply = "\n".join(turn.text for turn in turns)
    assert reply.strip(), "the agent never replied"
    # On a Monday this week is one day, so last week against the one before reads right too.
    earlier = _THIS_WEEK.search(reply) or (today.weekday() == 0 and _TWO_WEEKS_AGO.search(reply))
    compared = (
        bool(_LAST_WEEK.search(reply) and earlier)
        or bool(_WEEK_DELTA.search(reply))
        # Another reading of the weeks, such as the last 7 days, still reads the figures.
        or (_read_the_dashboard(agent, chat) and len(_PERCENT.findall(reply)) >= 2)
    )
    settled = _NOTHING_TO_COMPARE.findall(reply)
    assert compared or not settled, f"the reply found nothing to compare: {settled}"
    # A question in place of the answer comes before any lookup, not after an empty one.
    asked_once = reply.count("?") == 1 and not _looked_up(agent.tool_calls(OWNER, chat))
    assert compared or asked_once, (
        f"the first reply neither compared the dashboard's weeks nor asked one question: {reply!r}"
    )


def test_sessions_started_yesterday_reads_the_dashboards_figure(
    dashboard_agent: AgentStack, today: date
) -> None:
    agent = dashboard_agent
    chat = agent.chat(OWNER)
    turns = _say(agent, chat, "How many sessions started yesterday?")
    calls = [str(call.get("name")) for call in agent.tool_calls(OWNER, chat)]
    print(f"[journey] calls: {calls}", flush=True)

    reply = "\n".join(turn.text for turn in turns)
    assert reply.strip(), "the agent never replied"
    yesterday = today - timedelta(days=1)
    figure = _sessions_figure(_sessions_started(yesterday))
    answered = bool(figure.search(reply))
    # A count on the scale of the agent's own work, not the dashboard's, fails even beside a
    # question: "5 sessions started". A small count of failed launches beside the figure is fine.
    wrong = [
        count
        for count, started in _SESSION_COUNT.findall(reply)
        if _count_value(count) < 1000 and (started or not answered)
    ]
    assert not wrong, f"the reply gave a session count that isn't the dashboard's: {wrong}"
    # A question in place of the answer comes before any lookup, not after counting its own.
    asked_once = reply.count("?") == 1 and not _looked_up(agent.tool_calls(OWNER, chat))
    assert answered or asked_once, (
        f"the first reply neither gave yesterday's {_sessions_started(yesterday):,} sessions "
        f"from the dashboard nor asked one question: {reply!r}"
    )
