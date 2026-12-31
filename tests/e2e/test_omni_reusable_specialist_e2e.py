"""Scripted-session E2E: two agents each need a code review; one specialist does both.

Not the real-model check: a real server, no LLM, each session calling the Factory tool
gateway the way its tool bridge does (as the back-office e2e runs). Omni's back office
finds no reviewer, so it makes one and files Omni's review there. Docs' back office finds
that reviewer and, once its person allows it, picks it so its board may file there, and files
Docs' review on it. The
reviewer's worker on the first review saves what it learned to its board's memory, and
its worker on the second reads it back.

Run::

    .venv/bin/python -m pytest tests/e2e/test_omni_reusable_specialist_e2e.py -v
"""

from __future__ import annotations

import json
from typing import Any

from omnigent.factory.identity_store import BACK_OFFICE_IDENTITY_UUID
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.e2e.test_omni_agent_back_office_e2e import _bound, _coordinator, _worker
from tests.e2e.test_omni_agent_mandate_history_e2e import (
    Server,
    _session_in,
    server,  # noqa: F401
)
from tests.e2e.test_omni_agent_roles_e2e import _tool

REVIEWER = "Omnigent code reviewer"
LEARNED = "/project/gotchas/deploy-script"
LESSON = "deploy.sh needs --dry-run tested against staging, not only locally."


def _json(text: str) -> Any:
    return json.loads(text)


def _agent(served: Server, name: str) -> str:
    created = served.http.post(
        "/v1/projects",
        json={
            "name": name,
            # A managed runtime, so the agent's roles start sessions with no connected host.
            "config": {
                "omni_agent": {"v": 1, "instructions": f"{name}: make changes for me."},
                "host_type": "managed",
            },
        },
    )
    assert created.status_code == 200, created.text
    agent = created.json()["id"]
    activated = served.http.post(f"/v1/omni-agents/{agent}/activate")
    assert activated.status_code == 200, activated.text
    return agent


def _back_office_for(served: Server, agent: str, title: str) -> tuple[dict[str, str], str]:
    """The back office the server starts on a task the agent's front lead records, and
    that task's id."""
    task = _json(_tool(served, _session_in(served, agent), "omni_task_record", title=title))
    worker = _bound(served, _worker(served, agent, task["id"], BACK_OFFICE_IDENTITY_UUID))
    return worker, task["id"]


def _run_managed(served: Server, agent: str, owner: str | None) -> None:
    """Start *agent*'s sessions on the managed runtime, as the agents made here do."""
    projects = SqlAlchemyProjectStore(served.db_uri)
    project = projects.get(agent, user_id=owner)
    assert project is not None
    projects.update(agent, user_id=owner, config={**project.config, "host_type": "managed"})


def _reviewer_worker(
    served: Server, coordinator: dict[str, str], reviewer: str, ticket_id: str, role_id: str
) -> dict[str, str]:
    """The reviewer's coordinator assigns a filed review to its role; that worker starts."""
    _tool(
        served,
        coordinator,
        "ticket_update",
        ticket_id=ticket_id,
        add_labels=[{"key": "assignee", "value": f"identity:{role_id}"}],
    )
    return _bound(served, _worker(served, reviewer, ticket_id, role_id))


def test_one_reviewer_does_two_agents_reviews_and_remembers_between_them(
    server: Server,  # noqa: F811
) -> None:
    omni = _agent(server, "Omni")
    docs = _agent(server, "Docs")

    # Omni's review: no reviewer yet, so its back office makes one and files the review.
    office, _task = _back_office_for(server, omni, "Review the deploy fix")
    listed = _json(_tool(server, office, "agent_list"))["data"]
    assert REVIEWER not in {row["name"] for row in listed}
    made = _json(
        _tool(
            server,
            office,
            "omni_agent_create",
            name=REVIEWER,
            description="Reviews code changes before they merge",
            instructions="Review each change for bugs and missing tests.",
            kind="code-review",
        )
    )
    reviewer = made["id"]
    _run_managed(server, reviewer, made["owner"])
    assert (made["kind"], made["parent_id"]) == ("code-review", omni)
    first = _json(
        _tool(server, office, "project_ticket_file", project_id=reviewer, title="Review deploy")
    )

    # The reviewer does it with a role of its own, and saves what it learned.
    coordinator = _bound(server, _coordinator(server, reviewer))
    role = _json(
        _tool(
            server,
            coordinator,
            "identity_create",
            name="Reviewer",
            instructions="Review one change.",
        )
    )
    worker = _reviewer_worker(server, coordinator, reviewer, first["id"], role["id"])
    _tool(
        server,
        worker,
        "memory_write",
        path=LEARNED,
        text=LESSON,
        source={"kind": "file", "ref": "deploy.sh"},
    )

    # Docs' review: its back office reuses the reviewer instead of making its own.
    office, docs_task = _back_office_for(server, docs, "Review the docs build change")
    rows = {row["name"]: row for row in _json(_tool(server, office, "agent_list"))["data"]}
    assert rows[REVIEWER]["id"] == reviewer and rows[REVIEWER]["can_file"] is False
    # Omni made the reviewer, not Docs, so Docs' task asks its person once first.
    asked = _json(_tool(server, office, "omni_agent_use", agent_id=reviewer, kind="code-review"))
    assert (asked["can_file"], asked["asked"]) == (False, True)
    allowed = server.http.post(
        f"/v1/projects/{docs}/tickets/{docs_task}/comments", json={"text": "Allow"}
    )
    assert allowed.status_code == 200, allowed.text
    picked = _json(_tool(server, office, "omni_agent_use", agent_id=reviewer, kind="code-review"))
    assert picked == {"id": reviewer, "name": REVIEWER, "kind": "code-review", "can_file": True}
    second = _json(
        _tool(server, office, "project_ticket_file", project_id=reviewer, title="Review docs")
    )

    # The request names the Docs task it came from, and that task names where it went.
    request = _json(_tool(server, coordinator, "ticket_get", ticket_id=second["id"]))
    assert f"Request from project {docs}, task {docs_task}" in request["description"]
    events = _json(_tool(server, office, "ticket_events", ticket_id=docs_task))
    assert any(second["id"] in str(event) for event in events["data"])

    # The same reviewer takes it, and its worker reads what the first review saved.
    worker = _reviewer_worker(server, coordinator, reviewer, second["id"], role["id"])
    assert LESSON in _tool(server, worker, "memory_read", path=LEARNED)
    names = [row["name"] for row in server.http.get("/v1/omni-agents").json()["data"]]
    assert names.count(REVIEWER) == 1
