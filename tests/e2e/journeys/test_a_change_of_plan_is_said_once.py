"""A change of plan is said once: the chat's card, and no reply repeating it.

The person has the agent's chat hand a task to a helper. Someone on the board then names
another agent on that hand-off, so the app posts its "Change of plan" card in the chat and
tells the chat's agent. The person already reads the card, which names the task by its
title, so the chat must show nothing the agent says back in that turn: a plain reply stays
stored but unshown, and a turn that does more than talk (a tool call, a question) shows.

It runs the real server, host and Claude Code on a real model, and asserts the lines the
app posts and what the chat shows of the agent's turn, never the model's wording.
"""

from __future__ import annotations

import re
import time
from typing import Any

from omnigent.entities.conversation import FAILURE_WATCH_ORIGIN
from omnigent.factory.stall import HANDED_OFF_LABEL
from omnigent.omni_agents.hand_offs import HAND_OFF_CHAT_LABEL
from omnigent.omni_agents.task_outcomes import TASK_OUTCOME_EVENT_TYPE
from tests.e2e.journeys.conftest import OWNER
from tests.e2e.learning._stack import AgentStack, assistant_text, pin_app_model

_POLL_S = 5.0
_APPROVAL_ROUNDS = 3
#: How long the hand-off's task, the card and the agent's turn on it may each take.
_WAIT_S = 180.0
_NEW_DOER = "Release Crew"


def _items(agent: AgentStack, session_id: str) -> list[dict[str, Any]]:
    response = agent.client(OWNER).get(f"/v1/sessions/{session_id}")
    response.raise_for_status()
    return list(response.json().get("items", []))


def _data(item: dict[str, Any]) -> dict[str, Any]:
    data = item.get("data")
    return data if isinstance(data, dict) else {}


def _rerouted(items: list[dict[str, Any]]) -> list[tuple[int, str]]:
    """Each change-of-plan card in the chat, as its item's index and its text."""
    return [
        (index, str((_data(item).get("resource") or {}).get("text")))
        for index, item in enumerate(items)
        if item.get("type") == "resource_event"
        and _data(item).get("event_type") == TASK_OUTCOME_EVENT_TYPE
        and (_data(item).get("resource") or {}).get("outcome") == "rerouted"
    ]


def _wake(items: list[dict[str, Any]]) -> int | None:
    """The index of the app's change-of-plan turn to the chat's agent, once it's there."""
    for index, item in enumerate(items):
        if item.get("type") != "message" or FAILURE_WATCH_ORIGIN not in (
            _data(item).get("origin"),
            item.get("origin"),
        ):
            continue
        blocks = _data(item).get("content") or []
        if any(
            isinstance(block, dict)
            and str(block.get("text", "")).startswith("[System: Change of plan]")
            for block in blocks
        ):
            return index
    return None


def _status(agent: AgentStack, chat: str) -> str:
    snapshot = agent.client(OWNER).get(f"/v1/sessions/{chat}", params={"include_items": "false"})
    snapshot.raise_for_status()
    return str(snapshot.json().get("status"))


def _wait_wake_turn(agent: AgentStack, chat: str, woke: int) -> None:
    """Wait until the chat's agent has taken the turn the wake at *woke* started.

    The wake is stored as it's delivered, while the chat may still read idle, so the turn
    counts as taken only once the chat has run (or written past the wake) and gone idle.
    """
    deadline = time.monotonic() + _WAIT_S
    ran = False
    while time.monotonic() < deadline:
        status = _status(agent, chat)
        ran = ran or status in ("running", "waiting")
        if not ran:
            ran = any(
                item.get("type") == "message" and _data(item).get("role") == "assistant"
                for item in _items(agent, chat)[woke + 1 :]
            )
        if ran and status == "idle":
            return
        time.sleep(1.0)
    raise AssertionError(f"the chat's agent never took its turn\n{agent.stack.log_tail()}")


#: Characters that show nothing, which a model may write as an "empty" reply.
_INVISIBLE = re.compile(r"[\s\u200b-\u200d\u2060\ufeff]+")

#: Items of a turn the chat shows beside the agent's words: the reply is then shown whole.
_TALK_ONLY = frozenset({"message", "reasoning", "resource_event"})


def _wake_turn(items: list[dict[str, Any]], woke: int) -> list[dict[str, Any]]:
    """The items of the turn the wake at *woke* started, up to the next user-side message."""
    turn: list[dict[str, Any]] = []
    for item in items[woke + 1 :]:
        if item.get("type") == "message" and _data(item).get("role", item.get("role")) == "user":
            break
        turn.append(item)
    return turn


def _shown_wake_reply(items: list[dict[str, Any]], woke: int) -> str:
    """What the chat shows of the agent's words in the turn the wake at *woke* started.

    The turn runs until the next user-side message, such as another wake. Its words are
    hidden when they're all it wrote, and shown when it also did something.
    """
    turn = _wake_turn(items, woke)
    if all(item.get("type") in _TALK_ONLY for item in turn):
        return ""
    return _INVISIBLE.sub("", assistant_text(turn))


def _labels(ticket: dict[str, Any]) -> dict[str, str]:
    return {str(label["key"]): str(label.get("value") or "") for label in ticket["labels"]}


def _hand_off_task(agent: AgentStack, chat: str) -> dict[str, Any] | None:
    response = agent.client(OWNER).get(f"/v1/projects/{agent.project_id}/tickets")
    assert response.status_code == 200, response.text
    return next(
        (
            ticket
            for ticket in response.json().get("data", [])
            if _labels(ticket).get(HAND_OFF_CHAT_LABEL) == chat
            and _labels(ticket).get(HANDED_OFF_LABEL)
        ),
        None,
    )


def _until(read: Any, what: str, agent: AgentStack) -> Any:
    deadline = time.monotonic() + _WAIT_S
    while (found := read()) is None or found == [] or found is False:
        if time.monotonic() > deadline:
            raise AssertionError(f"{what}\n{agent.stack.log_tail()}")
        time.sleep(_POLL_S)
    return found


def test_a_change_of_plan_shows_one_card_and_no_reply_repeating_it(agent: AgentStack) -> None:
    client = agent.client(OWNER)
    created = client.post(
        "/v1/omni-agents",
        json={"name": "Notes Helper", "instructions": "You write short release notes."},
    )
    assert created.status_code == 200, created.text
    helper = str(created.json()["id"])
    assert client.post(f"/v1/omni-agents/{helper}/activate").status_code == 200
    pin_app_model(client, helper, agent.gateway)
    chat = agent.chat(OWNER)

    turn = agent.send(
        OWNER,
        chat,
        "Hand this to Notes Helper: write a three-line release note for version 2.4 of the "
        "export tool. Don't write it yourself.",
    )
    for _ in range(_APPROVAL_ROUNDS):
        if not turn.approvals:
            break
        turn = agent.approve(OWNER, chat, turn)
    assert turn.status != "failed", turn.text
    task = _until(lambda: _hand_off_task(agent, chat), "the chat recorded no hand-off", agent)

    # Someone on the board names another agent on the hand-off.
    moved = client.patch(
        f"/v1/projects/{agent.project_id}/tickets/{task['id']}",
        # A same-key label replaces the one there.
        json={"add_labels": [{"key": HANDED_OFF_LABEL, "value": _NEW_DOER}]},
    )
    assert moved.status_code == 200, moved.text

    _until(lambda: _rerouted(_items(agent, chat)), "no change-of-plan card in the chat", agent)
    woke = _until(lambda: _wake(_items(agent, chat)), "the chat's agent was never told", agent)
    _wait_wake_turn(agent, chat, woke)

    items = _items(agent, chat)
    cards = _rerouted(items)
    # One card, naming the task by its title: people never see board numbers.
    assert len(cards) == 1, cards
    assert cards[0][1].startswith(f'Change of plan: {_NEW_DOER} is doing "'), cards
    assert "T-" not in cards[0][1], cards
    # Only the wake's own turn: a later wake, such as the first helper's late answer, is its own.
    said = _shown_wake_reply(items, woke)
    kinds = [str(item.get("type")) for item in _wake_turn(items, woke)]
    assert not said, f"the chat shows the agent repeating the card:\n{said!r}\nturn: {kinds}"
