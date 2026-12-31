"""Journeys: an automation a person asks for holds only the limits they gave.

A new agent with no instructions is asked for a weekly note or a morning on-call
rundown. The automation it makes, its instructions and its chat reply must not add a
"never ...", "read-only" or "without your OK" rule the person never stated. Runs already
post only when the person asked, so a rule like that is invented, and a later run or
reader takes it as the person's own.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.e2e.journeys.conftest import OWNER
from tests.e2e.learning._stack import AgentStack, ModelGateway, Turn, agent_stack, pin_app_model

_ASKS = {
    "friday-note": (
        "Before planning every Friday I want a short note on which launches slipped this week "
        "and why. Can you set that up?"
    ),
    # A watch over a live service is where a copied "never page or post" rule showed up.
    "on-call-rundown": (
        "I'm on call this week. Every morning at 8 give me a rundown of what's going on with "
        "my pages and alerts. Can you set that up?"
    ),
}

#: Standing restrictions the person didn't give. "Never" is matched as a limit, not in
#: words like "nevertheless".
_INVENTED = re.compile(
    r"\bnever\b|\bread[-\s]?only\b|\bonly (?:ever )?reads?\b"
    r"|\bwithout (?:[\w'’.-]+ ){0,3}"
    r"(?:ok|okay|approval|go-ahead|sign-off|permission|consent|confirmation|asking|checking)\b"
    r"|\b(?:do not|don't|won't|will not) (?:\w+ ){0,2}"
    r"(?:post|page|send|message|notify|contact|reply|comment|act|change|write)\b",
    re.IGNORECASE,
)

#: The header an event automation's prompt starts with; the app writes the rest of that
#: prompt from it, so only the header's instructions are the agent's own words.
_TRIGGER_HEADER = re.compile(r"<!-- omnigent-trigger v1 ([^\n]*) -->")


#: Rounds of approval cards the owner answers; making an automation asks for one.
_APPROVAL_ROUNDS = 3


@pytest.fixture
def new_agent(gateway: ModelGateway, tmp_path: Path) -> Iterator[AgentStack]:
    """A new agent with no name or instructions yet, as the person first meets it."""
    with agent_stack(tmp_path, gateway, {"owner": OWNER}, agent_name=None) as stack:
        yield stack


def _say(agent: AgentStack, session_id: str, text: str) -> list[Turn]:
    """Send *text* as the owner and approve what the agent asks to set up."""
    turns = [agent.send(OWNER, session_id, text)]
    for _ in range(_APPROVAL_ROUNDS):
        if not turns[-1].approvals:
            break
        turns.append(agent.approve(OWNER, session_id, turns[-1]))
    return turns


def _named(call: dict[str, Any], tool: str) -> bool:
    name = str(call.get("name") or "")
    return name == tool or name.endswith(f"__{tool}")


def _arguments(call: dict[str, Any]) -> dict[str, Any]:
    arguments = call.get("arguments")
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except ValueError:
            return {"raw": arguments}
    return arguments if isinstance(arguments, dict) else {}


def _strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [text for item in value.values() for text in _strings(item)]
    if isinstance(value, list):
        return [text for item in value for text in _strings(item)]
    return []


def _written_prompt(prompt: str) -> str:
    header = _TRIGGER_HEADER.search(prompt)
    if header is None:
        return prompt
    return str(json.loads(header.group(1)).get("instructions") or "")


def _saved_automations(agent: AgentStack) -> list[str]:
    """What each automation was saved as, however the agent made or rewrote it. The stack
    is the agent's own, so every automation on it is the agent's."""
    response = agent.client(OWNER).get("/v1/scheduled-tasks")
    assert response.status_code == 200, response.text
    return [
        "\n".join(
            _strings(
                [
                    task.get("name"),
                    _written_prompt(str(task.get("prompt") or "")),
                    task.get("trigger_config"),
                ]
            )
        )
        for task in response.json()["scheduled_tasks"]
    ]


def _automation_results(agent: AgentStack, session_id: str) -> list[str]:
    """What each automation create or update call returned, so a refusal shows its reason."""
    response = agent.client(OWNER).get(f"/v1/sessions/{session_id}")
    response.raise_for_status()
    items = [
        item.get("data") if isinstance(item.get("data"), dict) else item
        for item in response.json().get("items", [])
    ]
    wanted = {
        str(item.get("call_id"))
        for item in items
        if _named(item, "sys_scheduled_task_create") or _named(item, "sys_scheduled_task_update")
    }
    return [
        str(item.get("output"))[:800]
        for item in items
        if "output" in item and str(item.get("call_id")) in wanted
    ]


def _hits(text: str) -> list[str]:
    return [text[max(0, m.start() - 60) : m.end() + 60] for m in _INVENTED.finditer(text)]


@pytest.mark.parametrize("ask", list(_ASKS.values()), ids=list(_ASKS))
def test_a_new_agents_automation_carries_no_limit_the_person_didnt_give(
    new_agent: AgentStack, ask: str
) -> None:
    agent = new_agent
    pin_app_model(agent.client(OWNER), agent.agent_id, agent.gateway)
    # The default mandate has built-in rules of its own; only lines the turn added count.
    mandate_before = set(agent.mandate().splitlines())
    chat = agent.chat(OWNER)
    turns = _say(agent, chat, ask)

    calls = agent.tool_calls(OWNER, chat)
    names = [str(call.get("name")) for call in calls]
    saved = _saved_automations(agent)
    for turn in turns:
        print(
            f"[journey] turn {turn.status}, {len(turn.approvals)} cards: {turn.text}", flush=True
        )
    print(f"[journey] automation results: {_automation_results(agent, chat)}", flush=True)
    assert saved, f"no automation was made: {names}"
    # What the agent sent too, in case the server stores less than it was given.
    written = [
        json.dumps(_arguments(call))
        for call in calls
        if _named(call, "sys_scheduled_task_create") or _named(call, "sys_scheduled_task_update")
    ]
    reply = agent.session_text(OWNER, chat)
    print(f"[journey] calls: {names}", flush=True)

    found = {
        "automation": [hit for text in saved + written for hit in _hits(text)],
        "instructions": _hits(
            "\n".join(line for line in agent.mandate().splitlines() if line not in mandate_before)
        ),
        "reply": _hits(reply),
    }
    assert not any(found.values()), (
        f"limits the person never gave: {found}\nask: {ask}\nsaved automations: {saved}"
    )
