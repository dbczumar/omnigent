"""Two kinds of work in the chat get two categories, and the Tasks list filters to one.

A real server, no LLM: the front lead's session calls the tool gateway the way its tool
bridge does. It records two incidents and a release, the second incident spelled another
way, and ``/v1/factory/tasks`` lists each task's category and labels and, given a
category, only that category's tasks.
"""

from __future__ import annotations

import json
from typing import Any

from tests.e2e.test_omni_agent_mandate_history_e2e import (
    Server,
    _session_in,
    server,  # noqa: F401
)
from tests.e2e.test_omni_agent_roles_e2e import _tool


def _tasks(served: Server, board: str, **params: str) -> list[dict[str, Any]]:
    listed = served.http.get(
        "/v1/factory/tasks", params={"show": "all", "project": board, **params}
    )
    assert listed.status_code == 200, listed.text
    return listed.json()["data"]


def test_two_kinds_of_work_get_categories_and_a_filter_shows_one(
    server: Server,  # noqa: F811
) -> None:
    created = server.http.post(
        "/v1/projects",
        json={
            "name": "Omni",
            "config": {
                "omni_agent": {"v": 1, "instructions": "Run the shop's services."},
                "host_type": "managed",
            },
        },
    )
    assert created.status_code == 200, created.text
    board = created.json()["id"]
    activated = server.http.post(f"/v1/omni-agents/{board}/activate")
    assert activated.status_code == 200, activated.text

    front = _session_in(server, board)

    def record(title: str, category: str) -> dict[str, Any]:
        return json.loads(_tool(server, front, "omni_task_record", title=title, category=category))

    outage = record("Sign-in is down", "Incidents")
    release = record("Ship 2.1", "Releases")
    checkout = record("Checkout errors", "incidents")
    assert checkout["categories"] == ["Incidents", "Releases"]

    rows = {row["id"]: row for row in _tasks(server, board)}
    assert [rows[task["id"]]["category"] for task in (outage, release, checkout)] == [
        "Incidents",
        "Releases",
        "Incidents",
    ]
    assert {"key": "category", "value": "Releases"} in rows[release["id"]]["labels"]

    incidents = _tasks(server, board, category="Incidents")
    assert sorted(row["title"] for row in incidents) == ["Checkout errors", "Sign-in is down"]
