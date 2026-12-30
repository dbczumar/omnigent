"""Scripted-session E2E: the board summary counts only the tasks really in flight.

A real server, no LLM. An agent's front lead files three tasks: one marked done with no pull
request, one held on an open needs-human question, and one left alone. Through the factory
tool gateway, the summary counts none in flight, names the held question once, and lists the
done task as shipped nothing. Each task is read the way the backlog automation reads it.

Run::

    .venv/bin/python -m pytest tests/e2e/test_omni_backlog_in_flight_e2e.py -v
"""

from __future__ import annotations

import json
from typing import Any

from omnigent.factory.stages import DONE
from omnigent.factory.stall import NEEDS_HUMAN_LABEL
from tests.e2e.test_omni_agent_mandate_history_e2e import (
    Server,
    _session_in,
    server,  # noqa: F401
)
from tests.e2e.test_omni_agent_roles_e2e import _tool
from tests.e2e.test_omni_reusable_specialist_e2e import _agent


def _json(text: str) -> Any:
    return json.loads(text)


def test_the_summary_counts_no_task_in_flight_and_names_the_held_question_once(
    server: Server,  # noqa: F811
) -> None:
    builder = _agent(server, "Builder")
    session = _session_in(server, builder)
    done = _json(_tool(server, session, "omni_task_record", title="Marked done, nothing shipped"))
    held = _json(_tool(server, session, "omni_task_record", title="Waiting on attribution"))
    _json(_tool(server, session, "omni_task_record", title="Plain open task"))

    summary = _json(_tool(server, session, "ticket_summary"))
    done_stage = next(row["id"] for row in summary["stages"] if row["outcome"] == DONE)
    _tool(server, session, "ticket_update", ticket_id=done["id"], stage_id=done_stage)
    _tool(
        server,
        session,
        "ticket_update",
        ticket_id=held["id"],
        add_labels=[{"key": NEEDS_HUMAN_LABEL, "value": ""}],
    )

    after = _json(_tool(server, session, "ticket_summary"))
    assert after["in_flight"]["count"] == 0, after["in_flight"]
    assert after["held"]["count"] == 1, after["held"]
    assert len(after["held"]["blockers"]) == 1, after["held"]["blockers"]
    assert after["done_without_pr"]["count"] == 1, after["done_without_pr"]
