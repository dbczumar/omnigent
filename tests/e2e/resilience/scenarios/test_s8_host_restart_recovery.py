"""S8: an opted-in host restarts mid-turn and comes straight back.

A supervisor restart SIGTERMs the host daemon with its runners and starts it
again within seconds, so the host is back before the server's runner grace
ends. A host that opted in to session recovery promises that the cut turn
resumes on its own, without the user sending anything.
"""

from __future__ import annotations

import time
from collections.abc import Callable

import pytest

from omnigent.session_recovery import RECOVERY_NOTICE
from tests.e2e.resilience.lab.driver import SessionDriver
from tests.e2e.resilience.lab.lab import Lab, message_text

_RESUME_TIMEOUT_S = 240.0


def _resumed(lab: Lab, session_id: str) -> bool:
    return any(
        item.get("type") == "message"
        and item.get("role") == "user"
        and RECOVERY_NOTICE in message_text(item)
        for item in lab.items(session_id)
    )


@pytest.mark.timeout(600)
def test_s8_quick_host_restart_resumes_the_cut_turn(lab_factory: Callable[..., Lab]) -> None:
    lab = lab_factory(recover_interrupted_sessions=True)
    driver = SessionDriver.create(lab, "codex")
    driver.round_trip()
    driver.start_tool_turn(300)

    lab.restart_host()

    deadline = time.monotonic() + _RESUME_TIMEOUT_S
    while not _resumed(lab, driver.session_id):
        if time.monotonic() > deadline:
            snapshot = lab.snapshot(driver.session_id)
            pytest.fail(
                "the cut turn was not resumed: "
                f"status={snapshot.get('status')!r} "
                f"last_task_error={snapshot.get('last_task_error')!r}"
            )
        time.sleep(2.0)
