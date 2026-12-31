"""Journey: a task's finished step and its waiting step both reach the chat that recorded it.

A person asks the agent in chat for a two-step task. The first step finishes; the second
asks the person a question and waits. Within a couple of minutes of the board showing both,
the chat holds the first step's card, a Waiting-on-you card for the second step's question,
and a count that matches the board (1 of 2). The question is left unanswered.

Runs on the real server, host and Claude Code on the app's model. Checks read the API state
(the receipt, the task's parts, the chat's cards), never the model's wording.
"""

from __future__ import annotations

import time

from tests.e2e.journeys.conftest import OWNER
from tests.e2e.journeys.test_task_cards import (
    _cards_in,
    _chat_items,
    _counted,
    _parts,
    _progress,
    _the_receipt,
    _wait_for_an_ask,
)
from tests.e2e.learning._stack import TASK_TIMEOUT_S, AgentStack

_POLL_S = 5.0
#: How long the chat may lag the board once it shows a step done and a step waiting.
_CHAT_LAG_S = 180.0

#: Two steps: the first writes a file, the second asks the person a question and waits.
_TWO_STEPS = (
    "Please take this on as one background task with two steps, and have your team split "
    "it up: first write the word alpha to notes/one.txt; then, for the second step, ask me "
    "which title notes/two.txt should have and wait for my answer before writing it. Don't "
    "pick a title yourself; the question must come to me. Finish the first step without "
    "waiting for that answer. File it as a single task, not two, and keep me posted as the "
    "steps finish."
)


def _board_shows_both(agent: AgentStack, ticket_id: str, asker_id: str) -> tuple[int, int]:
    """Wait until a counted step is done and the asking step still waits; return the board's
    (done, total)."""
    deadline = time.monotonic() + TASK_TIMEOUT_S
    while time.monotonic() < deadline:
        parts = _counted(_parts(agent, ticket_id))
        done = [part for part in parts if part.get("status") == "done"]
        asking = [part for part in parts if str(part.get("ticket_id")) == asker_id]
        # A question the task asked itself, rather than its step, still leaves it waiting.
        still_asking = asker_id == ticket_id or (asking and asking[0].get("status") != "done")
        if done and still_asking:
            return len(done), len(parts)
        time.sleep(_POLL_S)
    raise AssertionError(
        f"the board never showed a step done beside the waiting step\n{agent.stack.log_tail()}"
    )


def test_a_finished_step_and_a_waiting_step_both_reach_the_chat(agent: AgentStack) -> None:
    chat = agent.chat(OWNER)
    _progress(f"asking the agent for a two-step task in chat {chat}")
    turn = agent.send(OWNER, chat, _TWO_STEPS)
    assert turn.status == "idle", turn.text
    ticket_id = str(_the_receipt(agent, chat, turn.text)["id"])

    asker = _wait_for_an_ask(agent, chat, ticket_id)
    done, total = _board_shows_both(agent, ticket_id, asker.ticket_id)
    _progress(f"board shows {done} of {total} done and {asker.ticket_id} waiting")
    assert (done, total) == (1, 2), (done, total)

    deadline = time.monotonic() + _CHAT_LAG_S
    cards = []
    while time.monotonic() < deadline:
        cards = _cards_in(_chat_items(agent, chat), ticket_id)
        finished = [
            found
            for found in cards
            if found.card.get("state") in ("progress", "done") and found.card.get("done") == done
        ]
        waiting = [
            found
            for found in cards
            if found.card.get("state") == "waiting"
            and (found.card.get("ask") or {}).get("ticket_id") == asker.ticket_id
        ]
        latest = cards[-1].card if cards else {}
        if finished and waiting and (latest.get("done"), latest.get("total")) == (done, total):
            _progress("the chat shows the step's card, the Waiting card and 1 of 2")
            return
        time.sleep(_POLL_S)
    seen = [
        (found.card.get("state"), found.card.get("done"), found.card.get("total"))
        for found in cards
    ]
    raise AssertionError(
        f"within {_CHAT_LAG_S:.0f}s the chat didn't match the board ({done} of {total}, "
        f"{asker.ticket_id} waiting): {seen}\n{agent.stack.log_tail()}"
    )
