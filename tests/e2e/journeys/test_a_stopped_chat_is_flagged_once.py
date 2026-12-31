"""An agent's chat that has stopped on a used-up model budget reaches its owner as one flag.

The owner opens the agent's own chat, the way the app's agent page does, and the model
gateway refuses every request for budget, as it does once the workspace's budget for the
model is spent. Two turns fail that way. Neither is a task's worker, yet within a pass of
the failure watch the owner's Tasks list must have exactly one question under Needs you,
in plain words, naming the budget. A later pass adds none.

The gateway is a loopback stand-in that answers every request with the real gateway's
budget refusal, so the case needs no spent budget and spends nothing. It runs with the
rest of the suite and skips without a real model like it.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from tests._helpers.native_session import create_native_session
from tests.e2e.journeys.conftest import OWNER
from tests.e2e.learning._key_relay import PLACEHOLDER_KEY
from tests.e2e.learning._stack import AgentStack, ModelGateway, agent_stack, assistant_text

_AGENT = "Journeys test agent"
#: The watch's regular pass runs every minute; a few cover a slow first one.
_FLAG_WITHIN_S = 240.0
_QUIET_FOR_S = 90.0
#: A refused turn ends within seconds; this covers a slow runner start.
_TURN_ENDS_WITHIN_S = 300.0
_POLL_S = 5.0
#: What the model gateway answers once a model's budget is spent.
_REFUSAL = {
    "error_code": "PERMISSION_DENIED",
    "message": 'Budget "journeys" (00000000-0000) has reached its limit',
}


@contextmanager
def _budget_spent_gateway() -> Iterator[str]:
    """A loopback gateway that refuses every model request for budget; yields its base URL."""

    class Refuse(BaseHTTPRequestHandler):
        def _refuse(self) -> None:
            length = int(self.headers.get("content-length") or 0)
            if length:
                self.rfile.read(length)
            body = json.dumps(_REFUSAL).encode()
            self.send_response(403)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_GET = do_POST = _refuse

        def log_message(self, *_args: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Refuse)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _agent_chat(stack: AgentStack) -> str:
    """The owner's own chat with the agent, as its page opens it, on the owner's host."""
    host_id = stack.start_host(OWNER)
    created = create_native_session(
        stack.client(OWNER),
        stack.stack.base_url,
        harness="claude",
        metadata={
            "project_id": stack.project_id,
            "host_id": host_id,
            "workspace": str(stack.stack.workspace),
        },
    )
    chat_id = str(created["session_id"])
    # The thread label is server-owned: the page claims the chat as the person's thread.
    claimed = stack.client(OWNER).put(
        f"/v1/omni-agents/{stack.agent_id}/thread", json={"conversation_id": chat_id}
    )
    assert claimed.status_code == 200, claimed.text
    assert claimed.json()["conversation_id"] == chat_id, claimed.json()
    return chat_id


def _own_turn(stack: AgentStack, chat: str, text: str) -> tuple[str, str]:
    """Send *text* and wait for that turn's own end: its status and reply.

    The chat still reads failed from the turn before, so the stack's wait would return at
    once; this waits for a reply or error written after the send.
    """
    client = stack.client(OWNER)
    before = len(_chat_items(client, chat))
    sent = client.post(
        f"/v1/sessions/{chat}/events",
        json={
            "type": "message",
            "data": {"role": "user", "content": [{"type": "input_text", "text": text}]},
        },
    )
    assert sent.status_code in (200, 202), sent.text
    deadline = time.monotonic() + _TURN_ENDS_WITHIN_S
    status = None
    while time.monotonic() < deadline:
        status = (
            client.get(f"/v1/sessions/{chat}", params={"include_items": "false"})
            .json()
            .get("status")
        )
        after = _chat_items(client, chat)[before:]
        reply = assistant_text(after)
        ended = reply or any(item.get("type") == "error" for item in after)
        if ended and status in ("failed", "idle"):
            return str(status), reply
        time.sleep(_POLL_S)
    raise AssertionError(
        f"the turn {text!r} never ended: the chat reads {status!r} with no reply or error "
        f"after the send\n{stack.stack.log_tail()}"
    )


def _chat_items(client: Any, chat: str) -> list[dict[str, Any]]:
    response = client.get(f"/v1/sessions/{chat}")
    response.raise_for_status()
    return list(response.json().get("items", []))


def _needs_you(stack: AgentStack) -> list[str]:
    """The titles under Needs you on the owner's Tasks list for this agent."""
    listed = stack.client(OWNER).get("/v1/factory/tasks", params={"project": stack.project_id})
    assert listed.status_code == 200, listed.text
    return [
        str(row["title"])
        for row in listed.json()["data"]
        if row.get("project_id") == stack.project_id and row.get("needs_you")
    ]


def test_a_chat_stopped_on_its_budget_reaches_the_owner_as_one_plain_flag(
    gateway: ModelGateway, tmp_path: Path
) -> None:
    with _budget_spent_gateway() as refusing:
        spent = ModelGateway(
            host=gateway.host, api_key=PLACEHOLDER_KEY, model=gateway.model, relay=refusing
        )
        with agent_stack(tmp_path, spent, {"owner": OWNER}, agent_name=_AGENT) as stack:
            # The watch visits boards with tasks; earlier, finished work puts this one on.
            earlier = stack.file_ticket(OWNER, "Earlier work")
            done = stack.client(OWNER).patch(
                f"/v1/projects/{stack.project_id}/tickets/{earlier}", json={"stage_id": "done"}
            )
            assert done.status_code == 200, done.text

            chat = _agent_chat(stack)
            for text in ("What's on my plate today?", "Are you there?"):
                status, reply = _own_turn(stack, chat, text)
                print(f"[journey] turn: {status} {reply[:200]!r}", flush=True)

            deadline = time.monotonic() + _FLAG_WITHIN_S
            flags: list[str] = []
            while time.monotonic() < deadline and not flags:
                flags = _needs_you(stack)
                time.sleep(_POLL_S)
            assert len(flags) == 1, (
                f"the owner's Needs you holds {flags}, not one flag for the stopped chat\n"
                f"{stack.stack.log_tail()}"
            )
            [flag] = flags
            print(f"[journey] flag: {flag!r}", flush=True)
            assert flag.startswith(f"{_AGENT}'s chat has stopped: "), flag
            assert "budget is used up" in flag, flag
            # Plain words: none of the gateway's raw refusal.
            for raw in ("403", "PERMISSION_DENIED", "API Error", "{"):
                assert raw not in flag, flag

            quiet_until = time.monotonic() + _QUIET_FOR_S
            while time.monotonic() < quiet_until:
                assert _needs_you(stack) == [flag]
                time.sleep(_POLL_S)
