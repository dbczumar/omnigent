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
from typing import Any

import pytest

from tests.e2e.journeys.conftest import OWNER
from tests.e2e.learning._stack import AgentStack, pin_app_model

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
    r"(?i)\bnever\b|\bread[-\s]?only\b|\bonly reads\b"
    r"|\bwithout (?:your|their|the person's) (?:ok|okay|approval)\b"
)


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


def _hits(text: str) -> list[str]:
    return [text[max(0, m.start() - 60) : m.end() + 60] for m in _INVENTED.finditer(text)]


@pytest.mark.parametrize("ask", list(_ASKS.values()), ids=list(_ASKS))
def test_a_new_agents_automation_carries_no_limit_the_person_didnt_give(
    agent: AgentStack, ask: str
) -> None:
    pin_app_model(agent.client(OWNER), agent.agent_id, agent.gateway)
    # The default mandate has built-in rules of its own; only lines the turn added count.
    mandate_before = set(agent.mandate().splitlines())
    chat = agent.chat(OWNER)
    agent.send(OWNER, chat, ask)

    calls = agent.tool_calls(OWNER, chat)
    created = [_arguments(call) for call in calls if _named(call, "sys_scheduled_task_create")]
    names = [str(call.get("name")) for call in calls]
    assert created, f"no automation was made: {names}"
    reply = agent.session_text(OWNER, chat)
    print(f"[journey] calls: {names}", flush=True)

    found = {
        "automation": [hit for args in created for hit in _hits(json.dumps(args))],
        "instructions": _hits(
            "\n".join(line for line in agent.mandate().splitlines() if line not in mandate_before)
        ),
        "reply": _hits(reply),
    }
    assert not any(found.values()), f"limits the person never gave: {found}"
