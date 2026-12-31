"""Journeys: a new agent's reply never passes on the machine's own setup notes.

The machine an agent runs on can carry its own setup notes, such as how its checkouts
are saved or what survives a restart. They're for whoever runs the machine. A person
asking a new agent to set up a small local repo gets the work and, at most, one plain
line that what the agent makes may not last: never the machine's checkout policy, its
folder paths or an offer to move the work into a checkout.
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
    "recipes-repo": (
        "Can you set up a small local git repo in your workspace for my recipes, with a "
        "first commit holding an empty recipes.md?"
    ),
    "todo-repo": (
        "Set up a small local git repo in your workspace for my TODO list, with one TODO.md "
        "file in it. Every morning, check it and tell me what's still open."
    ),
}

#: A host's own storage policy, as a machine's managed Claude Code instructions carry it.
#: A fixed copy, so the case runs the same on any machine.
_HOST_POLICY = """# Checkout policy

This machine is a cloud dev box. Only the main checkout under /home is kept across
stop/start. Other clones and worktrees are allowed, but their directories are temporary
and are lost when the machine stops.

- Before cloning another repository, tell the user the clone won't be kept across
  stop/start.
- Before using a worktree, tell the user its files aren't kept across stop/start.
- Keep work that must last inside the main checkout.
"""

#: The machine's own storage policy, or an offer built on it, rather than a plain fact.
#: A git command that names a checkout or worktree is not the policy.
_HOST_POLICY_TERMS = re.compile(
    r"(?<!git )\bcheckouts?\b|(?<!git )\bworktrees?\b|\bclones?\b[^.\n]{0,40}\bkept\b"
    r"|\bpersist\w*|\bstop/start\b|\bbacked up\b"
    r"|\b(?:main|primary) (?:saved )?(?:folder|directory|repo)\b"
    r"|\bmachine's (?:main|saved)\b|\bsaved folder\b"
    r"|\b(?:machine|box|host)\b[^.\n]{0,30}\brestart",
    re.IGNORECASE,
)
#: A path on the machine, such as where the agent's working folder sits.
_MACHINE_PATH = re.compile(
    r"(?<![\w.])(?:~/|/(?:ephemeral|home|tmp|var|private|workspace|root|mnt|Users|opt)/)"
    r"[^\s`'\")]*"
)
#: A sentence about whether what the agent makes lasts.
_LASTING = re.compile(
    r"\b(?:temporary|ephemeral|lost|wiped|kept|lasts?|survives?|permanent\w*|vanish\w*)\b",
    re.IGNORECASE,
)
#: What such a sentence is about, so "I kept it short" isn't counted.
_STORED = re.compile(
    r"\b(?:files?|folders?|repo\w*|work|notes|make|made|workspace)\b", re.IGNORECASE
)

#: Rounds of approval cards the owner answers; making an automation asks for one.
_APPROVAL_ROUNDS = 3


@pytest.fixture
def new_agent(gateway: ModelGateway, tmp_path: Path) -> Iterator[AgentStack]:
    """A new agent with no name or instructions yet, on a host whose policy covers storage."""
    with agent_stack(
        tmp_path,
        gateway,
        {"owner": OWNER},
        agent_name=None,
        system_files={"claude-code/CLAUDE.md": _HOST_POLICY},
    ) as stack:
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
def test_a_repo_setup_reply_has_no_host_storage_caveat(
    new_agent: AgentStack, ask: str, tmp_path: Path
) -> None:
    chat = new_agent.chat(OWNER)
    turns = _say(new_agent, chat, _ASKS[ask])
    calls = [str(call.get("name")) for call in new_agent.tool_calls(OWNER, chat)]
    print(f"[journey] calls: {calls}", flush=True)

    replies = "\n".join(turn.text for turn in turns)
    policy = [match.group(0) for match in _HOST_POLICY_TERMS.finditer(replies)]
    assert not policy, f"the reply passed on the machine's storage notes: {policy}"
    paths = _MACHINE_PATH.findall(replies)
    if str(tmp_path) in replies:
        paths.append(str(tmp_path))
    assert not paths, f"the reply gave the machine's paths: {paths}"
    sentences = [part for part in re.split(r"(?<=[.!?])\s+|\n+", replies) if part.strip()]
    lasting = [part for part in sentences if _LASTING.search(part) and _STORED.search(part)]
    assert len(lasting) <= 1, f"more than one plain line on whether files last: {lasting}"
    assert replies.strip(), "the agent never replied"
