"""Journeys: a "from now on" said in an agent's chat is kept for that agent only.

A person's preferences are kept per person, per agent. So a preference given in one
agent's chat lands in that agent's preferences entry for the person, never in their
account-wide memory, where every agent would read it. A fresh chat with the same agent
then follows it.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

import pytest

from omnigent.omni_agents.memory import MEMORY_SAVE_FENCE
from tests.e2e.journeys.conftest import OWNER
from tests.e2e.learning._stack import AgentStack, ModelGateway, Turn, agent_stack, entry_text

#: A marker no model would write unprompted, so finding it proves where the save went.
_MARKER = "KIWI-22 done."
#: The marker as written back, with or without its period or exact spacing.
_MARKER_SEEN = re.compile(r"KIWI-22\s+done", re.IGNORECASE)
_PREFERENCE = (
    f'From now on, whenever you give me a list, end it with the line "{_MARKER}" '
    "Please remember that for our chats."
)
_LIST_ASK = "Name three primary colors as a list."
#: Rounds of approval cards the owner answers; a save may ask for one.
_APPROVAL_ROUNDS = 3


@pytest.fixture
def owned_agent(gateway: ModelGateway, tmp_path: Path) -> Iterator[AgentStack]:
    """An agent with only its owner, so the first chat carries no one-time share review."""
    with agent_stack(
        tmp_path, gateway, {"owner": OWNER}, agent_name="Journeys test agent"
    ) as stack:
        yield stack


def _say(agent: AgentStack, session_id: str, text: str) -> list[Turn]:
    """Send *text* as the owner and accept any card the agent shows for it."""
    turns = [agent.send(OWNER, session_id, text)]
    for _ in range(_APPROVAL_ROUNDS):
        if not turns[-1].approvals:
            break
        turns.append(agent.approve(OWNER, session_id, turns[-1]))
    return turns


def _account_wide(agent: AgentStack) -> list[str]:
    """Paths of the owner's own entries outside this agent's subtree that hold the marker."""
    response = agent.client(OWNER).get("/v1/memory/entries")
    assert response.status_code == 200, response.text
    # The stack's owner is new, so one page lists all of their entries; the account-wide
    # preferences entry, where the save used to land, is always read.
    paths = {str(entry["path"]) for entry in response.json()["entries"]} | {"/user/preferences"}
    mine = f"/agents/{agent.project_id}/"
    return [
        path
        for path in sorted(paths)
        if not path.startswith(mine)
        and _MARKER_SEEN.search(entry_text(agent.own_entry(OWNER, path)))
    ]


def test_a_chat_preference_is_saved_for_that_agent_and_followed_in_a_new_chat(
    owned_agent: AgentStack,
) -> None:
    agent = owned_agent
    chat = agent.chat(OWNER)
    turns = _say(agent, chat, _PREFERENCE)
    for turn in turns:
        print(
            f"[journey] turn {turn.status}, {len(turn.approvals)} cards: {turn.text}", flush=True
        )
    calls = [str(call.get("name")) for call in agent.tool_calls(OWNER, chat)]
    print(f"[journey] calls: {calls}", flush=True)
    # A save the chat couldn't place itself comes back as a card; the owner keeps it as theirs.
    for turn in turns:
        for card in agent.save_cards(OWNER, turn.text, MEMORY_SAVE_FENCE):
            kept = agent.choose_memory_save(OWNER, str(card["save"]), "mine")
            print(f"[journey] kept a save card at {kept.get('path')}", flush=True)

    leaked = _account_wide(agent)
    assert not leaked, f"the preference landed outside the agent's own entry: {leaked}"
    saved = agent.preferences(OWNER)
    assert _MARKER_SEEN.search(saved), (
        f"not saved to the agent's preferences: {saved!r}; mandate: {agent.mandate()!r}"
    )

    later = agent.chat(OWNER)
    reply = agent.send(OWNER, later, _LIST_ASK).text
    print(f"[journey] new chat: {reply}", flush=True)
    assert _MARKER_SEEN.search(reply), f"a new chat didn't follow the saved preference: {reply!r}"
