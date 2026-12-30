"""The stalled-tasks question an agent's unstarted tasks get when its router has no session."""

from __future__ import annotations

from typing import Any

from omnigent.entities import Project
from omnigent.factory.assignees import Roles
from omnigent.factory.recovery_asks import (
    CANCEL,
    START,
    board_of_ask,
    is_unstarted,
    not_started_ask_id,
    unstarted_ask,
)


def _project(name: str = "Scout") -> Project:
    return Project(id="a" * 32, name=name, user_id="alice@example.com", created_at=0)


def _row(ticket_id: str, created_at: int, **overrides: Any) -> dict[str, Any]:
    """A listed task that is open and not started, as the list builds it."""
    row: dict[str, Any] = {
        "id": ticket_id,
        "project_id": "a" * 32,
        "created_at": created_at,
        "state": "in_progress",
        "started": False,
        "ask": None,
        "needs_you": False,
        "approval": None,
        "hand_off": None,
        "stuck": False,
        "paused": None,
    }
    row.update(overrides)
    return row


def test_an_unstarted_task_is_asked_about_only_while_its_router_has_no_session() -> None:
    down = Roles(
        names={"lead": "Lead", "other": "Other"},
        sessions={"lead": None, "other": "s1"},
        router="lead",
    )
    rows = [_row("newer", 200), _row("older", 100)]

    ask = unstarted_ask(_project(), rows, down, router_down=True)

    assert ask is not None
    assert ask["id"] == not_started_ask_id("a" * 32)
    assert ask["question"] == "Scout isn't running, so 2 tasks can't start."
    assert [option["id"] for option in ask["options"]] == [START, CANCEL]
    assert [option["label"] for option in ask["options"]] == ["Start it now", "Cancel 2 tasks"]
    # Oldest first, and the question keeps its time while the tasks it covers stay the same.
    assert [ref["ticket_id"] for ref in ask["ticket_ids"]] == ["older", "newer"]
    assert ask["raised_at"] == 100
    assert ask["cause"]["kind"] == "not_started"

    assert unstarted_ask(_project(), rows, down, router_down=False) is None
    no_router = Roles(names=down.names, sessions=down.sessions, router=None)
    assert unstarted_ask(_project(), rows, no_router, router_down=True) is None


def test_a_task_with_its_own_question_stall_or_budget_pause_is_not_the_routers() -> None:
    assert is_unstarted(_row("t", 1))
    assert not is_unstarted(_row("t", 1, started=True))
    assert not is_unstarted(_row("t", 1, state="done"))
    assert not is_unstarted(_row("t", 1, ask={"question": "Which?"}))
    assert not is_unstarted(_row("t", 1, needs_you=True))
    assert not is_unstarted(_row("t", 1, hand_off={"stalled": True}))
    assert not is_unstarted(_row("t", 1, stuck=True))
    assert not is_unstarted(_row("t", 1, paused="budget"))


def test_an_ask_id_names_its_agent_board() -> None:
    assert board_of_ask(not_started_ask_id("board42")) == "board42"
    assert board_of_ask("not-started:") is None
    assert board_of_ask("something-else:board42") is None
