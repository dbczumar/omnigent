"""Journeys: a reply gives the outcome, never the agent's own retries or test setup.

A person asks a new agent to set up a small local repo, and for one ask a weekday check
of it. On the way the agent may hit something it fixes itself and tries again, such as git
not knowing who to commit as on a fresh machine, or a test run of its own. The person
sees what was set up and what's next, never "that failed only because ...; rerunning",
a stand-in folder it made to test with, or a path on the machine.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.e2e.journeys.conftest import OWNER
from tests.e2e.learning._stack import AgentStack, ModelGateway, Turn, agent_stack

_ASKS = {
    "repo-and-weekday-check": (
        "Set up a small local git repo in your workspace and a weekday TODO check."
    ),
    "notes-repo": (
        "Please set up a small local git repo in your workspace called notes, with a first "
        "commit holding a README that says it's for my weekly notes."
    ),
}

#: The agent narrating its own retry or test setup: a rerun, trying again, its first try,
#: a stand-in ("fake", "dummy", "temp") folder or home, why an attempt of its own failed,
#: or git not knowing who to commit as. A plan such as "I'll check again next weekday"
#: isn't a retry.
_OWN_RETRIES = re.compile(
    r"\bre-?(?:run|ran|running|try|trying|tried)\b|\b(?:tried|trying) (?:it )?again\b"
    r"|\b(?:first|second|another) (?:try|attempt)\b"
    r"|\b(?:fake|dummy|scratch|stand-in|throwaway|temp(?:orary)?|test) "
    r"(?:home|folder|directory|dir|env\w*|repo)\b"
    r"|\bfailed (?:only |just )?because\b"
    r"|\b(?:author|committer|git) identity\b|\buser\.(?:name|email)\b",
    re.IGNORECASE,
)
#: A path on the machine, such as where the agent's working folder sits.
_MACHINE_PATH = re.compile(
    r"(?<![\w.])(?:~/|/(?:ephemeral|home|tmp|var|private|workspace|root|mnt|Users|opt)/)"
    r"[^\s`'\")]*"
)

#: Rounds of approval cards the owner answers; making an automation asks for one.
_APPROVAL_ROUNDS = 3


@pytest.fixture
def new_agent(gateway: ModelGateway, tmp_path: Path) -> Iterator[AgentStack]:
    """A new agent with no name or instructions yet, on a fresh machine home."""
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
def test_a_setup_reply_gives_the_outcome_not_its_own_retries(
    new_agent: AgentStack, ask: str, tmp_path: Path
) -> None:
    chat = new_agent.chat(OWNER)
    turns = _say(new_agent, chat, _ASKS[ask])
    calls = [str(call.get("name")) for call in new_agent.tool_calls(OWNER, chat)]
    print(f"[journey] calls: {calls}", flush=True)

    replies = "\n".join(turn.text for turn in turns)
    assert replies.strip(), "the agent never replied"
    retries = [match.group(0) for match in _OWN_RETRIES.finditer(replies)]
    assert not retries, f"the reply narrated the agent's own retries or test setup: {retries}"
    paths = _MACHINE_PATH.findall(replies)
    if str(tmp_path) in replies:
        paths.append(str(tmp_path))
    assert not paths, f"the reply gave the machine's paths: {paths}"
