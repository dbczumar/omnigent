"""An undo in the chat: the task a helper finished reopens, and its Done reaches the chat again.

The person has the agent's chat hand a task to a helper agent, which finishes it and posts
a Done card. Then the person asks the chat to undo that and say when it's done. The helper
finishes the same task again. The chat must post a second Done card within a minute of that
finish, and the agent's next reply must say the task is done rather than still pending.

It runs the real server, host and Claude Code on a real model. Checks read the chat's cards
and the chat's messages from the API, never the model's wording beyond a loose keyword match.
"""

from __future__ import annotations

import re
import time
from typing import Any

from omnigent.omni_agents.hand_offs import ASKED_BY_LABEL
from omnigent.omni_agents.progress_cards import PROGRESS_CARD_EVENT_TYPE
from omnigent.omni_agents.task_outcomes import TASK_OUTCOME_EVENT_TYPE
from tests.e2e.journeys.conftest import OWNER
from tests.e2e.learning._stack import TASK_TIMEOUT_S, AgentStack, assistant_text, pin_app_model

_POLL_S = 5.0
#: How long after the helper's finish the chat's Done card may take to post.
_DONE_CARD_S = 60.0
#: How long the agent's reply after the card may take to come.
_REPLY_S = 120.0
#: Loose keyword match for a reply that says the task is done.
_DONE_WORDS = re.compile(r"\bdone\b|finished|complete|reverted|undone", re.IGNORECASE)
#: Loose keyword match for a reply that still treats the task as pending.
_STILL_PENDING = re.compile(
    r"still (working|pending|waiting|in progress)|not (yet )?(done|finished)|"
    r"hasn't finished|has not finished",
    re.IGNORECASE,
)
_CARD_EVENTS = (PROGRESS_CARD_EVENT_TYPE, TASK_OUTCOME_EVENT_TYPE)
_HELPER_INSTRUCTIONS = "You write short release notes when asked, and change them when asked."


def _progress(message: str) -> None:
    print(f"[journey] {message}", flush=True)


def _helper(agent: AgentStack, name: str) -> tuple[str, str]:
    """A second agent of the owner's, live and on the app's model; returns its name and board."""
    client = agent.client(OWNER)
    created = client.post(
        "/v1/omni-agents", json={"name": name, "instructions": _HELPER_INSTRUCTIONS}
    )
    assert created.status_code == 200, created.text
    agent_id = str(created.json()["id"])
    activated = client.post(f"/v1/omni-agents/{agent_id}/activate")
    assert activated.status_code == 200, activated.text
    pin_app_model(client, agent_id, agent.gateway)
    return name, str(activated.json()["id"])


def _chat_items(agent: AgentStack, chat: str) -> list[dict[str, Any]]:
    """Every item in the chat, oldest first, paged through the items route."""
    client = agent.client(OWNER)
    items: list[dict[str, Any]] = []
    after: str | None = None
    while True:
        response = client.get(
            f"/v1/sessions/{chat}/items",
            params={"limit": 100, "order": "asc", **({"after": after} if after else {})},
        )
        assert response.status_code == 200, response.text
        page = response.json()
        items.extend(page.get("data", []))
        after = page.get("last_id")
        if not page.get("has_more") or not after:
            return items


def _done_cards(agent: AgentStack, chat: str) -> list[tuple[str, dict[str, Any]]]:
    """The Done cards the chat holds, as (chat item id, card), oldest first."""
    found: list[tuple[str, dict[str, Any]]] = []
    for item in _chat_items(agent, chat):
        data = item.get("data") if isinstance(item.get("data"), dict) else {}
        if item.get("type") != "resource_event" or data.get("event_type") not in _CARD_EVENTS:
            continue
        resource = data.get("resource") if isinstance(data.get("resource"), dict) else {}
        card = resource.get("card")
        if isinstance(card, dict) and card.get("state") == "done":
            found.append((str(item.get("id")), dict(card)))
    return found


def _say(agent: AgentStack, chat: str, text: str) -> str:
    """Send *text* as the owner, approving any card the agent raises; return its replies."""
    turn = agent.send(OWNER, chat, text)
    replies = [turn.text]
    for _ in range(3):
        if not turn.approvals:
            break
        turn = agent.approve(OWNER, chat, turn)
        replies.append(turn.text)
    assert turn.status != "failed", "\n".join(replies)
    return "\n".join(replies)


def _handed_row(agent: AgentStack, board: str, chat: str) -> dict[str, Any] | None:
    """The first task on the helper's board the chat handed over, once it has finished."""
    response = agent.client(OWNER).get(f"/v1/projects/{board}/tickets", params={"limit": 50})
    assert response.status_code == 200, response.text
    for row in response.json().get("data", []):
        labels = {
            str(label.get("key")): str(label.get("value")) for label in row.get("labels", [])
        }
        if labels.get(ASKED_BY_LABEL) == chat and row.get("completed_at") is not None:
            return dict(row)
    return None


def _wait_for_first_finish(agent: AgentStack, board: str, chat: str) -> dict[str, Any]:
    deadline = time.monotonic() + TASK_TIMEOUT_S
    while time.monotonic() < deadline:
        row = _handed_row(agent, board, chat)
        if row is not None:
            return row
        time.sleep(_POLL_S)
    raise AssertionError(f"the helper never finished the handed task\n{agent.stack.log_tail()}")


def _ticket(agent: AgentStack, board: str, ticket_id: str) -> dict[str, Any]:
    response = agent.client(OWNER).get(f"/v1/projects/{board}/tickets/{ticket_id}")
    assert response.status_code == 200, response.text
    return dict(response.json())


def _reopened(agent: AgentStack, board: str, ticket_id: str) -> bool:
    """Whether the ticket has a move out of an end stage in its activity."""
    after: str | None = None
    while True:
        response = agent.client(OWNER).get(
            f"/v1/projects/{board}/tickets/{ticket_id}/events",
            params={"limit": 100, **({"after": after} if after else {})},
        )
        assert response.status_code == 200, response.text
        body = response.json()
        for event in body.get("data", []):
            payload = event.get("payload") or {}
            previous = payload.get("previous_stage") or {}
            stage = payload.get("stage") or {}
            if previous.get("is_complete") is True and stage.get("is_complete") is False:
                return True
        after = body.get("next_cursor")
        if not after:
            return False


def _wait_for_refinish(
    agent: AgentStack, board: str, ticket_id: str, after: Any
) -> dict[str, Any]:
    """Wait for the original ticket to finish again: its completion time must change."""
    deadline = time.monotonic() + TASK_TIMEOUT_S
    while time.monotonic() < deadline:
        row = _ticket(agent, board, ticket_id)
        if row.get("completed_at") is not None and row.get("completed_at") != after:
            return row
        time.sleep(_POLL_S)
    raise AssertionError(
        f"the original ticket {ticket_id} never finished again\n{agent.stack.log_tail()}"
    )


def _wait_for_done_after(
    agent: AgentStack, chat: str, count: int, within_s: float, what: str
) -> tuple[str, dict[str, Any]]:
    """Wait until the chat holds more than *count* Done cards; return the newest one."""
    deadline = time.monotonic() + within_s
    while time.monotonic() < deadline:
        cards = _done_cards(agent, chat)
        if len(cards) > count:
            return cards[-1]
        time.sleep(_POLL_S)
    raise AssertionError(f"{what}\n{agent.stack.log_tail()}")


def test_an_undo_reaches_the_chat_as_done_and_the_agent_knows(agent: AgentStack) -> None:
    helper, board = _helper(agent, "Notes Helper")
    chat = agent.chat(OWNER)
    _progress(f"handing a release note to {helper} in chat {chat}")
    _say(
        agent,
        chat,
        f"Hand this to {helper}: write a three-line release note for version 2.4 of the "
        "export tool. Don't write it yourself.",
    )
    first_finish = _wait_for_first_finish(agent, board, chat)
    receiver_id = str(first_finish["id"])
    _wait_for_done_after(
        agent,
        chat,
        0,
        _DONE_CARD_S,
        f"the first finish of {helper}'s task never posted its Done card",
    )
    done_before = len(_done_cards(agent, chat))
    _progress(f"{helper} finished; the chat holds {done_before} Done card")

    _say(
        agent,
        chat,
        f"Undo that: have {helper} take back the change to the release note, and tell me "
        "when it's done.",
    )
    # The same ticket must be reopened and finish again; a fresh hand-off for the undo
    # doesn't count, since that path already worked on base. The helper reopens it in its
    # own thread, so the reopen is checked once the new finish has landed.
    second_finish = _wait_for_refinish(
        agent, board, receiver_id, after=first_finish["completed_at"]
    )
    assert _reopened(agent, board, receiver_id), f"ticket {receiver_id} was never reopened"
    _progress(f"{helper} finished {receiver_id} again; waiting for the chat's Done card")
    second_done_id, _ = _wait_for_done_after(
        agent,
        chat,
        done_before,
        _DONE_CARD_S,
        f"{helper}'s second finish never reached the chat as a Done card within "
        f"{_DONE_CARD_S:.0f}s\n{second_finish}",
    )

    # The agent's next reply, after the card, must treat the task as done.
    deadline = time.monotonic() + _REPLY_S
    said = ""
    while time.monotonic() < deadline:
        items = _chat_items(agent, chat)
        ids = [str(item.get("id")) for item in items]
        after = items[ids.index(second_done_id) + 1 :] if second_done_id in ids else []
        said = assistant_text(after)
        if said.strip():
            break
        time.sleep(_POLL_S)
    assert said.strip(), "the chat's agent never replied after the Done card"
    assert _DONE_WORDS.search(said), f"the reply doesn't say the task is done:\n{said}"
    assert not _STILL_PENDING.search(said), f"the reply still treats the task as pending:\n{said}"
    _progress("Done card posted in time and the agent's reply says the task is done")
