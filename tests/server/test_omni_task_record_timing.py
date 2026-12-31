"""A chat's record call logs how long each of its steps took, so a slow record can be
traced to the step that held it up."""

from __future__ import annotations

import logging
import re
from typing import Any

import pytest

from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    client_for,  # noqa: F401
)
from tests.server.test_omni_agent_create import _omni_with_team
from tests.server.test_omni_agent_scope import _session
from tests.server.test_omni_agent_sessions import _register
from tests.server.test_omni_task_sources import _record, _said

pytestmark = pytest.mark.asyncio

_TIMING = re.compile(r"Task record timing: chat=(\S+) outcome=(\S+) total_ms=(\d+) (.*)")


def _timings(caplog: pytest.LogCaptureFixture) -> list[tuple[str, str, int, dict[str, int]]]:
    rows = []
    for record in caplog.records:
        match = _TIMING.fullmatch(record.getMessage())
        if match is None:
            continue
        stages = dict(part.split("=") for part in match[4].split())
        rows.append((match[1], match[2], int(match[3]), {k: int(v) for k, v in stages.items()}))
    return rows


async def test_a_record_call_logs_each_steps_time_once(
    client_for: Any,  # noqa: F811
    db_uri: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="omnigent.omni_agents.tools")
    client = client_for("factory")
    unregister = _register(client)
    try:
        board = await _omni_with_team(client, db_uri)
        chat = _session(db_uri, board, ALICE)
        _said(db_uri, chat, "Please look into why sign-in is slow this morning.")
        await _record(client, chat, title="Look into slow sign-in")
        # A repeat returns the first task, and its time is logged as well.
        await _record(client, chat, title="Look into slow sign-in")
    finally:
        for stop in unregister:
            stop()

    first, repeat = _timings(caplog)
    assert first[1] == "filed" and repeat[1] == "filed"
    assert first[0] == repeat[0]
    filed = first[3]
    for stage in ("project", "source", "lock_wait", "duplicate_check", "create", "card"):
        assert stage in filed, filed
    stage_names = list(filed)
    assert stage_names.index("lock_wait") < stage_names.index("create")
    assert sum(filed.values()) <= first[2] + len(filed)
    assert list(repeat[3])[-1] == "duplicate_check"
