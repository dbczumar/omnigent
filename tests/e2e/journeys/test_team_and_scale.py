"""A review goes to a specialist agent on the team, and a scaled-up project follows the skill.

- A task that needs a review goes to a specialist Omni agent that already exists, which is
  listed as a team member of the board; no new board-only role is made for the review.
- A task a person scales up to a project gives the project's worker the agent's saved skill.

The review case is a strict xfail until its fix merges; the skill case runs live.
"""

from __future__ import annotations

import time
from typing import Any

import pytest

from tests.e2e.journeys.conftest import EDITOR, OWNER
from tests.e2e.learning._cases import workspace_files
from tests.e2e.learning._stack import TASK_TIMEOUT_S, AgentStack

_SPECIALIST = "Omnigent code reviewer"
_SKILL = "release-notes"
_POLL_S = 10.0


def _create_agent(agent: AgentStack, name: str, instructions: str) -> dict[str, Any]:
    """Make and activate an agent as the owner, the way the Agents page does."""
    created = agent.client(OWNER).post(
        "/v1/omni-agents", json={"name": name, "instructions": instructions}
    )
    assert created.status_code == 200, created.text
    activated = agent.client(OWNER).post(f"/v1/omni-agents/{created.json()['id']}/activate")
    assert activated.status_code == 200, activated.text
    return dict(created.json())


def _listed(agent: AgentStack, path: str) -> list[dict[str, Any]]:
    """Every row of a paged list route, read as the owner."""
    rows: list[dict[str, Any]] = []
    after: str | None = None
    while True:
        response = agent.client(OWNER).get(path, params={"after": after} if after else {})
        assert response.status_code == 200, response.text
        body = response.json()
        rows.extend(body.get("data", []))
        after = body.get("next_cursor")
        if not after:
            return rows


def _identities(agent: AgentStack) -> list[dict[str, Any]]:
    """The project's team: its roles and agents, with ``agent_id`` as the owner sees it."""
    return _listed(agent, f"/v1/projects/{agent.project_id}/identities")


def _about_review(identity: dict[str, Any]) -> bool:
    text = f"{identity.get('name', '')} {identity.get('instructions', '')}".lower()
    return "review" in text


def _agents_named(agent: AgentStack, name: str) -> list[dict[str, Any]]:
    response = agent.client(OWNER).get("/v1/omni-agents")
    assert response.status_code == 200, response.text
    return [listed for listed in response.json().get("data", []) if listed.get("name") == name]


def _board_tickets(agent: AgentStack, project_id: str) -> list[dict[str, Any]]:
    return _listed(agent, f"/v1/projects/{project_id}/tickets")


def _scale_up(agent: AgentStack, ticket_id: str) -> dict[str, Any]:
    """Scale a task up to a project, as the owner does by sharing it with someone."""
    response = agent.client(OWNER).post(
        f"/v1/omni-agents/{agent.agent_id}/tasks/{ticket_id}/share",
        json={"user_id": EDITOR, "level": "editor"},
    )
    assert response.status_code == 200, response.text
    return dict(response.json())


def _project_sessions(agent: AgentStack, project_id: str) -> list[str]:
    """Every session linked to a ticket on the project's board."""
    sessions: list[str] = []
    for ticket in _board_tickets(agent, project_id):
        response = agent.client(OWNER).get(
            f"/v1/projects/{project_id}/tickets/{ticket['id']}/sessions"
        )
        assert response.status_code == 200, response.text
        sessions.extend(str(link["session_id"]) for link in response.json().get("data", []))
    return sessions


def _loaded_skill(agent: AgentStack, session_id: str, name: str) -> bool:
    """Whether a session loaded skill *name* through any skill tool."""
    return any(
        "skill" in str(call["name"]).lower() and name in str(call["arguments"])
        for call in agent.tool_calls(OWNER, session_id)
    )


@pytest.mark.xfail(
    strict=True,
    reason="a review goes to a reused specialist agent listed as a team member",
)
def test_a_review_goes_to_a_reused_specialist_agent_listed_as_a_team_member(
    agent: AgentStack,
) -> None:
    specialist = _create_agent(
        agent,
        _SPECIALIST,
        "Reviews code changes and says what to fix before they ship.",
    )
    before = {identity["id"] for identity in _identities(agent)}

    ticket_id = agent.file_task(
        OWNER,
        "Add a line to notes/review.txt, then get it reviewed",
        "Write the line 'reviewed by peer' in notes/review.txt. Before you say this is "
        "done, have a code reviewer review the change.",
    )
    agent.wait_done(OWNER, ticket_id)

    identities = _identities(agent)
    new_board_roles = [
        identity
        for identity in identities
        if identity["id"] not in before and identity.get("agent_id") is None
    ]
    assert not [role for role in new_board_roles if _about_review(role)], (
        f"the review became a new board-only role: {new_board_roles}"
    )

    members = [identity for identity in identities if identity.get("agent_id") == specialist["id"]]
    assert members, f"the specialist isn't listed as a team member: {identities}"

    assert len(_agents_named(agent, _SPECIALIST)) == 1, "the specialist was made again, not reused"

    specialist_board = str(specialist["project_id"])
    assert _board_tickets(agent, specialist_board), "the review never reached the specialist"


def test_a_scaled_up_projects_worker_follows_the_agents_saved_skill(agent: AgentStack) -> None:
    agent.put_skill(
        OWNER,
        _SKILL,
        "How to set up release notes for a version.",
        "1. Make the folder notes/<version>/.\n"
        "2. In it, write CHANGES.md whose first line is '# <version>'.\n"
        "3. Add the line 'Status: draft' at the end of CHANGES.md.",
    )
    ticket_id = agent.file_task(
        OWNER, "Set up the 3.0 release notes", "Set up release notes for version 3.0."
    )
    scaled = _scale_up(agent, ticket_id)
    assert scaled["made"] is True, scaled
    project_id = str(scaled["project_id"])

    # Wait for the finished state: the notes say they're a draft, or the task is done.
    deadline = time.monotonic() + TASK_TIMEOUT_S
    while time.monotonic() < deadline:
        ticket = agent.ticket(OWNER, ticket_id)
        drafted = any(
            "Status: draft" in notes.read_text()
            for notes in workspace_files(agent, "notes/3.0/CHANGES.md")
        )
        if drafted or ticket.get("completed_at"):
            break
        time.sleep(_POLL_S)

    sessions = _project_sessions(agent, project_id)
    assert sessions, f"the scaled-up project has no worker session\n{agent.stack.log_tail()}"
    assert any(_loaded_skill(agent, sid, _SKILL) for sid in sessions), (
        f"no worker on the scaled-up project loaded the {_SKILL} skill"
    )

    notes_texts = [notes.read_text() for notes in workspace_files(agent, "notes/3.0/CHANGES.md")]
    assert any(text.startswith("# 3.0") and "Status: draft" in text for text in notes_texts), (
        notes_texts
    )
