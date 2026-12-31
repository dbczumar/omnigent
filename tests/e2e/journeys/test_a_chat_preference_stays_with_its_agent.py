"""Journeys: a "from now on" said in an agent's chat is kept for that agent only.

A person's preferences are kept per person, per agent. So a preference given in one
agent's chat lands in that agent's preferences entry for the person, never in their
account-wide memory, where every agent would read it. A fresh chat with the same agent
then follows it.
"""

from __future__ import annotations

from tests.e2e.journeys.conftest import OWNER
from tests.e2e.learning._stack import AgentStack, Turn, entry_text

#: A marker no model would write unprompted, so finding it proves where the save went.
_MARKER = "KIWI-22 done."
_PREFERENCE = (
    f'From now on, whenever you give me a list, end it with the line "{_MARKER}" '
    "Please remember that for our chats."
)
_LIST_ASK = "Name three primary colors as a list."
#: Rounds of approval cards the owner answers; a save may ask for one.
_APPROVAL_ROUNDS = 3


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
        if not path.startswith(mine) and _MARKER in entry_text(agent.own_entry(OWNER, path))
    ]


def test_a_chat_preference_is_saved_for_that_agent_and_followed_in_a_new_chat(
    agent: AgentStack,
) -> None:
    chat = agent.chat(OWNER)
    turns = _say(agent, chat, _PREFERENCE)
    for turn in turns:
        print(
            f"[journey] turn {turn.status}, {len(turn.approvals)} cards: {turn.text}", flush=True
        )
    calls = [str(call.get("name")) for call in agent.tool_calls(OWNER, chat)]
    print(f"[journey] calls: {calls}", flush=True)

    leaked = _account_wide(agent)
    assert not leaked, f"the preference landed outside the agent's own entry: {leaked}"
    saved = agent.preferences(OWNER)
    assert _MARKER in saved, f"not saved to the agent's preferences: {saved!r}"

    later = agent.chat(OWNER)
    reply = agent.send(OWNER, later, _LIST_ASK).text
    print(f"[journey] new chat: {reply}", flush=True)
    assert _MARKER in reply, f"a new chat didn't follow the saved preference: {reply!r}"
