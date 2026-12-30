"""Open questions for stalled tasks: one per cause, answered for every task it covers.

A task that hasn't started waits for its agent's router to pick it up. When the router has
no session, nothing will, so the task is stalled and the person who filed it has to say what
happens. The Tasks list shows that as a question under Needs you, with answers that run for
every task the question covers.
"""

from __future__ import annotations

import time
from collections.abc import Mapping, Sequence
from typing import Any

from omnigent.entities import Project
from omnigent.factory.assignees import Roles, project_roles
from omnigent.factory.project_settings import factory_settings
from omnigent.factory.runtime import FactoryRuntime
from omnigent.factory.stages import Stage, project_stages
from omnigent.factory.sub_tasks import dropped_stage
from omnigent.omni_agents import agent_block
from omnigent.server.auth import LEVEL_EDIT, LEVEL_MANAGE
from omnigent.stores.conversation_store import PROJECT_IDENTITY_LABEL_KEY

NOT_STARTED_CAUSE = "not_started"
START = "start"
CANCEL = "cancel"
_NOT_STARTED_PREFIX = f"{NOT_STARTED_CAUSE}:"
#: How long a new task waits before it counts as stalled: filing starts the router, and the
#: failure watch revives one within a minute, so a person is asked only once both have had a go.
NOT_STARTED_GRACE_SECONDS = 3 * 60


def not_started_ask_id(project_id: str) -> str:
    """The id of an agent's not-started question: one cause, one agent, so the same on
    every read."""
    return f"{_NOT_STARTED_PREFIX}{project_id}"


def board_of_ask(ask_id: str) -> str | None:
    """The agent's board a question id names, or ``None`` for an id no question has."""
    if not ask_id.startswith(_NOT_STARTED_PREFIX):
        return None
    return ask_id[len(_NOT_STARTED_PREFIX) :] or None


def cancel_stage(project: Project) -> Stage | None:
    """The board's cancelled end stage, which Cancel moves its tasks to."""
    return dropped_stage(project_stages(factory_settings(project.config)))


def is_unstarted(row: Mapping[str, Any]) -> bool:
    """Whether a listed task is open, not started, and waiting on nothing else.

    A task with its own question, prompt, hand-off or stall, or held by the budget, has
    its own state to show, so it isn't the router's to answer for.
    """
    return (
        row["state"] != "done"
        and row["started"] is False
        and row["ask"] is None
        and not row["needs_you"]
        and row["approval"] is None
        and row["hand_off"] is None
        and not row["stuck"]
        and row["paused"] is None
    )


def router_is_down(
    factory: FactoryRuntime, project: Project, router: str, session_id: str | None
) -> bool:
    """Whether the router has no open session of its own, the case Start it now fixes.

    A session that's still open but disconnected or failing is the failure watch's to
    revive, and it flags the task when it gives up, so that isn't asked about here.
    """
    session = factory.project_session(
        project, session_id, label_keys=(PROJECT_IDENTITY_LABEL_KEY,)
    )
    return session is None or session.labels.get(PROJECT_IDENTITY_LABEL_KEY) != router


def unstarted_ask(
    project: Project,
    rows: Sequence[Mapping[str, Any]],
    roles: Roles,
    *,
    router_down: bool,
) -> dict[str, Any] | None:
    """The question for an agent's unstarted *rows*, or ``None`` when its router is up.

    The router is the one that starts them, so a live router leaves nothing to ask. The
    covered tasks are the ones the question names, oldest first; its time is the oldest's.
    """
    router = roles.router
    if not rows or router is None or router not in roles.names or router in roles.retired:
        return None
    if not router_down:
        return None
    covered = sorted(rows, key=lambda row: row["created_at"])
    count = len(covered)
    options = [{"id": START, "label": "Start it now"}]
    if cancel_stage(project) is not None:
        # Says what it cancels, so it doesn't read as dismissing the question.
        label = "Cancel the task" if count == 1 else f"Cancel {count} tasks"
        options.append({"id": CANCEL, "label": label})
    noun = "task" if count == 1 else "tasks"
    return {
        "id": not_started_ask_id(project.id),
        "question": f"{project.name} isn't running, so {count} {noun} can't start.",
        "options": options,
        "ticket_ids": [{"project_id": project.id, "ticket_id": row["id"]} for row in covered],
        "raised_at": covered[0]["created_at"],
        "cause": {
            "kind": NOT_STARTED_CAUSE,
            "agent": project.name,
            "agent_id": project.id,
            "host": None,
        },
    }


def not_started_asks(
    factory: FactoryRuntime,
    projects: Mapping[str, tuple[Project, int]],
    built: Mapping[tuple[str, str], Mapping[str, Any]],
    children: set[tuple[str, str]],
    user_id: str | None,
    *,
    now: float | None = None,
) -> list[dict[str, Any]]:
    """One question per agent board whose router is down with unstarted tasks on it.

    Only boards the caller can edit count, since its answers change tasks, and only boards
    with Factory on, since nothing runs on the rest. Below Manager the question covers the
    caller's own tasks: everyone's are the Managers' to see. A sub-task waits on its task,
    so only tasks are covered.
    """
    cutoff = (time.time() if now is None else now) - NOT_STARTED_GRACE_SECONDS
    by_board: dict[str, list[Mapping[str, Any]]] = {}
    for key, row in built.items():
        if key in children or not is_unstarted(row) or row["created_at"] > cutoff:
            continue
        by_board.setdefault(key[0], []).append(row)
    asks: list[dict[str, Any]] = []
    for project_id, rows in by_board.items():
        project, level = projects[project_id]
        if level < LEVEL_EDIT or agent_block(project.config) is None:
            continue
        if level < LEVEL_MANAGE:
            rows = [
                row
                for row in rows
                if user_id is not None and user_id in (row["requested_by"], row["owner_id"])
            ]
        if not rows or not factory.project_active(project):
            continue
        roles = project_roles(factory.identities, project)
        router = roles.router
        down = router is not None and router_is_down(
            factory, project, router, roles.sessions.get(router)
        )
        ask = unstarted_ask(project, rows, roles, router_down=down)
        if ask is not None:
            asks.append(ask)
    return asks
