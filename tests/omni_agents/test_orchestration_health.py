"""The orchestration scorecard's arithmetic, from facts read off a task's activity."""

from __future__ import annotations

import uuid
from typing import Any

from omnigent.factory.ticket_store import EventActor, TicketEvent
from omnigent.factory.ticket_workers import KICKOFF_ACTOR_NAME
from omnigent.omni_agents.failure_watch import (
    FAILURE_WATCH_AGENT_ID,
    MARKER_KEY,
    SYSTEM_ACTOR_NAME,
)
from omnigent.omni_agents.hand_offs import OWN_WORK_NO_HOST_REASON
from omnigent.omni_agents.orchestration_health import (
    NEVER_STARTED_SECONDS,
    ChatFacts,
    TaskFacts,
    read_events,
    summarize,
)

_START = 1_798_600_000
_WORKER = "conv_worker"
_WATCH = EventActor(agent_id=FAILURE_WATCH_AGENT_ID)


def _event(
    position: int, kind: str, payload: dict[str, Any], actor: EventActor = EventActor()
) -> TicketEvent:
    return TicketEvent(
        workspace_id=1,
        project_id="p",
        ticket_id="t",
        id=uuid.uuid4().hex,
        position=position,
        kind=kind,
        actor=actor,
        payload=payload,
        created_at=_START + position * 60,
        notification_state=0,
    )


def _task(**fields: Any) -> TaskFacts:
    return TaskFacts(
        project_id="p", ticket_id=uuid.uuid4().hex, number=1, recorded_at=_START, **fields
    )


def _watch(position: int, marker: dict[str, Any], text: str = "") -> TicketEvent:
    payload = {"text": text, "system_actor": SYSTEM_ACTOR_NAME, MARKER_KEY: marker}
    return _event(position, "execution", payload, _WATCH)


def test_watch_markers_count_restarts_moves_and_a_crash_loop() -> None:
    """Restart lines are tries, not flags; a move writes one too, so it isn't also a restart.
    The restart limit's Stuck flag is the crash loop."""
    facts = _task()
    read_events(
        facts,
        [
            _watch(1, {"kind": "restart", "cycle": "c"}),
            _watch(2, {"kind": "moved", "cycle": "c"}),
            _watch(3, {"kind": "restart", "cycle": "c"}),
            _watch(4, {"kind": "stuck", "cycle": "c", "tries": 2}, "Flagged Stuck: down."),
        ],
        set(),
    )
    assert (facts.restarts, facts.moves) == (1, 1)
    assert [(flag.kind, flag.caught_by) for flag in facts.flags] == [
        ("crash_loop", "failure_watch")
    ]


def test_each_flag_says_who_caught_it_and_a_flag_already_up_counts_once() -> None:
    """A watch stall, the task-start path's no-host flag, and a person's stuck label are three
    flags with three catchers; re-labeling a ticket that's still stuck isn't a new one."""
    facts = _task()
    person = EventActor(user_id="alice@example.com")
    read_events(
        facts,
        [
            _watch(1, {"kind": "own_work_stalled"}, "Flagged Stuck: Work on it hasn't started."),
            _watch(2, {"kind": "own_work_started"}, "Work on it has started."),
            _event(
                3,
                "updated",
                {
                    "text": f"Flagged Stuck: {OWN_WORK_NO_HOST_REASON}.",
                    "system_actor": KICKOFF_ACTOR_NAME,
                },
            ),
            _event(4, "updated", {"text": "A host took the task, so it's no longer stuck."}),
            _event(
                5,
                "updated",
                {"changes": {"labels": [{"key": "stuck", "value": "Blocked"}]}},
                person,
            ),
            _event(
                6,
                "updated",
                {
                    "changes": {
                        "labels": [{"key": "stuck", "value": "Blocked"}, {"key": "x", "value": ""}]
                    }
                },
                person,
            ),
        ],
        set(),
    )
    assert [(flag.kind, flag.caught_by) for flag in facts.flags] == [
        ("stalled", "failure_watch"),
        ("no_host", "task_start"),
        ("stuck", "person"),
    ]


def test_the_first_event_a_worker_writes_is_progress() -> None:
    """A comment from the task's worker session counts; one from anyone else doesn't."""
    facts = _task()
    read_events(
        facts,
        [
            _event(1, "comment", {"text": "Looking"}, EventActor(session_id="conv_chat")),
            _event(2, "comment", {"text": "Plan"}, EventActor(session_id=_WORKER)),
            _event(3, "comment", {"text": "More"}, EventActor(session_id=_WORKER)),
        ],
        {_WORKER},
    )
    assert facts.progress_at == _START + 120


def test_summary_counts_clean_finishes_timings_and_never_started() -> None:
    now = _START + 3600
    clean = _task(
        requested_at=_START - 4,
        worker_at=_START + 10,
        progress_at=_START + 40,
        finished="done",
        chat_id="c1",
    )
    restarted = _task(
        requested_at=_START - 8, worker_at=_START + 30, finished="done", restarts=1, chat_id="c1"
    )
    cancelled = _task(finished="cancelled", chat_id="c2")
    never = _task(chat_id="c2")
    fresh = TaskFacts(
        project_id="p",
        ticket_id="fresh",
        number=9,
        recorded_at=now - NEVER_STARTED_SECONDS + 1,
        chat_id="c2",
    )
    body = summarize(
        [clean, restarted, cancelled, never, fresh],
        [ChatFacts("c1", items=12), ChatFacts("c2", items=9, pending_prompts=1)],
        now=now,
        blocked_workers=2,
    )
    assert body["attempts"] == 5
    assert body["finished"] == {"clean": 1, "done": 2, "cancelled": 1, "open": 2}
    # Each worst names its task so a slow outlier can be traced to the ticket.
    assert body["timings"]["request_to_recorded"] == {
        "count": 2,
        "median_s": 6,
        "worst_s": 8,
        "worst_task": {"project_id": "p", "ticket_id": restarted.ticket_id, "number": 1},
    }
    assert body["timings"]["recorded_to_worker"] == {
        "count": 2,
        "median_s": 20,
        "worst_s": 30,
        "worst_task": {"project_id": "p", "ticket_id": restarted.ticket_id, "number": 1},
    }
    assert body["timings"]["recorded_to_progress"] == {
        "count": 1,
        "median_s": 40,
        "worst_s": 40,
        "worst_task": {"project_id": "p", "ticket_id": clean.ticket_id, "number": 1},
    }
    # The open task past the threshold never started; the one just recorded hasn't had time.
    assert body["never_started"]["tasks"] == [
        {"project_id": "p", "ticket_id": never.ticket_id, "number": 1}
    ]
    assert body["blocked_on_prompt"] == {"chats": 1, "workers": 2}
    assert body["chat_items"]["per_task"] == 4.2
    assert {chat["chat_id"]: chat["items_per_task"] for chat in body["chat_items"]["chats"]} == {
        "c1": 6.0,
        "c2": 3.0,
    }


def test_summary_keeps_urgent_and_hand_off_numbers_apart() -> None:
    urgent = _task(urgent=True, worker_at=_START + 5, progress_at=_START + 50)
    acked = _task(
        hand_off=True, worker_at=_START + 20, acknowledged=True, finished="done", word_back=True
    )
    silent = _task(hand_off=True)
    body = summarize([urgent, acked, silent], [], now=_START + 60)
    assert body["urgent"]["count"] == 1
    assert body["urgent"]["recorded_to_worker"]["worst_s"] == 5
    assert body["urgent"]["recorded_to_progress"]["median_s"] == 50
    assert body["hand_offs"] == {"sent": 2, "started": 1, "acknowledged": 1, "word_back": 1}
    assert body["chat_items"]["per_task"] is None
    assert body["outcome_lines"] == 1


def test_a_roll_up_is_a_flag_and_the_watch_clearing_it_lets_the_next_one_count() -> None:
    """A parent flagged through its child counts; once the watch takes the label off (here a
    roll-up clearing, then a budget pause), the next stuck label is a new flag."""
    facts = _task()
    person = EventActor(user_id="alice@example.com")
    stuck_edit = {"changes": {"labels": [{"key": "stuck", "value": "Blocked"}]}}
    read_events(
        facts,
        [
            _watch(1, {"kind": "roll_up", "via": "p:child"}, "Flagged Stuck: child is."),
            _event(2, "updated", stuck_edit, person),
            _watch(3, {"kind": "roll_up_cleared"}),
            _event(4, "updated", stuck_edit, person),
            _watch(5, {"kind": "budget_paused"}),
            _watch(6, {"kind": "hand_off_failed"}, "Flagged Stuck: it failed."),
        ],
        set(),
    )
    assert [(flag.kind, flag.caught_by) for flag in facts.flags] == [
        ("rolled_up", "failure_watch"),
        ("stuck", "person"),
        ("hand_off_failed", "failure_watch"),
    ]


def test_an_urgent_ask_is_a_stuck_flag_until_the_watch_withdraws_it() -> None:
    """The Urgent ask puts the stuck label on: a later edit that keeps it isn't another flag,
    and once the watch withdraws the ask, an edit that adds it again is."""
    facts = _task()
    person = EventActor(user_id="alice@example.com")
    stuck_edit = {"changes": {"labels": [{"key": "stuck", "value": "Blocked"}]}}
    read_events(
        facts,
        [
            _watch(1, {"kind": "urgent_asked", "cycle": "c"}),
            _event(2, "updated", stuck_edit, person),
            _watch(3, {"kind": "urgent_ask_withdrawn"}),
            _event(4, "updated", stuck_edit, person),
        ],
        set(),
    )
    assert [(flag.kind, flag.caught_by) for flag in facts.flags] == [
        ("urgent_asked", "failure_watch"),
        ("stuck", "person"),
    ]
