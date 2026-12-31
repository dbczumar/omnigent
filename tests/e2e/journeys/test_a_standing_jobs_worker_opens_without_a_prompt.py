"""Journeys: a task a standing job files is worked without a card before its result.

Nobody watches a standing job's run, so the worker on a task it files asks before it changes
anything. Its reads and its notes on its own ticket don't ask. The board moves the task to its
one working stage as the worker starts. So the worker's first move isn't a stage move and a
category label, and the first card a person sees is the one for the task's final move. The
category the server then asks for lands with no card after it.

The task is filed on the board the way a standing job's run files one: with its ``source``
label reading "via …" and assigned to a role already on the board. The model is real and never
scripted. Every check reads the worker's saved calls and the session's approval cards, never
the model's wording.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("tests.e2e.learning._stack", reason="needs the real-agent stack")

from omnigent.factory.assignees import ASSIGNEE_LABEL, identity_assignee
from omnigent.omni_agents.automations import SOURCE_TICKET_LABEL_KEY
from omnigent.omni_agents.scope import TASK_LABEL_KEY
from tests.e2e.journeys.conftest import OWNER
from tests.e2e.learning._stack import TASK_TIMEOUT_S, AgentStack, ModelGateway, agent_stack

pytestmark = [pytest.mark.live, pytest.mark.posix_only]

_POLL_S = 3.0
#: The default board's one stage between To do and review.
_WORKING_STAGE = "in_progress"
_OPENING_STAGE = "open"
_WORKING = "Works this ticket"


def _role(stack: AgentStack) -> str:
    """A role for the task made up front, so no card for making one comes first: its id."""
    response = stack.client(OWNER).post(
        f"/v1/projects/{stack.project_id}/identities",
        json={"name": "File counter", "instructions": "Count files when a task asks."},
    )
    assert response.status_code in (200, 201), response.text
    return str(response.json()["id"])


def _file_standing_jobs_task(stack: AgentStack) -> str:
    """A read-only task on the board as a standing job's run files one: its ticket id."""
    stack.start_host(OWNER)
    role_id = _role(stack)
    response = stack.client(OWNER).post(
        f"/v1/projects/{stack.project_id}/tickets",
        json={
            "title": "Count the Python files in this folder",
            "description": (
                "Count the .py files in this folder and post the count as your result on "
                "this ticket. Find them with your file search tool, not a shell command, "
                "and only read: don't create, change or delete any file."
            ),
            "labels": [
                {"key": TASK_LABEL_KEY, "value": ""},
                {"key": SOURCE_TICKET_LABEL_KEY, "value": "via Weekly file count"},
                {"key": ASSIGNEE_LABEL, "value": identity_assignee(role_id)},
            ],
        },
    )
    assert response.status_code in (200, 201), response.text
    return str(response.json()["id"])


def _worker(stack: AgentStack, ticket_id: str) -> str | None:
    return next(
        (
            str(link["session_id"])
            for link in stack.task_session_links(OWNER, ticket_id)
            if str(link.get("involvement", "")).startswith(_WORKING)
        ),
        None,
    )


def _cards(stack: AgentStack, session_id: str) -> list[dict[str, Any]]:
    snapshot = stack.client(OWNER).get(
        f"/v1/sessions/{session_id}", params={"include_items": "false"}
    )
    assert snapshot.status_code == 200, snapshot.text
    return list(snapshot.json().get("pending_elicitations") or [])


def _card_call(card: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """The gated tool's name and input, as the card carries them."""
    params = card.get("params") or card
    tool_input = params.get("tool_input")
    if not isinstance(tool_input, dict):
        try:
            tool_input = json.loads(str(params.get("content_preview") or "{}"))
        except ValueError:
            tool_input = {}
    return str(params.get("tool_name") or ""), tool_input if isinstance(tool_input, dict) else {}


def _arguments(call: dict[str, Any]) -> dict[str, Any]:
    arguments = call.get("arguments")
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except ValueError:
            return {}
    return arguments if isinstance(arguments, dict) else {}


def _opening_move(name: str, arguments: dict[str, Any]) -> bool:
    """A ticket update, short of the final move, that moves the task to its working stage."""
    if not name.endswith("ticket_update") or _final_move(name, arguments):
        return False
    return arguments.get("stage_id") == _WORKING_STAGE


def _final_move(name: str, arguments: dict[str, Any]) -> bool:
    """The task's final result, or a move past its working stage to review or an end."""
    if name.endswith("ticket_comment") and arguments.get("final"):
        return True
    stage = arguments.get("stage_id")
    return name.endswith("ticket_update") and (
        bool(arguments.get("final")) or stage not in (None, _WORKING_STAGE, _OPENING_STAGE)
    )


def _finished(ticket: dict[str, Any]) -> bool:
    finished = ticket.get("completed_at") is not None or ticket.get("stage_id") not in (
        _OPENING_STAGE,
        _WORKING_STAGE,
    )
    return finished and _category(ticket) is not None


def _category(ticket: dict[str, Any]) -> str | None:
    return next(
        (
            str(label.get("value"))
            for label in ticket.get("labels") or []
            if label.get("key") == "category" and label.get("value")
        ),
        None,
    )


@pytest.mark.timeout(int(TASK_TIMEOUT_S) + 300)
def test_a_standing_jobs_worker_names_its_category_with_no_card_after_the_final_move(
    gateway: ModelGateway, tmp_path: Path
) -> None:
    with agent_stack(
        tmp_path, gateway, {"owner": OWNER}, agent_name="Journeys standing job agent"
    ) as stack:
        ticket_id = _file_standing_jobs_task(stack)
        worker: str | None = None
        cards: list[tuple[str, dict[str, Any]]] = []
        answered: set[str] = set()
        ticket: dict[str, Any] = {}
        deadline = time.monotonic() + TASK_TIMEOUT_S
        while time.monotonic() < deadline:
            ticket = stack.ticket(OWNER, ticket_id)
            if _finished(ticket):
                break
            worker = worker or _worker(stack, ticket_id)
            if worker is not None:
                for card in _cards(stack, worker):
                    card_id = str(
                        card.get("elicitation_id")
                        or (card.get("params") or {}).get("elicitation_id")
                    )
                    if card_id in answered:
                        continue
                    name, tool_input = _card_call(card)
                    cards.append((name, tool_input))
                    print(f"[journey] card: {name} {tool_input}", flush=True)
                    assert _final_move(name, tool_input), (
                        f"a card other than the final move: {name} {tool_input}; "
                        f"calls so far: {[c.get('name') for c in stack.tool_calls(OWNER, worker)]}"
                    )
                    resolved = stack.client(OWNER).post(
                        f"/v1/sessions/{worker}/elicitations/{card_id}/resolve",
                        json={"action": "accept"},
                    )
                    assert resolved.status_code in (200, 202), resolved.text
                    answered.add(card_id)
            time.sleep(_POLL_S)
        else:
            raise AssertionError(
                f"the task never reached its result and category: stage={ticket.get('stage_id')}, "
                f"cards={cards}\n{stack.stack.log_tail()}"
            )

        assert worker is not None, f"no worker took up {ticket_id}"
        calls = stack.tool_calls(OWNER, worker)
        print(f"[journey] worker calls: {[c.get('name') for c in calls]}", flush=True)
        opening = [
            (call.get("name"), _arguments(call))
            for call in calls
            if _opening_move(str(call.get("name") or ""), _arguments(call))
        ]
        assert not opening, f"the worker made its own opening move: {opening}"
        naming = [
            name
            for name, arguments in ((str(c.get("name") or ""), _arguments(c)) for c in calls)
            if name.endswith("ticket_update")
            and not _final_move(name, arguments)
            and any(
                isinstance(label, dict) and label.get("key") == "category"
                for label in arguments.get("add_labels") or []
            )
        ]
        assert naming, f"the worker named the category only in a carded move: {cards}"
        assert cards, "the final move raised no card"
        print(f"[journey] cards: {cards}; final stage: {ticket.get('stage_id')}", flush=True)
