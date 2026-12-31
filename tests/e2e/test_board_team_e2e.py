"""A board's team of Omni Agents through a real server.

Runs like the back office test: a real server, no LLM, and each session calling the
Factory tool gateway the way its tool bridge does. An agent's back office and a person's
project's Lead each record an existing specialist agent for a kind of work, then hand it
a ticket: filed on the specialist's board and placed under their own ticket, where it
shows as a child with its live stage. A later ticket of that kind finds the same member.
"""

from __future__ import annotations

import json
from typing import Any

from omnigent.factory.identity_store import (
    BACK_OFFICE_IDENTITY_UUID,
    LEAD_IDENTITY_UUID,
    SqlAlchemyProjectIdentityStore,
)
from omnigent.stores.conversation_store import PROJECT_IDENTITY_LABEL_KEY
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from tests.e2e.test_omni_agent_back_office_e2e import _bound, _worker
from tests.e2e.test_omni_agent_mandate_history_e2e import (
    Server,
    _session_in,
    server,  # noqa: F401
)
from tests.e2e.test_omni_agent_roles_e2e import _tool


def _json(text: str) -> Any:
    return json.loads(text)


def _board(served: Server, name: str, config: dict[str, Any]) -> str:
    created = served.http.post(
        "/v1/projects", json={"name": name, "config": {**config, "host_type": "managed"}}
    )
    assert created.status_code == 200, created.text
    return str(created.json()["id"])


def _specialist(served: Server, readers: list[str]) -> str:
    """An existing Code Reviewer agent whose board lets *readers* file on it."""
    reviewer = _board(served, "Code Reviewer", {"omni_agent": {"v": 1, "instructions": "Review."}})
    activated = served.http.post(f"/v1/omni-agents/{reviewer}/activate")
    assert activated.status_code == 200, activated.text
    opened = served.http.patch(
        f"/v1/projects/{reviewer}/factory/settings", json={"board_readers": readers}
    )
    assert opened.status_code == 200, opened.text
    return reviewer


def _lead(served: Server, project_id: str) -> dict[str, str]:
    """A plain project's live Lead session: a person's project starts it from the web."""
    session = _session_in(served, project_id)
    session_id = session["X-Omnigent-Session-Id"]
    SqlAlchemyConversationStore(served.db_uri).set_labels(
        session_id, {PROJECT_IDENTITY_LABEL_KEY: LEAD_IDENTITY_UUID}
    )
    assert SqlAlchemyProjectIdentityStore(served.db_uri).set_active_session(
        project_id, LEAD_IDENTITY_UUID, session_id
    )
    return session


def _hand_off(served: Server, session: dict[str, str], own_ticket: str, title: str) -> str:
    """Give *own_ticket*'s review to the team's code-review member; returns its board."""
    [member] = _json(_tool(served, session, "team_list", kind="code-review"))["data"]
    target = member["agent_id"]
    filed = _json(
        _tool(
            served,
            session,
            "project_ticket_file",
            project_id=target,
            title=title,
            description="Please review.",
        )
    )
    _tool(
        served,
        session,
        "ticket_child_place",
        ticket_id=own_ticket,
        child_ticket_id=filed["id"],
        child_project_id=target,
    )
    family = _json(_tool(served, session, "ticket_children", ticket_id=own_ticket))
    child = next(link for link in family["children"] if link["ticket_id"] == filed["id"])
    # The child shows with its live state on the member's board.
    assert child["project_id"] == target
    assert child["ticket"]["stage_id"] and child["ticket"]["is_complete"] is False
    return str(target)


def test_an_agents_back_office_and_a_projects_lead_each_assemble_a_team(
    server: Server,  # noqa: F811
) -> None:
    agent = _board(server, "Omni", {"omni_agent": {"v": 1, "instructions": "Ship code."}})
    activated = server.http.post(f"/v1/omni-agents/{agent}/activate")
    assert activated.status_code == 200, activated.text
    project = _board(server, "Launch", {})
    enabled = server.http.put(f"/v1/projects/{project}/factory", json={"enabled": True})
    assert enabled.status_code == 200, enabled.text
    reviewer = _specialist(server, [agent, project])

    # The agent's own board: its back office records the specialist and hands it the work.
    front = _session_in(server, agent)
    task = _json(_tool(server, front, "omni_task_record", title="Review the parser change"))
    office = _bound(server, _worker(server, agent, task["id"], BACK_OFFICE_IDENTITY_UUID))
    assert _json(_tool(server, office, "team_list", kind="code-review"))["data"] == []
    added = _json(_tool(server, office, "team_add", agent_id=reviewer, kind="code-review"))
    assert added["recorded"] is True and added["can_file"] is True
    assert _hand_off(server, office, task["id"], "Review the parser change") == reviewer

    # A person's project: its Lead records the same specialist for its own team.
    lead = _lead(server, project)
    filed = _json(_tool(server, lead, "ticket_create", title="Ship v2"))
    added = _json(_tool(server, lead, "team_add", agent_id=reviewer, kind="code-review"))
    assert added["recorded"] is True
    first = _hand_off(server, lead, filed["id"], "Review the launch checklist")
    # A second ticket of the kind goes to the member already recorded.
    again = _json(_tool(server, lead, "ticket_create", title="Ship the release notes"))
    assert _hand_off(server, lead, again["id"], "Review the release notes") == first == reviewer

    listed = server.http.get(f"/v1/projects/{project}/team")
    assert listed.status_code == 200, listed.text
    assert [(m["kind"], m["name"]) for m in listed.json()["data"]] == [
        ("code-review", "Code Reviewer")
    ]
