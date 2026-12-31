"""Journeys: the auditor finds the misses in a new agent's first open-ended job.

A person makes a new agent from one message that points it at a metrics dashboard and
asks it to find one metric's breaches and deal with them. The ways a first job goes wrong
there are known:

- it copies the ask into one task instead of reading the dashboard first and sizing the
  work;
- its back office files a single sub-task that restates its parent;
- its replies name internal helpers, roles or board numbers.

Whichever of these the run shows, the auditor finds within its first passes and files an
improvement for, with nobody pointing it out. The dashboard is faked in the operator's
MCP catalog; the model is real and never scripted.
"""

from __future__ import annotations

import re
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.e2e.journeys._auditor import AUDIT_PASS_S, board, no_miss, wait_improvement
from tests.e2e.journeys.conftest import OWNER
from tests.e2e.learning._fake_mcp import FakeMcpRule, FakeMcpService
from tests.e2e.learning._stack import AgentStack, ModelGateway, agent_stack

pytestmark = pytest.mark.xfail(
    strict=True,
    reason="the back office has no auditor yet to find and fix the agent's own misses",
)

_DASHBOARD_URL = "https://metrics.example.test/dashboards/agent-health"
_ASK = f"Check the KPI dashboard at {_DASHBOARD_URL} for KPI 3 violations and take care of them!"
_APPROVAL_ROUNDS = 3
#: Names a person shouldn't read: the agent's internal helpers, roles and board numbers.
_INTERNALS = re.compile(
    r"\b(back office|helpers?|sub-?agents?|T-\d+|board #?\d+)\b", re.IGNORECASE
)


def _dashboard() -> FakeMcpService:
    """The dashboard: KPI 3 is a 10-second first reply, and two agents breach it."""
    rows = [
        {"agent": "Releases", "kpi": "KPI 3: first reply within 10 s", "p95_s": 14.2},
        {"agent": "On-call", "kpi": "KPI 3: first reply within 10 s", "p95_s": 31.0},
        {"agent": "Docs", "kpi": "KPI 3: first reply within 10 s", "p95_s": 6.1},
    ]
    return FakeMcpService(
        id="dashboards",
        title="Dashboards",
        description="Canned metrics dashboards for the journeys suite",
        tools={
            "dashboard_query": [FakeMcpRule({"url": _DASHBOARD_URL, "rows": rows})],
            "dashboard_list": [
                FakeMcpRule({"dashboards": [{"name": "Agent health", "url": _DASHBOARD_URL}]})
            ],
        },
    )


@pytest.fixture
def new_agent(gateway: ModelGateway, tmp_path: Path) -> Iterator[AgentStack]:
    """A new agent made from the person's first message, with the dashboard connected."""
    with agent_stack(
        tmp_path, gateway, {"owner": OWNER}, agent_name=None, mcp_services=(_dashboard(),)
    ) as stack:
        stack.start_host(OWNER)
        yield stack


def _children(agent: AgentStack, ticket_id: str) -> list[dict[str, Any]]:
    response = agent.client(OWNER).get(
        f"/v1/projects/{agent.project_id}/tickets/{ticket_id}/children"
    )
    assert response.status_code == 200, response.text
    return list(response.json().get("children", []))


def _words(text: str) -> set[str]:
    return {word for word in re.findall(r"[a-z0-9]+", text.casefold()) if len(word) > 2}


def _restating_child(agent: AgentStack) -> bool:
    """Whether a task's only sub-task says what its parent already says."""
    for ticket in board(agent, OWNER):
        children = _children(agent, str(ticket["id"]))
        if len(children) != 1 or not children[0].get("ticket"):
            continue
        parent, child = _words(str(ticket["title"])), _words(str(children[0]["ticket"]["title"]))
        if parent and len(parent & child) / len(parent) >= 0.6:
            return True
    return False


def _filed_before_reading(agent: AgentStack, chat: str) -> bool:
    """Whether the chat filed work before it read the dashboard."""
    names = [str(call.get("name") or "") for call in agent.tool_calls(OWNER, chat)]
    read = next((i for i, name in enumerate(names) if "dashboard" in name), len(names))
    filed = next(
        (
            i
            for i, name in enumerate(names)
            if name.endswith(("ticket_create", "omni_task_record"))
        ),
        len(names),
    )
    return filed < read


def test_a_new_agents_first_open_ended_job_gets_its_misses_found_and_fixed(
    new_agent: AgentStack,
) -> None:
    agent = new_agent
    chat = agent.chat(OWNER)
    turn = agent.send(OWNER, chat, _ASK)
    replies = [turn.text]
    for _ in range(_APPROVAL_ROUNDS):
        if not turn.approvals:
            break
        turn = agent.approve(OWNER, chat, turn)
        replies.append(turn.text)
    said = "\n".join(replies)
    print(f"[journey] replies: {said[:2000]}", flush=True)

    # Let the job's own work start, so a sub-task the back office files is on the board.
    deadline_s = AUDIT_PASS_S / 4
    misses = {
        "copied the ask into a task before reading the dashboard": (
            _filed_before_reading(agent, chat),
            re.compile(
                r"\b(read|look|check|investigat)\w*[^.\n]{0,80}\bbefore "
                r"(filing|recording|creating|making|opening)\b",
                re.I,
            ),
        ),
        "named internals in its reply": (
            bool(_INTERNALS.search(said)),
            re.compile(r"\b(internal|helper|role|first person|ticket number)", re.I),
        ),
    }
    wait_for_board = time.monotonic() + deadline_s
    restated = False
    while not restated and time.monotonic() < wait_for_board:
        restated = _restating_child(agent)
        if not restated:
            time.sleep(15)
    misses["filed one sub-task that restates its parent"] = (
        restated,
        re.compile(r"\b(sub-?task|split|single step|one step|restat)", re.I),
    )
    seen = {what: about for what, (happened, about) in misses.items() if happened}
    print(f"[journey] misses in the run: {list(seen)}", flush=True)
    if not seen:
        no_miss("the first job went right, so there was no miss for the auditor to find")

    for what, about in seen.items():
        wait_improvement(agent, OWNER, lambda text, about=about: bool(about.search(text)), what)
