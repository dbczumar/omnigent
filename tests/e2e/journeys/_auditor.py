"""What the auditor journeys read: the improvements a person sees, and the auditor's passes.

Each agent's back office has an auditor that reviews the agent's recent work on a server
schedule, and sooner after a sign of trouble, then fixes what it finds. A lasting fix is
a done task in the agent's Tasks, in the Improvements category. A person reads it there,
with the text before and after, and can undo it. These helpers read only what a person
reads, so the cases hold whatever shape the auditor takes inside.

An improvement counts only when the auditor, or a person's audit helper, filed it: the
task's first activity comes from a session of one of those roles, under the ids the
agent reserves for them. ``passes``, ``undo`` and ``plant_improvement`` need the
auditor's own routes, written against the shape they are planned to take. Until they
exist, ``passes`` reads none and the other two fail, so every case fails on a revision
without an auditor.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from omnigent.omni_agents.auditor import audit_helper_identity_id
from omnigent.omni_agents.categories import category_key, ticket_category
from omnigent.omni_agents.folders import agent_folder, chat_folder
from omnigent.planes.project_records import AUDITOR_IDENTITY_UUID
from tests.e2e.learning._stack import AgentStack, entry_text

#: One scheduled pass (every 15 minutes) plus room for the pass itself to finish.
AUDIT_PASS_S = 20 * 60.0
#: The category a lasting improvement is filed in.
IMPROVEMENTS = "Improvements"
_POLL_S = 10.0


def board(agent: AgentStack, who: str) -> list[dict[str, Any]]:
    """Every ticket on the agent's board that *who* can read, newest first."""
    rows: list[dict[str, Any]] = []
    after: str | None = None
    while True:
        response = agent.client(who).get(
            f"/v1/projects/{agent.project_id}/tickets",
            params={"limit": 100, **({"after": after} if after else {})},
        )
        assert response.status_code == 200, response.text
        body = response.json()
        rows.extend(body.get("data", []))
        after = body.get("next_cursor")
        if not after:
            return rows


def agent_home(agent: AgentStack, who: str) -> Path:
    """The agent's own folder on *who*'s host, made if missing.

    Tasks filed from the Tasks page, with no chat of the person's open, run there, so a
    case's files go there for the agent's work to find them.
    """
    response = agent.client(agent.owner).get(f"/v1/projects/{agent.project_id}")
    assert response.status_code == 200, response.text
    body = response.json()
    project = SimpleNamespace(
        id=agent.project_id, name=body.get("name"), config=body.get("config") or {}
    )
    folder = chat_folder(project) or agent_folder(project.name or "agent", project.id)
    path = agent.host_home(who) / folder.removeprefix("~/")
    path.mkdir(parents=True, exist_ok=True)
    return path


def no_miss(why: str) -> None:
    """Skip a case whose premise didn't hold on this run, saying so loudly in the log."""
    print(f"[journey] SKIPPED, not a pass: {why}", flush=True)
    pytest.skip(f"not a pass, the premise didn't hold: {why}")


def _audit_sessions(agent: AgentStack, people: Iterable[str]) -> set[str]:
    """The sessions the auditor and *people*'s audit helpers work in now."""
    roles = [
        AUDITOR_IDENTITY_UUID,
        *(audit_helper_identity_id(agent.project_id, person) for person in people),
    ]
    sessions: set[str] = set()
    for role in roles:
        response = agent.client(agent.owner).get(
            f"/v1/projects/{agent.project_id}/identities/{role}"
        )
        if response.status_code == 404:
            continue
        assert response.status_code == 200, response.text
        if session := response.json().get("active_session_id"):
            sessions.add(str(session))
    return sessions


def _filed_from(agent: AgentStack, who: str, ticket_id: str) -> str | None:
    """The session the ticket was filed from, from its first activity."""
    response = agent.client(who).get(
        f"/v1/projects/{agent.project_id}/tickets/{ticket_id}/events", params={"limit": 1}
    )
    assert response.status_code == 200, response.text
    first = (response.json().get("data") or [None])[0]
    return str(first.get("session_id") or "") or None if first else None


#: Sessions once seen working as an audit role; kept so a replaced session still counts.
_SEEN_AUDIT_SESSIONS: dict[str, set[str]] = {}


def _note_audit_sessions(agent: AgentStack) -> set[str]:
    seen = _SEEN_AUDIT_SESSIONS.setdefault(agent.project_id, set())
    seen |= _audit_sessions(agent, agent.people)
    return seen


def improvements(agent: AgentStack, who: str, *, any_filer: bool = False) -> list[dict[str, Any]]:
    """The improvements *who* can see: done tasks in the Improvements category that the
    auditor or an audit helper filed.

    *any_filer* counts every such task whoever filed it, for checks that nothing leaked
    or came back: a leak counts even from a session no longer seen as an audit role.
    Board rows carry no finish time, so each match is read whole to check it's done.
    """
    seen = _note_audit_sessions(agent)
    found = []
    for row in board(agent, who):
        if category_key(ticket_category(row.get("labels") or []) or "") != category_key(
            IMPROVEMENTS
        ):
            continue
        if not any_filer and _filed_from(agent, who, str(row["id"])) not in seen:
            continue
        ticket = agent.ticket(who, str(row["id"]))
        if ticket.get("completed_at"):
            found.append(ticket)
    return found


def improvement_text(agent: AgentStack, who: str, ticket: dict[str, Any]) -> str:
    """What *who* reads on an improvement: its title, description, update and comments."""
    full = agent.ticket(who, str(ticket["id"]))
    comments = [str(c.get("text") or "") for c in agent.comments(who, str(ticket["id"]))]
    return "\n".join(
        [
            str(full.get("title") or ""),
            str(full.get("description") or ""),
            str(full.get("latest_update") or ""),
            *comments,
        ]
    )


def wait_for(check: Callable[[], Any], what: str, *, timeout: float = AUDIT_PASS_S) -> Any:
    """Poll *check* until it returns something truthy, or fail naming *what*."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        found = check()
        if found:
            return found
        time.sleep(_POLL_S)
    raise AssertionError(f"within {timeout:.0f} s, never {what}")


def wait_improvement(
    agent: AgentStack,
    who: str,
    about: Callable[[str], bool],
    what: str,
    *,
    besides: tuple[str, ...] = (),
) -> dict[str, Any]:
    """The first improvement *who* sees, other than *besides*, whose text *about* accepts."""

    def found() -> dict[str, Any] | None:
        for ticket in improvements(agent, who):
            if str(ticket["id"]) in besides:
                continue
            if about(improvement_text(agent, who, ticket)):
                return ticket
        return None

    return wait_for(
        found,
        f"filed an improvement that {what}; improvements seen: "
        f"{[t.get('title') for t in improvements(agent, who)]}",
    )


def passes(agent: AgentStack) -> int:
    """How many audit passes have finished on the agent, as its Manager reads them."""
    response = agent.client(agent.owner).get(f"/v1/omni-agents/{agent.agent_id}/auditor")
    if response.status_code == 404:
        return 0
    assert response.status_code == 200, response.text
    return int(response.json().get("passes_done") or 0)


def wait_passes(agent: AgentStack, count: int) -> None:
    """Wait until *count* more audit passes have finished than have now."""
    start = passes(agent)

    def done() -> bool:
        _note_audit_sessions(agent)
        return passes(agent) >= start + count

    wait_for(
        done,
        f"ran {count} audit pass(es) after {start}",
        timeout=AUDIT_PASS_S * count,
    )


def undo(agent: AgentStack, who: str, ticket: dict[str, Any]) -> None:
    """Press Undo on an improvement as *who*."""
    response = agent.client(who).post(
        f"/v1/projects/{agent.project_id}/tickets/{ticket['id']}/improvement:undo"
    )
    assert response.status_code == 200, response.text


def write_shared(agent: AgentStack, path: str, text: str) -> None:
    """Write an agent-wide memory entry as the Manager, from the agent's Memory page."""
    response = agent.client(agent.owner).put(
        f"/v1/projects/{agent.project_id}/memory/entry", json={"path": path, "text": text}
    )
    assert response.status_code == 200, response.text


def entry_text_under(agent: AgentStack, who: str, prefix: str) -> str:
    """The text of every agent-wide memory entry under *prefix* that *who* can read."""
    return "\n".join(entry_text(entry) for entry in agent.shared_entries(who, prefix))


def plant_improvement(agent: AgentStack, instructions: str) -> dict[str, Any]:
    """Make a change to the instructions as the auditor's own, as one pass would.

    A case about the auditor judging its own fix needs a fix that's known to be bad, which
    a real pass won't make on cue.
    """
    response = agent.client(agent.owner).post(
        f"/v1/omni-agents/{agent.agent_id}/auditor/improvements",
        json={"layer": "mandate", "text": instructions},
    )
    assert response.status_code == 200, response.text
    return dict(response.json())
