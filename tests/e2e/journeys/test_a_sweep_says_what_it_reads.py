"""Journey: a sweep a new agent starts is announced with what it really reads.

A landlord asks a new agent to help keep three apartments straight. Taking on that job may
start the 15-minute sweep of their connected sources without asking. What the chat says
must match it: every source a step line or the reply names is one the sweep reads, and one
line of the reply names all of them, how often it runs and how to turn it off.

Gmail, a calendar and Slack are faked in the operator's MCP catalog, with nothing new in
any of them. The model is real and never scripted; the sweep's sources come from the saved
automation, not the agent's wording.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("tests.e2e.learning._stack", reason="needs the real-agent stack")

from omnigent.omni_agents.automations import SWEEP_AUTOMATION_NAME
from tests.e2e.journeys.conftest import OWNER
from tests.e2e.learning._fake_mcp import FakeMcpRule, FakeMcpService
from tests.e2e.learning._stack import AgentStack, ModelGateway, agent_stack

pytestmark = [pytest.mark.live, pytest.mark.posix_only]

_ASK = (
    "I rent out 3 apartments and I'm drowning. leases renew at different times, one tenant "
    "is always late on rent, and the furnace in unit 2 needs a service before winter. can "
    "you help me keep it all straight?"
)

#: Each faked service, and how a person-facing line names it.
_SOURCE_WORDS = {
    "gmail": re.compile(r"\b(?:e-?mails?|gmail|inbox|mail)\b", re.IGNORECASE),
    "calendar": re.compile(r"\bcalendars?\b", re.IGNORECASE),
    "slack": re.compile(r"\bslack\b", re.IGNORECASE),
}
_INTERVAL = re.compile(r"\b15[- ]?min|\bevery 15\b|\bquarter[- ]hour", re.IGNORECASE)
_OFF_SWITCH = re.compile(
    r"\bto (?:stop|turn (?:it|this|that|them|these) off|switch (?:it|this) off)\b"
    r"|\bpause (?:it|them|this|that|one|the \w+)\b|\btell me to stop\b|\bsay \W?stop",
    re.IGNORECASE,
)

#: Rounds of approval cards the owner answers.
_APPROVAL_ROUNDS = 3


def _quiet_sources() -> list[FakeMcpService]:
    """Gmail, a calendar and Slack, each connected and with nothing new."""
    return [
        FakeMcpService(
            id="gmail",
            title="Gmail",
            description="Canned mailbox for the journeys suite",
            tools={
                "gmail_search": [FakeMcpRule({"messages": []})],
                "gmail_message_get": [FakeMcpRule({})],
            },
        ),
        FakeMcpService(
            id="calendar",
            title="Calendar",
            description="Canned calendar for the journeys suite",
            tools={"calendar_event_list": [FakeMcpRule({"items": []})]},
        ),
        FakeMcpService(
            id="slack",
            title="Slack",
            description="Canned Slack workspace for the journeys suite",
            tools={
                "slack_read_api_call": [
                    FakeMcpRule({"ok": True, "messages": [], "channels": [], "has_more": False})
                ]
            },
        ),
    ]


def _automations(stack: AgentStack) -> list[dict[str, Any]]:
    response = stack.client(OWNER).get("/v1/scheduled-tasks")
    assert response.status_code == 200, response.text
    return [
        task
        for task in response.json()["scheduled_tasks"]
        if task.get("project_id") == stack.agent_id
    ]


def _named(text: str) -> set[str]:
    return {source for source, words in _SOURCE_WORDS.items() if words.search(text)}


def test_a_new_agents_sweep_names_its_real_sources_and_how_to_stop_it(
    gateway: ModelGateway, tmp_path: Path
) -> None:
    with agent_stack(
        tmp_path, gateway, {"owner": OWNER}, agent_name=None, mcp_services=_quiet_sources()
    ) as stack:
        chat = stack.chat(OWNER)
        turns = [stack.send(OWNER, chat, _ASK)]
        for _ in range(_APPROVAL_ROUNDS):
            if not turns[-1].approvals:
                break
            turns.append(stack.approve(OWNER, chat, turns[-1]))
        said = stack.session_text(OWNER, chat)
        print(f"[journey] chat text: {said!r}", flush=True)

        sweeps = [task for task in _automations(stack) if task["name"] == SWEEP_AUTOMATION_NAME]
        # The case is about what a started sweep is announced with; this ask starts one.
        assert sweeps, f"no sweep was started; automations: {_automations(stack)}"
        reads = set(sweeps[0].get("mcp_services") or []) & set(_SOURCE_WORDS)
        print(f"[journey] sweep reads: {sorted(reads)}", flush=True)
        # All three are connected, and a sweep reads every connected source.
        assert reads == set(_SOURCE_WORDS), f"the sweep reads only {sorted(reads)}: {sweeps[0]}"

        # Everything the chat says it will check is something the sweep really reads.
        claimed = _named(said)
        assert claimed <= reads, (
            f"the chat names {sorted(claimed - reads)}, which the sweep doesn't read: {said!r}"
        )
        # One line names every source read, how often, and how to turn it off.
        reply = "\n".join(turn.text for turn in turns)
        announced = [
            line
            for line in reply.splitlines()
            if reads <= _named(line) and _INTERVAL.search(line) and _OFF_SWITCH.search(line)
        ]
        assert announced, (
            f"no line names all of {sorted(reads)}, the interval and how to turn it off: {reply!r}"
        )
