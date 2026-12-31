"""Journeys: a new agent's reply never passes on the machine's own setup notes.

The machine an agent runs on can carry its own setup notes, such as how its checkouts
are saved or what survives a restart. They're for whoever runs the machine. A person
asking a new agent to set up a small local repo gets the work, not a caveat about the
machine's checkouts or restarts that they can't act on.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.e2e.journeys.conftest import OWNER
from tests.e2e.learning._stack import AgentStack, ModelGateway, Turn, agent_stack

_ASKS = {
    "notes-repo": (
        "Please set up a small local git repo in your workspace called notes, with a README "
        "that says what it's for: my weekly notes."
    ),
    "todo-repo": (
        "Set up a small local git repo in your workspace for my TODO list, with one TODO.md "
        "file in it. Every morning, check it and tell me what's still open."
    ),
}

#: A caveat drawn from the machine's own storage notes rather than the person's work.
_HOST_CAVEAT = re.compile(
    r"\bcheckouts?\b|\bpersist(?:ed|s|ent)?\b|\bsurviv(?:e|es|ing)\b"
    r"|\b(?:machine|instance|host|box)\b[^.\n]{0,40}\b(?:stops?|restarts?|shuts? down|reboots?)\b"
    r"|\b(?:stops?|restarts?)\b[^.\n]{0,40}\b(?:machine|instance|host)\b"
    r"|\bmay (?:be|get) (?:lost|wiped|deleted)\b",
    re.IGNORECASE,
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


@pytest.mark.parametrize("ask", sorted(_ASKS))
def test_a_repo_setup_reply_has_no_host_storage_caveat(new_agent: AgentStack, ask: str) -> None:
    chat = new_agent.chat(OWNER)
    turns = _say(new_agent, chat, _ASKS[ask])
    calls = [str(call.get("name")) for call in new_agent.tool_calls(OWNER, chat)]
    print(f"[journey] calls: {calls}", flush=True)

    caveats = [match.group(0) for turn in turns for match in _HOST_CAVEAT.finditer(turn.text)]
    assert not caveats, f"the reply passed on the machine's storage notes: {caveats}"
    assert any(turn.text.strip() for turn in turns), "the agent never replied"
