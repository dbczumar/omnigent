"""A task's state, progress and Done are read from its milestones in one fixed order."""

from __future__ import annotations

import pytest

from omnigent.factory.asks import Ask
from omnigent.factory.milestones import Milestone, brief, progress
from omnigent.factory.stages import project_stages
from omnigent.factory.ticket_store import Ticket, TicketRef

_STAGES = project_stages({})
_QUESTION = Ask(reason="question", responders=("alice@example.com",), question="Which day?")


def _milestone(index: int, status: str) -> Milestone:
    stage = {"done": "done", "open": "open"}.get(status, "in_progress")
    labels = {
        "stuck": [{"key": "stuck", "value": "worker down"}],
        "dropped": [{"key": "dropped-by", "value": "bob@example.com"}],
    }.get(status, [])
    if status == "gone":
        return Milestone(TicketRef("p", f"t{index}"), None, None, False, None, False)
    ticket = Ticket(
        project_id="p",
        id=f"t{index}",
        title=f"Step {index}",
        description="",
        stage_id=stage,
        labels=labels,
        related_ids=[],
        latest_update="",
        requested_by=None,
        comment_count=0,
        next_event_position=1,
        created_at=0,
        updated_at=0,
    )
    return Milestone(
        TicketRef("p", ticket.id),
        ticket,
        _STAGES.get(stage),
        stage == _STAGES.initial.id,
        _QUESTION if status == "waiting" else None,
        True,
    )


# (milestone statuses, task asks, task done) -> (state, done, total, closes)
@pytest.mark.parametrize(
    ("statuses", "task_asks", "task_done", "expected"),
    [
        (["done", "active", "open"], False, False, ("in_progress", 1, 3, False)),
        # A question beats a stall, and a task's own question counts like a milestone's.
        (["stuck", "waiting", "open"], False, False, ("waiting", 0, 3, False)),
        (["stuck", "active", "open"], True, False, ("waiting", 0, 3, False)),
        (["done", "stuck", "open"], False, False, ("stuck", 1, 3, False)),
        # A dropped or vanished milestone doesn't count, even last.
        (["done", "active", "dropped", "gone"], False, False, ("in_progress", 1, 2, False)),
        # Only every counted milestone done closes the task; a done one moved or left
        # last while another is open doesn't.
        (["active", "done", "dropped"], False, False, ("in_progress", 1, 2, False)),
        (["done", "done", "dropped"], False, False, ("done", 2, 2, True)),
        (["done", "done"], False, True, ("done", 2, 2, False)),
        # A stall on a finished milestone isn't the task's.
        (["done", "open"], False, False, ("in_progress", 1, 2, False)),
    ],
)
def test_task_state_grid(
    statuses: list[str],
    task_asks: bool,
    task_done: bool,
    expected: tuple[str, int, int, bool],
) -> None:
    milestones = [_milestone(index, status) for index, status in enumerate(statuses)]
    derived = progress(
        _STAGES.get("done" if task_done else "in_progress"),
        _QUESTION if task_asks else None,
        milestones,
    )
    assert derived is not None
    assert (derived.state, derived.done, derived.total, derived.closes) == expected
    assert brief(derived)


def test_a_ticket_without_counted_milestones_is_not_a_task() -> None:
    assert progress(_STAGES.get("open"), None, []) is None
    assert progress(_STAGES.get("open"), None, [_milestone(0, "dropped")]) is None


@pytest.mark.parametrize(
    ("statuses", "task_done", "expected"),
    [
        (["done"], False, "Done: 1 milestone finished."),
        (["done", "done", "dropped"], False, "Done: all 2 milestones finished."),
        # Closed with milestones open, it says how many finished, as its progress does.
        (["done", "active", "open", "open"], True, "Done with 1 of 4 milestones finished."),
        (["active"], True, "Done with 0 of 1 milestone finished."),
        (["done", "active"], False, "1 of 2 milestones done. Next: “Step 1”."),
        (["active"], False, "0 of 1 milestone done. Next: “Step 0”."),
    ],
)
def test_a_brief_counts_as_its_progress_does(
    statuses: list[str], task_done: bool, expected: str
) -> None:
    milestones = [_milestone(index, status) for index, status in enumerate(statuses)]
    derived = progress(_STAGES.get("done" if task_done else "in_progress"), None, milestones)
    assert derived is not None
    assert brief(derived) == expected
