"""The long-turn guard's per-session record: one count per turn, capped to a label's size."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from omnigent.entities import Project
from omnigent.omni_agents.inline_jobs import (
    INLINE_JOB_GUARD_LABEL_KEY,
    INLINE_JOB_WRITE_LIMIT_S,
    OVERRIDDEN,
    REFUSED,
    guard_record,
    record_inline_job_verdict,
)
from omnigent.omni_agents.orchestration_health import hand_off_guard


@dataclass
class _Conversation:
    labels: dict[str, str] = field(default_factory=dict)


class _Store:
    """Only the label and listing calls the recorder and the scorecard make.

    Stands in for the conversation store so a record's turns and a board's size can be set
    directly; the recorder and the scorecard read are what's under test.
    """

    def __init__(self) -> None:
        self.labels: dict[str, dict[str, str]] = {}
        self.board_ids: list[str] = []
        self.conflicts = 0

    def get_labels(self, conversation_id: str, keys: tuple[str, ...]) -> dict[str, str]:
        own = self.labels.get(conversation_id, {})
        return {key: own[key] for key in keys if key in own}

    def set_labels_if_match(
        self, conversation_id: str, expected: dict[str, Any], updates: dict[str, str]
    ) -> bool:
        if self.conflicts:
            self.conflicts -= 1
            return False
        own = self.labels.setdefault(conversation_id, {})
        if any(own.get(key) != value for key, value in expected.items()):
            return False
        own.update(updates)
        return True

    def list_project_conversation_ids_page(
        self, _project_id: str, *, after: str | None = None, limit: int = 128
    ) -> list[str]:
        start = self.board_ids.index(after) + 1 if after is not None else 0
        return self.board_ids[start : start + limit]

    def get_conversations(
        self, ids: list[str], *, label_keys: tuple[str, ...] | None = None
    ) -> dict[str, _Conversation]:
        return {
            conversation_id: _Conversation(dict(self.labels.get(conversation_id, {})))
            for conversation_id in ids
        }


class _Broken(_Store):
    def get_labels(self, conversation_id: str, keys: tuple[str, ...]) -> dict[str, str]:
        raise RuntimeError("database is down")


def _record(store: _Store, verdict: str, turn: float, conversation_id: str = "c") -> None:
    record_inline_job_verdict(store, conversation_id, verdict, turn)  # type: ignore[arg-type]


def test_each_turn_counts_once_and_old_turns_drop_off_under_the_cap() -> None:
    store = _Store()
    for _ in range(3):
        _record(store, REFUSED, 1_000.4)
    _record(store, OVERRIDDEN, 1_000.4)
    totals, turns = guard_record(store.labels["c"][INLINE_JOB_GUARD_LABEL_KEY])
    assert totals == {REFUSED: 1, OVERRIDDEN: 1}
    assert turns == [(1_000, "ro")]

    for turn in range(2_000_000_000, 2_000_000_040):
        store.conflicts = 1  # a concurrent write: the recorder rereads and retries
        _record(store, REFUSED, turn)
    value = store.labels["c"][INLINE_JOB_GUARD_LABEL_KEY]
    assert len(value) <= 256
    totals, turns = guard_record(value)
    assert totals == {REFUSED: 41, OVERRIDDEN: 1}
    assert turns[-1] == (2_000_000_039, "r")
    assert len(turns) < 41


def test_a_broken_store_or_a_bad_record_counts_nothing_and_never_raises() -> None:
    _record(_Broken(), REFUSED, 1_000)
    store = _Store()
    store.conflicts = 10
    _record(store, REFUSED, 1_000)
    assert store.labels == {}
    assert guard_record("not json") == ({REFUSED: 0, OVERRIDDEN: 0}, [])
    assert guard_record('{"n":[1]}') == ({REFUSED: 0, OVERRIDDEN: 0}, [])


def test_the_scorecard_counts_turns_in_the_window_and_marks_a_floor() -> None:
    since = 10_000
    store = _Store()
    store.board_ids = ["old", "edge", "full", "kept"]
    _record(store, REFUSED, since - 5_000, "old")
    # Started before the window, but guarded only once it ran the limit: inside it.
    _record(store, OVERRIDDEN, since - INLINE_JOB_WRITE_LIMIT_S + 1, "edge")
    _record(store, REFUSED, since - 5_000, "kept")
    _record(store, REFUSED, since + 10, "kept")
    for turn in range(since, since + 40):
        _record(store, REFUSED, turn, "full")
    board = Project(id="b", name="Board", user_id=None, created_at=0)

    body = hand_off_guard(store, [board], since)  # type: ignore[arg-type]

    by_session = {
        entry["session_id"]: (entry["refused"], entry["overridden"], entry["floor"])
        for entry in body["sessions"]
    }
    assert "old" not in by_session
    assert by_session["edge"] == (0, 1, False)
    assert by_session["kept"] == (1, 0, False)
    # Older turns in the window dropped off its record, so its count is at least this.
    refused, overridden, floor = by_session["full"]
    assert (overridden, floor) == (0, True)
    assert 0 < refused < 40
    assert (body["refused"], body["overridden"], body["truncated"]) == (refused + 1, 1, False)


def test_the_scorecard_says_when_a_board_had_more_sessions_than_it_read() -> None:
    from omnigent.omni_agents import orchestration_health

    store = _Store()
    board = Project(id="b", name="Board", user_id=None, created_at=0)
    pages = orchestration_health._GUARD_SCAN_PAGES
    size = orchestration_health._GUARD_SCAN_PAGE
    store.board_ids = [f"s{index:06d}" for index in range(pages * size)]
    assert hand_off_guard(store, [board], 0)["truncated"] is False  # type: ignore[arg-type]
    store.board_ids.append("s999999")
    assert hand_off_guard(store, [board], 0)["truncated"] is True  # type: ignore[arg-type]
