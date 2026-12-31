"""Journeys: a task the agent hands to its own workers gets a check-in on what's new.

A person asks the agent in chat for a multi-part task its workers would take on. The hand-off
says it will check in, and its check-in schedule exists. Once a part finishes, a fire of that
schedule wakes the chat once, and the agent says what's new. A second fire with nothing new is
skipped, and the chat hears nothing more.

Runs on the real server, host and Claude Code on the app's model. Checks read the API state
(the receipt, the schedule, its runs, the task's recorded check-in state) and the chat's
messages, never the model's wording; the one wording check is a loose keyword match.
"""

from __future__ import annotations

import json
import re
import time
from typing import Any

from tests.e2e.journeys.conftest import OWNER
from tests.e2e.learning._stack import TASK_TIMEOUT_S, AgentStack, assistant_text

#: The ticket label whose value is the task's check-in schedule id.
_CHECK_IN_LABEL = "omni-check-in"
#: The rule a check-in fires on: every 15 minutes.
_CHECK_IN_RRULE = "FREQ=MINUTELY;INTERVAL=15"
#: The hand-off reply the receipt carries, as the app words it.
_HAND_OFF_LINE = "I'll check in every 15 minutes with what's new."
_FINISHED_RUN = ("succeeded", "failed", "skipped")
#: How long a fire's run may take to finish.
_RUN_S = 300.0
_POLL_S = 5.0

#: One task in parts, asked the way a person would hand it off. The last part waits on the
#: person's answer, which the test never gives, so the task (and its check-in) stays open
#: across both fires instead of closing seconds after its quick parts finish.
_ASK = (
    "Please take this on as one background task with four parts, and have your team split "
    "it up: write the word alpha to notes/one.txt, write beta to notes/two.txt, write gamma "
    "to notes/three.txt, and last, write notes/summary.txt under a title I pick. For that "
    "last part, ask me which title to use and wait for my answer before writing it. File it "
    "as a single task, not four, and keep me posted as the parts finish."
)


def _progress(message: str) -> None:
    print(f"[journey] {message}", flush=True)


def _field(item: dict[str, Any], key: str) -> Any:
    """A session item's field, whether the item carries it at the top or under ``data``."""
    data = item.get("data") if isinstance(item.get("data"), dict) else {}
    return item.get(key) if item.get(key) is not None else data.get(key)


def _chat_items(agent: AgentStack, chat: str) -> list[dict[str, Any]]:
    response = agent.client(OWNER).get(f"/v1/sessions/{chat}")
    assert response.status_code == 200, response.text
    return list(response.json().get("items", []))


def _receipts(agent: AgentStack, chat: str) -> list[dict[str, Any]]:
    """The receipts the chat's ``omni_task_record`` calls returned, oldest first."""
    items = _chat_items(agent, chat)
    call_ids = {
        str(_field(item, "call_id"))
        for item in items
        if item.get("type") == "function_call"
        and str(_field(item, "name") or "").endswith("omni_task_record")
    }
    receipts = []
    for item in items:
        if (
            item.get("type") != "function_call_output"
            or str(_field(item, "call_id")) not in call_ids
        ):
            continue
        receipts.extend(_receipt_bodies(str(_field(item, "output") or "")))
    return receipts


def _receipt_bodies(output: str) -> list[dict[str, Any]]:
    """The receipt dicts in a tool output.

    An MCP tool's output is stored as the JSON of its content blocks
    (``[{"type": "text", "text": "{...}"}]``); a native tool's is the receipt itself.
    """
    try:
        body = json.loads(output)
    except json.JSONDecodeError:
        return []
    if isinstance(body, dict):
        return [body]
    found: list[dict[str, Any]] = []
    for block in body if isinstance(body, list) else []:
        if not isinstance(block, dict) or block.get("type") != "text":
            continue
        try:
            inner = json.loads(str(block.get("text") or ""))
        except json.JSONDecodeError:
            continue
        if isinstance(inner, dict):
            found.append(inner)
    return found


def _label_value(ticket: dict[str, Any], key: str) -> str | None:
    for label in ticket.get("labels") or []:
        if label.get("key") == key:
            return str(label.get("value"))
    return None


def _schedule(agent: AgentStack, schedule_id: str) -> dict[str, Any] | None:
    """The scheduled task *schedule_id* as the owner's list reads it, or ``None``."""
    response = agent.client(OWNER).get("/v1/scheduled-tasks", params={"kind": "all"})
    assert response.status_code == 200, response.text
    for task in response.json().get("scheduled_tasks", []):
        if task.get("id") == schedule_id:
            return dict(task)
    return None


def _runs(agent: AgentStack, schedule_id: str) -> list[dict[str, Any]] | None:
    """The schedule's runs, or ``None`` once the schedule is gone (it ends with its task)."""
    response = agent.client(OWNER).get(
        f"/v1/scheduled-tasks/{schedule_id}/runs", params={"limit": 50}
    )
    if response.status_code == 404:
        return None
    assert response.status_code == 200, response.text
    return list(response.json()["runs"])


def _fire(agent: AgentStack, schedule_id: str) -> dict[str, Any]:
    """Run the check-in now, as its 15-minute rule would, and return the run once it ends."""
    runs = _runs(agent, schedule_id)
    if runs is None:
        return _GONE
    known = {run["id"] for run in runs}
    fired = agent.client(OWNER).post(f"/v1/scheduled-tasks/{schedule_id}/run")
    if fired.status_code == 404:
        return _GONE
    assert fired.status_code == 202, fired.text
    deadline = time.monotonic() + _RUN_S
    while time.monotonic() < deadline:
        runs = _runs(agent, schedule_id)
        if runs is None:
            return _GONE
        for run in runs:
            if run["id"] not in known and run["status"] in _FINISHED_RUN:
                return run
        time.sleep(_POLL_S)
    raise AssertionError(f"check-in {schedule_id} run never finished\n{agent.stack.log_tail()}")


#: What ``_fire`` returns when the schedule was deleted, as it is when its task ends.
_GONE: dict[str, Any] = {"status": "gone"}

#: How long to wait for the last part's question before firing anyway.
_ASK_WAIT_S = 600.0


def _wait_for_the_question(agent: AgentStack, ticket_id: str) -> bool:
    """Whether a part of *ticket_id* raised its question within ``_ASK_WAIT_S``.

    Firing only after the question is up keeps the second fire's "nothing new" honest: an
    ask raised between the two fires would rightly be news.
    """
    deadline = time.monotonic() + _ASK_WAIT_S
    while time.monotonic() < deadline:
        for row in _parts(agent, ticket_id):
            if agent.ticket(OWNER, str(row["ticket_id"])).get("ask"):
                return True
        if agent.ticket(OWNER, ticket_id).get("ask"):
            return True
        time.sleep(_POLL_S)
    return False


def _parts(agent: AgentStack, ticket_id: str) -> list[dict[str, Any]]:
    response = agent.client(OWNER).get(
        f"/v1/projects/{agent.project_id}/tickets/{ticket_id}/sub-tasks"
    )
    assert response.status_code == 200, response.text
    return list(response.json().get("data", []))


def _wait_for_a_finished_part(agent: AgentStack, ticket_id: str) -> dict[str, Any]:
    """The first part of *ticket_id* to finish, once one has; the task may not end first."""
    deadline = time.monotonic() + TASK_TIMEOUT_S
    while time.monotonic() < deadline:
        ticket = agent.ticket(OWNER, ticket_id)
        assert ticket.get("completed_at") is None, (
            f"the task {ticket_id} ended before any part finished, so no check-in fired\n"
            f"{agent.stack.log_tail()}"
        )
        done = [row for row in _parts(agent, ticket_id) if row.get("status") == "done"]
        if done:
            return done[0]
        time.sleep(_POLL_S)
    raise AssertionError(f"no part of {ticket_id} finished\n{agent.stack.log_tail()}")


def _check_in_states(agent: AgentStack, ticket_id: str) -> list[dict[str, Any]]:
    """The check-in states recorded on the task, one per check-in message that was posted."""
    found: list[dict[str, Any]] = []
    after: str | None = None
    while True:
        response = agent.client(OWNER).get(
            f"/v1/projects/{agent.project_id}/tickets/{ticket_id}/events",
            params={"limit": 100, **({"after": after} if after else {})},
        )
        assert response.status_code == 200, response.text
        body = response.json()
        for event in body.get("data", []):
            payload = event.get("payload") or {}
            if isinstance(payload, dict) and isinstance(payload.get("omni_check_in"), dict):
                found.append(dict(payload["omni_check_in"]))
        after = body.get("next_cursor")
        if not after:
            return found


def _names_the_part(text: str, title: str) -> bool:
    """Loose keyword check: the message uses a word of the finished part's title."""
    words = {word.lower() for word in re.findall(r"[A-Za-z]{5,}", title)}
    return any(word in text.lower() for word in words)


def test_a_handed_off_task_checks_in_on_what_is_new_and_only_then(agent: AgentStack) -> None:
    chat = agent.chat(OWNER)
    _progress(f"asking the agent for a four-part task in chat {chat}")
    turn = agent.send(OWNER, chat, _ASK)
    assert turn.status == "idle", turn.text

    # The hand-off: the receipt names the check-in, and its schedule exists.
    receipts = _receipts(agent, chat)
    assert receipts, f"the chat recorded no task:\n{turn.text}\n{agent.stack.log_tail()}"
    assert len(receipts) == 1, (
        f"the ask should be filed as one task with parts, not {len(receipts)}: "
        f"{[r.get('reference') for r in receipts]}"
    )
    receipt = receipts[0]
    ticket_id = str(receipt["id"])
    assert "check_in" in receipt, f"the hand-off made no check-in: {receipt}"
    check_in_id = str(receipt["check_in"]["id"])
    assert receipt.get("reply", "").endswith(_HAND_OFF_LINE), receipt
    assert _label_value(agent.ticket(OWNER, ticket_id), _CHECK_IN_LABEL) == check_in_id
    schedule = _schedule(agent, check_in_id)
    assert schedule is not None, f"no check-in schedule {check_in_id} for task {ticket_id}"
    assert schedule.get("rrule") == _CHECK_IN_RRULE, schedule
    _progress(f"task {ticket_id} handed off; check-in schedule {check_in_id} exists")

    # A part finishes; then the check-in fires once and wakes the chat.
    part = _wait_for_a_finished_part(agent, ticket_id)
    child_id = str(part["ticket_id"])
    child_title = str(agent.ticket(OWNER, child_id).get("title") or "")
    asked = _wait_for_the_question(agent, ticket_id)
    _progress(f"part {child_id} ({child_title!r}) finished; question raised={asked}; firing")
    before = len(_chat_items(agent, chat))
    run = _fire(agent, check_in_id)
    assert run is not _GONE, (
        f"task {ticket_id} ended before its check-in could fire, so the wake went untested; "
        f"the last part should have waited on the person's answer\n{agent.stack.log_tail()}"
    )
    assert run["status"] == "succeeded", (run.get("status"), run.get("error_code"), run)

    # The chat gets one new message, saying what's new: the finished part.
    message = agent.wait_turn(OWNER, chat, after=before)
    assert message.text.strip(), f"the check-in posted no message:\n{agent.stack.log_tail()}"
    assert _names_the_part(message.text, child_title), (
        f"the check-in didn't mention {child_title!r}:\n{message.text}"
    )
    states = _check_in_states(agent, ticket_id)
    assert any(child_id in state.get("done", []) for state in states), states
    _progress(f"check-in posted {len(message.text)} chars naming the finished part")

    # Nothing new since: the next fire is skipped and the chat hears nothing more.
    before = len(_chat_items(agent, chat))
    states_before = _check_in_states(agent, ticket_id)
    run = _fire(agent, check_in_id)
    if run is _GONE:
        # The task closed between the fires; its check-in must have gone with it.
        assert agent.ticket(OWNER, ticket_id).get("completed_at") is not None, (
            f"check-in {check_in_id} vanished while task {ticket_id} is still open"
        )
        assert _schedule(agent, check_in_id) is None
        _progress("task ended between fires; its check-in was removed with it")
        return
    assert (run["status"], run.get("error_code")) == ("skipped", "nothing_new"), run
    said = assistant_text(_chat_items(agent, chat)[before:])
    assert not said.strip(), f"the chat was told again with nothing new:\n{said}"
    assert _check_in_states(agent, ticket_id) == states_before
    _progress("second fire with nothing new: skipped as nothing_new, no new message")
