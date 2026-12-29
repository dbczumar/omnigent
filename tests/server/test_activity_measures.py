"""Measure events: which ticket writes and prompts log them, once each, without text."""

from __future__ import annotations

import asyncio
import json
import logging
import threading
from typing import Any

import pytest

from omnigent.factory.ticket_store import EventActor, TicketEvent
from omnigent.server.activity_logging import ActivityLog
from omnigent.server.activity_measures import (
    ASK_ANSWERED,
    ASK_RAISED,
    MEASURE_LOG_ENV,
    MEASURE_LOGGER,
    PROMPT_RAISED,
    PROMPT_RESOLVED,
    TICKET_FILED,
    TICKET_FINISHED,
    TICKET_REOPENED,
    MeasureLogObserver,
    PromptMeasures,
    install_activity_measures,
    measure_log_observer_from_env,
    observe_prompt,
    ticket_measures,
)
from tests.server.helpers import observe_activity

#: Text a write carries, none of which a measure may hold.
_TEXTS = ("Ship the release", "Which branch should I cut?", "Use main.", "@dana please")
_AGENT = EventActor(session_id="conv_worker", agent_id="agent_1")
_PERSON = EventActor(user_id="person@example.com")
_ACTIVE = {"id": "in_progress", "name": "In progress", "is_complete": False}
_DONE = {"id": "done", "name": "Done", "is_complete": True, "outcome": "done"}
_CANCELED = {"id": "canceled", "name": "Canceled", "is_complete": True, "outcome": "cancelled"}


def _event(kind: str, payload: dict[str, Any], *, actor: EventActor = _AGENT, at: int = 100):
    return TicketEvent(
        workspace_id=1,
        project_id="proj_1",
        ticket_id="tkt_1",
        id=f"evt_{kind}_{at}",
        position=at,
        kind=kind,
        actor=actor,
        payload=payload,
        created_at=at,
        notification_state=0,
    )


def _moved(to: dict[str, Any], previous: dict[str, Any] | None, *, at: int = 100) -> TicketEvent:
    payload: dict[str, Any] = {"changes": {"stage_id": to["id"]}, "stage": to}
    if previous is not None:
        payload["previous_stage"] = previous
    return _event("updated", payload, at=at)


def _names(events: list[TicketEvent]) -> list[str]:
    return [name for name, _ in ticket_measures(events)]


def _no_text(attributes: dict[str, Any]) -> None:
    for value in attributes.values():
        assert value is None or isinstance(value, (int, float, bool, str)), value
        if isinstance(value, str):
            assert all(text not in value for text in _TEXTS), value
            assert " " not in value, value


# -- tickets ---------------------------------------------------------------------


def test_a_filed_ticket_is_one_measure_with_ids_and_its_time() -> None:
    created = _event(
        "created",
        {"title": _TEXTS[0], "description": _TEXTS[1], "stage": _ACTIVE},
        actor=_PERSON,
        at=1_767_000_000,
    )
    [(name, attributes)] = ticket_measures([created, _event("comment", {"text": _TEXTS[2]})])
    assert name == TICKET_FILED
    assert attributes == {
        "project_id": "proj_1",
        "ticket_id": "tkt_1",
        "event_id": created.id,
        "actor": "person",
        "agent_id": None,
        "actor_session_id": None,
        "at": 1_767_000_000,
    }


def test_a_move_into_an_end_stage_finishes_and_out_of_one_reopens() -> None:
    [(finished, attributes)] = ticket_measures([_moved(_DONE, _ACTIVE)])
    assert (finished, attributes["outcome"], attributes["stage_id"]) == (
        TICKET_FINISHED,
        "done",
        "done",
    )
    assert attributes["actor"] == "agent" and attributes["agent_id"] == "agent_1"
    [(_, cancelled)] = ticket_measures([_moved(_CANCELED, _ACTIVE)])
    assert cancelled["outcome"] == "cancelled"
    [(reopened, attributes)] = ticket_measures([_moved(_ACTIVE, _DONE)])
    assert (reopened, attributes["stage_id"]) == (TICKET_REOPENED, "in_progress")


def test_moves_that_neither_finish_nor_reopen_log_nothing() -> None:
    review = {"id": "review", "name": "In review", "is_complete": False}
    assert _names([_moved(review, _ACTIVE)]) == []
    # From one end stage to another, it was already finished.
    assert _names([_moved(_CANCELED, _DONE)]) == []
    # A label edit or a comment is no move at all.
    assert _names([_event("updated", {"changes": {"labels": []}})]) == []
    assert _names([_event("comment", {"text": _TEXTS[2]})]) == []


def test_an_ask_raised_counts_its_responders_but_never_names_them() -> None:
    asked = _event(
        "ask",
        {
            "reason": "question",
            "responders": ["dana@example.com", "lee@example.com"],
            "question": _TEXTS[1],
            "options": ["main", "release"],
        },
    )
    [(name, attributes)] = ticket_measures([_event("comment", {"text": _TEXTS[1]}), asked])
    assert name == ASK_RAISED
    assert (attributes["reason"], attributes["responders"]) == ("question", 2)
    assert all("example.com" not in str(value) for value in attributes.values())


def test_an_answer_recorded_on_its_comment_and_its_label_edit_counts_once() -> None:
    comment = _event(
        "comment", {"text": _TEXTS[2], "cleared_needs_human": True}, actor=_PERSON, at=101
    )
    cleared = _event(
        "updated", {"changes": {"labels": []}, "cleared_by": "comment"}, actor=_PERSON, at=102
    )
    [(name, attributes)] = ticket_measures([comment, cleared])
    assert (name, attributes["cleared_by"], attributes["actor"]) == (
        ASK_ANSWERED,
        "comment",
        "person",
    )
    merged = _event(
        "comment", {"text": _TEXTS[0], "cleared_needs_human": True, "cleared_by": "merge"}
    )
    assert ticket_measures([merged])[0][1]["cleared_by"] == "merge"


def test_one_write_that_answers_and_finishes_logs_both_in_order() -> None:
    answered = _event("updated", {"changes": {"labels": []}, "cleared_by": "approved"})
    assert _names([answered, _moved(_DONE, _ACTIVE, at=101)]) == [ASK_ANSWERED, TICKET_FINISHED]
    # A move that also answers the ask is one event with both measures.
    both = _moved(_DONE, _ACTIVE)
    both.payload["cleared_by"] = "comment"
    assert _names([both]) == [ASK_ANSWERED, TICKET_FINISHED]


def test_no_ticket_measure_holds_text_or_people() -> None:
    events = [
        _event("created", {"title": _TEXTS[0], "description": _TEXTS[3]}, actor=_PERSON),
        _event("ask", {"reason": "made-up", "question": _TEXTS[1], "responders": ["a@b.c"]}),
        _event("comment", {"text": _TEXTS[2], "cleared_needs_human": True}, actor=_PERSON),
        _event("updated", {"cleared_by": _TEXTS[2]}),
        _moved({**_DONE, "name": _TEXTS[0], "outcome": _TEXTS[1]}, _ACTIVE),
    ]
    measures = ticket_measures(events)
    assert [name for name, _ in measures] == [
        TICKET_FILED,
        ASK_RAISED,
        ASK_ANSWERED,
        TICKET_FINISHED,
    ]
    for _, attributes in measures:
        _no_text(attributes)
        assert "a@b.c" not in attributes.values()
    # Values outside their enumerations fall back rather than pass through.
    assert measures[1][1]["reason"] == "question"
    assert measures[3][1]["outcome"] == "done"


# -- prompts ---------------------------------------------------------------------


def _request(elicitation_id: str = "elicit_1", **params: Any) -> dict[str, Any]:
    return {
        "type": "response.elicitation_request",
        "elicitation_id": elicitation_id,
        "params": {"message": _TEXTS[1], "content_preview": _TEXTS[0], **params},
    }


def _resolved(elicitation_id: str = "elicit_1", **fields: Any) -> dict[str, Any]:
    return {"type": "response.elicitation_resolved", "elicitation_id": elicitation_id, **fields}


def test_a_prompt_is_raised_once_and_resolved_once() -> None:
    prompts = PromptMeasures()
    raised = prompts.measure("conv_a", _request(mode="form"))
    assert raised is not None
    name, attributes = raised
    assert name == PROMPT_RAISED
    assert {k: attributes[k] for k in ("session_id", "elicitation_id", "mode")} == {
        "session_id": "conv_a",
        "elicitation_id": "elicit_1",
        "mode": "form",
    }
    assert isinstance(attributes["at"], int)
    _no_text(attributes)
    # Re-publishing an open request isn't a new prompt.
    assert prompts.measure("conv_a", _request()) is None
    resolved = prompts.measure("conv_a", _resolved(action="accept"))
    assert resolved is not None
    name, attributes = resolved
    assert (name, attributes["action"], attributes["answered"]) == (
        PROMPT_RESOLVED,
        "accept",
        True,
    )
    assert attributes["wait_ms"] >= 0
    _no_text(attributes)
    # Its id is no longer open, so a second resolution isn't counted.
    assert prompts.measure("conv_a", _resolved(action="accept")) is None


def test_a_prompt_no_one_answered_resolves_without_a_verdict() -> None:
    prompts = PromptMeasures()
    prompts.measure("conv_a", _request())
    resolved = prompts.measure("conv_a", _resolved(reason="unanswered"))
    assert resolved is not None
    assert (resolved[1]["action"], resolved[1]["answered"]) == (None, False)


def test_a_childs_prompt_mirrored_on_its_parent_counts_only_on_the_child() -> None:
    prompts = PromptMeasures()
    assert prompts.measure("conv_child", _request()) is not None
    assert prompts.measure("conv_parent", _request(target_session_id="conv_child")) is None
    assert prompts.measure("conv_parent", _resolved(action="decline")) is None
    resolved = prompts.measure("conv_child", _resolved(action="decline"))
    assert resolved is not None and resolved[1]["session_id"] == "conv_child"


def test_prompts_tracked_are_bounded() -> None:
    prompts = PromptMeasures(tracked_max=2)
    for index in range(3):
        prompts.measure("conv_a", _request(f"elicit_{index}"))
    # The oldest was forgotten, so its resolution isn't counted; the newest is.
    assert prompts.measure("conv_a", _resolved("elicit_0")) is None
    assert prompts.measure("conv_a", _resolved("elicit_2")) is not None


# -- delivery --------------------------------------------------------------------


class _Factory:
    """The one runtime method the measures use: registering a ticket listener."""

    def __init__(self) -> None:
        self.listeners: list[Any] = []

    def on_ticket_events(self, listener: Any) -> Any:
        self.listeners.append(listener)
        return lambda: self.listeners.remove(listener)


class _Change:
    def __init__(self, events: list[TicketEvent]) -> None:
        self.events = tuple(events)


async def test_measures_from_another_thread_reach_the_observer_on_the_loop() -> None:
    observer = observe_activity()
    threads: list[threading.Thread] = []
    original = observer.handle

    def handle(activity: ActivityLog) -> None:
        threads.append(threading.current_thread())
        original(activity)

    observer.handle = handle  # type: ignore[method-assign]
    factory = _Factory()
    uninstall = install_activity_measures(factory)  # type: ignore[arg-type]
    try:
        [listener] = factory.listeners
        created = _event("created", {"title": _TEXTS[0]})
        await asyncio.to_thread(listener, _Change([created, _moved(_DONE, _ACTIVE, at=101)]))
        await asyncio.to_thread(observe_prompt, "conv_a", _request())
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert [log.name for log in observer.logs] == [
            TICKET_FILED,
            TICKET_FINISHED,
            PROMPT_RAISED,
        ]
        assert set(threads) == {threading.main_thread()}
        for log in observer.logs:
            assert (log.request, log.body, log.conversation) == (None, None, None)
        assert observer.logs[2].session_id == "conv_a"
        assert "session_id" not in observer.logs[2].attributes
    finally:
        uninstall()
    assert factory.listeners == []
    # Uninstalled, prompts log nothing.
    observe_prompt("conv_a", _request("elicit_2"))
    await asyncio.sleep(0)
    assert len(observer.logs) == 3


async def test_without_an_observer_nothing_is_measured() -> None:
    factory = _Factory()
    uninstall = install_activity_measures(factory)  # type: ignore[arg-type]
    try:
        observe_prompt("conv_a", _request())
        # An observer installed later sees the request's resolution as unknown.
        observer = observe_activity()
        observe_prompt("conv_a", _resolved(action="accept"))
        await asyncio.sleep(0)
        assert observer.logs == []
    finally:
        uninstall()


# -- the log observer --------------------------------------------------------------


def test_the_log_observer_writes_only_measures_as_json(caplog: pytest.LogCaptureFixture) -> None:
    observer = MeasureLogObserver()
    caplog.set_level(logging.INFO, logger=MEASURE_LOGGER)
    observer.handle(ActivityLog(name="comment.created", session_id="conv_a", body=_TEXTS[2]))
    observer.handle(
        ActivityLog(
            name=TICKET_FILED,
            attributes={"project_id": "proj_1", "ticket_id": "tkt_1", "at": 100},
        )
    )
    [record] = [r for r in caplog.records if r.name == MEASURE_LOGGER]
    prefix, _, line = record.getMessage().partition(" ")
    assert prefix == "measure"
    assert json.loads(line) == {
        "measure": TICKET_FILED,
        "session_id": None,
        "project_id": "proj_1",
        "ticket_id": "tkt_1",
        "at": 100,
    }


def test_the_server_writes_measures_only_when_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(MEASURE_LOG_ENV, raising=False)
    assert measure_log_observer_from_env() is None
    monkeypatch.setenv(MEASURE_LOG_ENV, "0")
    assert measure_log_observer_from_env() is None
    monkeypatch.setenv(MEASURE_LOG_ENV, "1")
    assert isinstance(measure_log_observer_from_env(), MeasureLogObserver)


def test_a_push_ok_ask_and_its_sign_off_keep_their_names() -> None:
    asked = _event("ask", {"reason": "push-ok", "responders": ["a@b.c"]})
    signed = _event("updated", {"changes": {"labels": []}, "cleared_by": "push-ok"}, at=101)
    [(_, raised), (_, answered)] = ticket_measures([asked, signed])
    assert (raised["reason"], answered["cleared_by"]) == ("push-ok", "push-ok")


def test_rewording_an_open_ask_raises_no_new_one() -> None:
    reworded = _event(
        "ask", {"reason": "question", "question": _TEXTS[1], "responders": [], "reworded": True}
    )
    assert _names([reworded]) == []


def test_a_prompt_resolved_without_its_verdict_still_counts_as_answered() -> None:
    prompts = PromptMeasures()
    prompts.measure("conv_a", _request())
    resolved = prompts.measure("conv_a", _resolved())
    assert resolved is not None
    assert (resolved[1]["action"], resolved[1]["answered"]) == (None, True)
