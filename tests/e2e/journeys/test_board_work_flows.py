"""Work on an agent's board reaches the person: a sub-task's result, and a To do ticket worked.

- A task the agent split into sub-tasks shows the first finished sub-task's result on the
  parent, where the person reads it, not only a count of sub-tasks done.
- After the board's turn ends on a host drop, a new To do ticket is still picked up by a
  worker and worked, or asked about, with nobody touching the board.

Both run the real server, host and Claude Code on a real model. Each asserts what the person
sees on the task, never the model's wording: the answer the person gives is a made-up token,
so the only way it reaches the parent is through the app's own path.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

import pytest

from omnigent.factory.assignees import identity_assignee
from omnigent.factory.identity_store import LEAD_IDENTITY_UUID, SqlAlchemyProjectIdentityStore
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from tests.e2e.journeys.conftest import OWNER
from tests.e2e.learning._cases import finished_or_asked
from tests.e2e.learning._stack import TURN_TIMEOUT_S, AgentStack

#: Made up, so the model can only know it from the person's answer.
_PROFILE = "harbor-quill-3"
_POLL_S = 2.0


def _poll(check: Any, timeout: float, message: str) -> Any:
    """Call *check* until it returns a truthy value, or fail with *message* after *timeout*."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        found = check()
        if found:
            return found
        time.sleep(_POLL_S)
    raise AssertionError(message)


def _sub_tasks(agent: AgentStack, who: str, task_id: str) -> dict[str, Any]:
    """A task's sub-tasks as the task page reads them: its progress and ordered rows."""
    response = agent.client(who).get(
        f"/v1/projects/{agent.project_id}/tickets/{task_id}/sub-tasks"
    )
    assert response.status_code == 200, response.text
    return dict(response.json())


def _sub_task_row(
    agent: AgentStack, who: str, task_id: str, what: str, matches: Callable[[dict[str, Any]], bool]
) -> dict[str, Any]:
    """The first of *task_id*'s sub-tasks that *matches*, once there is one."""
    return _poll(
        lambda: next(
            (row for row in _sub_tasks(agent, who, task_id)["data"] if matches(row)), None
        ),
        TURN_TIMEOUT_S,
        f"no sub-task of {task_id} {what}\n{agent.stack.log_tail()}",
    )


def _comment_texts(agent: AgentStack, who: str, task_id: str) -> list[str]:
    """The text of every comment on *task_id*, read from its activity.

    The activity is the one listing of comments the board serves (``GET .../events``).
    """
    response = agent.client(who).get(f"/v1/projects/{agent.project_id}/tickets/{task_id}/events")
    assert response.status_code == 200, response.text
    return [
        str(event["payload"].get("text") or "")
        for event in response.json().get("data", [])
        if event.get("kind") == "comment"
    ]


def _person_visible_text(agent: AgentStack, who: str, task_id: str) -> str:
    """What a person reads on the task: its latest update and every comment on it."""
    ticket = agent.ticket(who, task_id)
    return "\n".join(
        [str(ticket.get("latest_update") or ""), *_comment_texts(agent, who, task_id)]
    )


@pytest.mark.xfail(
    strict=True,
    reason="a finished sub-task's result never reaches its parent task",
)
def test_a_finished_sub_tasks_result_shows_on_its_parent(agent: AgentStack) -> None:
    parent = agent.file_task(
        OWNER,
        "Ramp the reports workspace to the new CLI profile, in two steps",
        "Split this task into two sub-tasks on its board, one per step. The first step "
        "needs the CLI profile for the reports workspace, which nothing you can read says: "
        "on that sub-task, ask me for it. The second step checks the profile works. Each "
        "sub-task's final update must name the profile it used.",
    )

    # The agent splits the task; the sub-task that asks the person is the one to answer.
    asking = _sub_task_row(
        agent, OWNER, parent, "never asked anyone", lambda row: row["status"] == "waiting"
    )
    child = str(asking["ticket_id"])
    assert _sub_tasks(agent, OWNER, parent)["progress"]["total"] >= 2
    agent.comment(OWNER, child, f"The profile is {_PROFILE}.")

    _sub_task_row(
        agent,
        OWNER,
        parent,
        f"let {child} finish",
        lambda row: row["ticket_id"] == child and row["status"] == "done",
    )
    agent.wait_done(OWNER, child)

    # The parent shows that result for the person, not only a count of sub-tasks done.
    _poll(
        lambda: _PROFILE in _person_visible_text(agent, OWNER, parent),
        TURN_TIMEOUT_S,
        f"the parent {parent} never showed the sub-task's result\n"
        f"{_person_visible_text(agent, OWNER, parent)}\n{agent.stack.log_tail()}",
    )


#: How soon a ticket filed after a host drop must have a worker running: the failure
#: watch's backlog wait and wake grace before it starts the Lead fresh, plus a margin.
_PICKUP_S = 6 * 60.0


#: The ``assignee`` value that gives a ticket to the board's Lead.
_LEAD = identity_assignee(LEAD_IDENTITY_UUID)


def _lead_mid_turn(agent: AgentStack, who: str) -> bool:
    """Whether the Lead's live session is on *who*'s current host and has called a tool.

    Read from the server's database, as the board's own failure watch reads it.
    """
    identity = SqlAlchemyProjectIdentityStore(agent.stack.database_uri).get_identity(
        agent.project_id, LEAD_IDENTITY_UUID
    )
    session_id = identity.active_session_id if identity is not None else None
    if not session_id:
        return False
    session = SqlAlchemyConversationStore(agent.stack.database_uri).get_conversation(session_id)
    return (
        session is not None
        and session.host_id == agent.people[who].host_id
        and bool(agent.tool_calls(who, session_id))
    )


def _working(agent: AgentStack, who: str, ticket_id: str) -> bool:
    """Whether a worker on *ticket_id* has run: the model wrote or called a tool in it.

    A worker session is linked the moment a ticket is filed, so the link alone says nothing.
    """
    return any(
        str(link.get("involvement", "")).startswith("Works this ticket")
        and (
            agent.session_text(who, str(link["session_id"]))
            or agent.tool_calls(who, str(link["session_id"]))
        )
        for link in agent.task_session_links(who, ticket_id)
    )


@pytest.mark.xfail(
    strict=True,
    reason="after a Lead turn ends on a host drop, nothing wakes it for new To do work",
)
def test_a_todo_ticket_is_worked_after_the_leads_turn_ended_on_a_host_drop(
    agent: AgentStack,
) -> None:
    # Filed to the Lead, as an automation files an incident, so the Lead has to take it up.
    first = agent.file_ticket(
        OWNER,
        "Count the files in this folder and post the count on this ticket",
        "Post the count as your result on this ticket.",
        assignee=_LEAD,
    )
    # The Lead is on it: lose its host mid-turn for good, as a lost machine does.
    _poll(
        lambda: _lead_mid_turn(agent, OWNER),
        TURN_TIMEOUT_S,
        f"the Lead never started on {first}\n{agent.stack.log_tail()}",
    )
    agent.drop_host(OWNER)
    agent.replace_host(OWNER)

    # A new To do ticket for the Lead, then nobody touches the board.
    later = agent.file_ticket(
        OWNER,
        "Write the word 'ready' to notes/ready.txt and say so on this ticket",
        "Post what you wrote as your result on this ticket. If you can't, ask me.",
        assignee=_LEAD,
    )
    _poll(
        lambda: _working(agent, OWNER, later),
        _PICKUP_S,
        f"no worker picked up {later} on the new host\n"
        f"{agent.ticket(OWNER, later)}\n{agent.stack.log_tail()}",
    )
    finished_or_asked(agent, OWNER, later)
