"""Journey: a first message that names its work and asks where to start gets the work started.

A parent tells a new agent they're running a bake sale and need volunteers for three
shifts, a sign-up sheet, and a reminder to parents two weeks before, then asks "where do I
even start?". That's work they asked for, not a request for advice: the agent records one
task with those pieces as its steps and sets itself a reminder in the same turn, and its
reply doesn't end by asking which piece to start. The model is real and never scripted.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("tests.e2e.learning._stack", reason="needs the real-agent stack")

from omnigent.omni_agents.automations import SWEEP_AUTOMATION_NAME
from omnigent.omni_agents.guidance import TASK_TOOL_NAME
from tests.e2e.journeys.conftest import OWNER
from tests.e2e.learning._stack import AgentStack, ModelGateway, agent_stack

pytestmark = [pytest.mark.live, pytest.mark.posix_only]

_ASK = (
    "hi! I volunteered to run the spring bake sale at my kid's school (April 18). I need "
    "volunteers for 3 shifts, a sign-up sheet, and a reminder to parents 2 weeks before. "
    "where do I even start?"
)

#: Each piece of work the ask names, and how a task's steps name it.
_PIECES = {
    "shifts": re.compile(r"\bshifts?\b|\bvolunteers?\b", re.IGNORECASE),
    "sign-up sheet": re.compile(r"\bsign[- ]?up\b", re.IGNORECASE),
    "reminder": re.compile(r"\bremind", re.IGNORECASE),
}
#: A closing menu that hands the choice of where to start back to the person.
_MENU = re.compile(
    r"\bwhich (?:one|of these|should I|do you want)\b[^?\n]*\?"
    r"|\b(?:want|like) me to (?:start|begin)\b[^?\n]*\?"
    r"|\bshould I (?:start|begin)\b"
    r"|\bwhere (?:would|do|should) you (?:like|want) (?:me )?to (?:start|begin)\b",
    re.IGNORECASE,
)

#: Rounds of approval cards the owner answers.
_APPROVAL_ROUNDS = 3


def _arguments(call: dict[str, Any]) -> dict[str, Any]:
    arguments = call.get("arguments")
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except ValueError:
            return {}
    return arguments if isinstance(arguments, dict) else {}


def _automations(stack: AgentStack) -> list[dict[str, Any]]:
    response = stack.client(OWNER).get("/v1/scheduled-tasks")
    assert response.status_code == 200, response.text
    return [
        task
        for task in response.json()["scheduled_tasks"]
        if task.get("project_id") == stack.agent_id
    ]


def test_named_work_with_where_do_i_start_is_recorded_and_reminded(
    gateway: ModelGateway, tmp_path: Path
) -> None:
    with agent_stack(
        tmp_path,
        gateway,
        {"owner": OWNER},
        agent_name=None,
        features=("one_time_automations",),
    ) as stack:
        chat = stack.chat(OWNER)
        turns = [stack.send(OWNER, chat, _ASK)]
        for _ in range(_APPROVAL_ROUNDS):
            if not turns[-1].approvals:
                break
            turns.append(stack.approve(OWNER, chat, turns[-1]))
        reply = "\n".join(turn.text for turn in turns)
        calls = stack.tool_calls(OWNER, chat)
        print(f"[journey] reply: {reply!r}", flush=True)
        print(f"[journey] calls: {[call.get('name') for call in calls]}", flush=True)

        # One task holds the work, with each piece the person named as a step.
        records = [
            _arguments(call)
            for call in calls
            if str(call.get("name") or "").endswith(TASK_TOOL_NAME)
        ]
        assert records, f"no task was recorded; reply: {reply!r}"
        recorded = " ".join(str(record.get("details") or "") for record in records)
        missing = [piece for piece, words in _PIECES.items() if not words.search(recorded)]
        assert not missing, f"the task's steps leave out {missing}: {records}"

        # The reminder they asked for is set, as an automation of the agent's own.
        automations = _automations(stack)
        print(f"[journey] automations: {[task.get('name') for task in automations]}", flush=True)
        reminders = [task for task in automations if task.get("name") != SWEEP_AUTOMATION_NAME]
        assert reminders, f"no reminder was set; automations: {automations}"
        # Asked once, it fires once on its date rather than repeating.
        once = [task for task in reminders if "COUNT=1" in str(task.get("rrule") or "")]
        assert once, f"the reminder repeats instead of firing once: {reminders}"

        # The reply doesn't hand the choice of where to start back to the person.
        lines = [line for line in reply.splitlines() if line.strip()]
        assert lines, "the agent said nothing"
        menus = [line for line in lines if _MENU.search(line)]
        assert not menus, f"the reply hands back where to start: {menus}"
