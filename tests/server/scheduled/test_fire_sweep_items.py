"""Which session a run for one listed item may read its item from."""

from __future__ import annotations

from types import SimpleNamespace

from omnigent.entities import ScheduledTaskRun
from omnigent.omni_agents.automations import MatchSource
from omnigent.server.scheduled.fire import _ran_in

_TASK = SimpleNamespace(id="sweep-task")


def _store(*runs: ScheduledTaskRun) -> SimpleNamespace:
    by_id = {run.id: run for run in runs}
    return SimpleNamespace(get_run=by_id.get)


def _check(task_id: str, conversation_id: str | None) -> ScheduledTaskRun:
    return ScheduledTaskRun(
        id="check-run",
        scheduled_task_id=task_id,
        status="succeeded",
        scheduled_at=0,
        conversation_id=conversation_id,
    )


def test_an_item_is_read_from_the_new_session_its_own_sweep_ran_in() -> None:
    source = MatchSource("sweep-session", "check-run", 0)
    assert _ran_in(_store(_check("sweep-task", "sweep-session")), _TASK, source)


def test_an_item_key_naming_another_session_or_automation_reads_nothing() -> None:
    source = MatchSource("sweep-session", "check-run", 0)
    # Another automation's run, or a run whose session isn't the one named.
    assert not _ran_in(_store(_check("other-task", "sweep-session")), _TASK, source)
    assert not _ran_in(_store(_check("sweep-task", "someone-elses-session")), _TASK, source)
    assert not _ran_in(_store(), _TASK, source)
