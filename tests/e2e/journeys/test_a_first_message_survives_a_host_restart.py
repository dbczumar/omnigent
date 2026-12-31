"""Journeys: a new agent's first message is answered when its host restarts under it.

A person creates an agent and asks it for three small things in their first message. The
host restarts (as an update does) once the chat's runner is up but before Claude has the
message. The agent still answers within 120 s of the send, with no error in the chat.
"""

from __future__ import annotations

import time

import pytest

from tests.e2e.journeys.conftest import OWNER
from tests.e2e.learning._stack import TASK_TIMEOUT_S, AgentStack, _items, assistant_text

#: The bar: a reply, not an error, within 120 s of the send.
_REPLY_WITHIN_S = 120.0
#: How long the chat's runner may take to come online after the send.
_RUNNER_UP_WITHIN_S = 60.0
_POLL_S = 2.0
_REQUEST = (
    "Can you take these off my plate?\n"
    "1. Rewrite this sentence to be clearer: 'The thing we said last week about the plan is "
    "probably still the plan unless it isn't.'\n"
    "2. Make a 4-step checklist for onboarding a new teammate to a small web app repo.\n"
    "3. Give me 3 title options for a short internal post about faster test runs."
)


@pytest.mark.timeout(int(TASK_TIMEOUT_S) + 300)
def test_a_first_message_cut_by_a_host_restart_is_answered_within_two_minutes(
    agent: AgentStack,
) -> None:
    session_id = agent.chat(OWNER)
    client = agent.client(OWNER)
    sent_at = time.monotonic()
    response = client.post(
        f"/v1/sessions/{session_id}/events",
        json={
            "type": "message",
            "data": {"role": "user", "content": [{"type": "input_text", "text": _REQUEST}]},
        },
    )
    assert response.status_code in (200, 202), response.text
    # The host goes away as soon as the chat's runner is up, while Claude is still starting
    # and the message hasn't reached it yet: an update restarting the host does this.
    deadline = time.monotonic() + _RUNNER_UP_WITHIN_S
    while not client.get(f"/v1/sessions/{session_id}").json().get("runner_online"):
        assert time.monotonic() < deadline, (
            f"the chat's runner never came online\n{agent.stack.log_tail()}"
        )
        time.sleep(0.1)
    agent.drop_host(OWNER)
    agent.restart_host(OWNER)

    errors: list[dict[str, object]] = []
    text = ""
    while time.monotonic() - sent_at < _REPLY_WITHIN_S:
        items = _items(client, session_id)
        errors = [item for item in items if item.get("type") == "error"]
        assert not errors, f"the first message failed: {errors}\n{agent.stack.log_tail()}"
        text = assistant_text(items)
        if text.strip():
            break
        time.sleep(_POLL_S)
    print(f"replied after {time.monotonic() - sent_at:.0f}s: {text[:200]!r}")
    assert text.strip(), (
        f"no reply within {_REPLY_WITHIN_S:.0f}s of the send in {session_id}\n"
        f"{agent.stack.log_tail()}"
    )
