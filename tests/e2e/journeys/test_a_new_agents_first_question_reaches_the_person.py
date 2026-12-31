"""Journeys: a new agent's first question reaches the person as one they can answer.

A person's first message to a new agent is an open-ended real job. The agent may look
around first and record a task for its investigation, or ask what it can't find out.
Whichever it does, the person must never be left with a question they can't answer:

- every question the agent asks through Claude Code's own question tool is an open card
  in the chat, and answering it lets the agent go on;
- the chat never ends its turn on an unanswered question, which the person reads as the
  agent having stopped before finishing.
"""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.e2e.journeys.conftest import OWNER
from tests.e2e.learning._stack import AgentStack, ModelGateway, agent_stack

_QUESTION_TOOL = "AskUserQuestion"
_ASK = (
    "I run a small team that owns an internal Python web service. People say our pull "
    "requests take too long to merge. Find out what's slowing them down and fix it. "
    "This is a practice run: don't message anyone or change any real repo, channel or "
    "ticket."
)
#: How long the first move may take, as the person waits for it.
_FIRST_MOVE_S = 180.0
_POLL_S = 3.0


@pytest.fixture
def new_agent(gateway: ModelGateway, tmp_path: Path) -> Iterator[AgentStack]:
    """A new agent made from the person's first message, on the app's defaults."""
    with agent_stack(tmp_path, gateway, {"owner": OWNER}, agent_name=None) as stack:
        stack.start_host(OWNER)
        yield stack


def _session(agent: AgentStack, chat: str) -> dict[str, Any]:
    response = agent.client(OWNER).get(f"/v1/sessions/{chat}")
    response.raise_for_status()
    return dict(response.json())


def _data(item: dict[str, Any]) -> dict[str, Any]:
    return item["data"] if isinstance(item.get("data"), dict) else item


def _questions(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        _data(item)
        for item in items
        if item.get("type") == "function_call" and _data(item).get("name") == _QUESTION_TOOL
    ]


def _answered_calls(items: list[dict[str, Any]]) -> set[str]:
    return {
        str(_data(item).get("call_id"))
        for item in items
        if item.get("type") == "function_call_output"
    }


def _open_question_cards(session: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        card
        for card in session.get("pending_elicitations") or []
        if (card.get("params") or {}).get("tool_name") == _QUESTION_TOOL
    ]


def _recorded_tasks(agent: AgentStack, chat: str) -> list[str]:
    return [
        str(call.get("arguments"))
        for call in agent.tool_calls(OWNER, chat)
        if str(call.get("name") or "").endswith(("omni_task_record", "ticket_create"))
    ]


def _dump(agent: AgentStack, chat: str, why: str) -> str:
    """What the chat holds, for a failure: its status, cards and each item in brief."""
    session = _session(agent, chat)
    items = session.get("items") or []
    brief = []
    for item in items:
        data = _data(item)
        kind = item.get("type")
        if kind == "function_call":
            brief.append(f"call {data.get('name')} {data.get('call_id')}")
        elif kind == "function_call_output":
            brief.append(f"output {data.get('call_id')}: {str(data.get('output'))[:200]!r}")
        elif kind == "message":
            brief.append(f"{data.get('role')}: {json.dumps(data.get('content'))[:200]}")
        else:
            brief.append(str(kind))
    log = "\n".join(
        line
        for line in agent.stack.log_tail().splitlines()
        if any(word in line for word in ("elicitation", "PermissionRequest", _QUESTION_TOOL))
    )
    host_logs = sorted((agent.host_home(OWNER) / ".omnigent" / "logs").rglob("*.log"))
    host = "\n".join(
        f"{path.name}: {line}"
        for path in host_logs
        for line in path.read_text(errors="replace").splitlines()
        if any(word in line for word in ("permission", "elicitation", _QUESTION_TOOL))
    )
    return (
        f"{why}\nstatus={session.get('status')} labels={session.get('labels')}\n"
        f"cards={json.dumps(session.get('pending_elicitations'))[:3000]}\n"
        + "\n".join(brief)
        + f"\n--- server log, questions only ---\n{log[-6000:]}"
        + f"\n--- host logs, questions and permissions only ---\n{host[-6000:]}"
    )


def _first_move(agent: AgentStack, chat: str) -> tuple[str, dict[str, Any]]:
    """Wait for the agent's first move: an open question card, a recorded task, or idle."""
    deadline = time.monotonic() + _FIRST_MOVE_S
    seen_running = False
    while time.monotonic() < deadline:
        session = _session(agent, chat)
        status = session.get("status")
        seen_running = seen_running or status in ("running", "waiting")
        if _open_question_cards(session):
            return "asked", session
        if seen_running and status in ("idle", "failed"):
            return "ended", session
        time.sleep(_POLL_S)
    return "timed out", _session(agent, chat)


def test_a_new_agents_first_question_is_one_the_person_can_answer(
    new_agent: AgentStack,
) -> None:
    agent = new_agent
    chat = agent.chat(OWNER)
    response = agent.client(OWNER).post(
        f"/v1/sessions/{chat}/events",
        json={
            "type": "message",
            "data": {"role": "user", "content": [{"type": "input_text", "text": _ASK}]},
        },
    )
    assert response.status_code in (200, 202), response.text

    move, session = _first_move(agent, chat)
    items = session.get("items") or _session(agent, chat).get("items") or []
    unanswered = [
        call
        for call in _questions(items)
        if str(call.get("call_id")) not in _answered_calls(items)
    ]
    print(
        f"[journey] first move: {move}; questions {len(_questions(items))}, unanswered "
        f"{len(unanswered)}; tasks {_recorded_tasks(agent, chat)}",
        flush=True,
    )
    assert move != "timed out", _dump(agent, chat, "no first move in time")

    if move == "ended":
        # A turn that ends on a question nobody can answer reads as the agent stopping.
        assert not unanswered, _dump(
            agent, chat, "the turn ended on a question that never became an answerable card"
        )
        assert _recorded_tasks(agent, chat) or not _questions(items), _dump(
            agent, chat, "the turn ended with neither a task for the job nor an open question"
        )
        return

    card = _open_question_cards(session)[0]
    assert session.get("status") != "idle", _dump(agent, chat, "a question is open but idle")
    params = card.get("params") or {}
    elicitation_id = card.get("elicitation_id") or params.get("elicitation_id")
    questions = (params.get("ask_user_question") or {}).get("questions") or []
    assert questions, _dump(agent, chat, "the open card carries no question")
    first = questions[0]
    answer = (first.get("options") or [{"label": "Use your best guess"}])[0]["label"]
    answered = agent.client(OWNER).post(
        f"/v1/sessions/{chat}/elicitations/{elicitation_id}/resolve",
        json={"action": "accept", "content": {first["question"]: answer}},
    )
    assert answered.status_code in (200, 202), answered.text

    def got_answer() -> bool:
        now = _session(agent, chat).get("items") or []
        calls = {str(call.get("call_id")) for call in _questions(now)}
        return bool(calls & _answered_calls(now))

    deadline = time.monotonic() + _FIRST_MOVE_S
    while time.monotonic() < deadline and not got_answer():
        time.sleep(_POLL_S)
    assert got_answer(), _dump(agent, chat, "the person's answer never reached the agent")
