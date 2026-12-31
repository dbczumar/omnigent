"""Open questions for stalled tasks: one per cause, answered for every task it covers.

A task that hasn't started waits for its agent's router to pick it up. When the router has
no session, nothing will, so the task is stalled and the person who filed it has to say what
happens. A task whose worker stayed down after its restarts goes to the coordinator, which
retries or cancels it; the person is asked only when there's no coordinator to take it, or
the work is Urgent. The Tasks list shows each as a question under Needs you, with answers
that run for every task the question covers.
"""

from __future__ import annotations

import re
import time
from collections.abc import Mapping, Sequence
from typing import Any

from omnigent.entities import Conversation, Project
from omnigent.factory.assignees import Roles, project_roles_many
from omnigent.factory.project_settings import factory_settings
from omnigent.factory.runtime import FactoryRuntime
from omnigent.factory.stages import Stage, project_stages
from omnigent.factory.sub_tasks import dropped_stage
from omnigent.omni_agents import agent_block
from omnigent.server.auth import LEVEL_EDIT, LEVEL_MANAGE
from omnigent.stores.conversation_store import PROJECT_IDENTITY_LABEL_KEY

NOT_STARTED_CAUSE = "not_started"
STILL_DOWN_CAUSE = "still_down"
START = "start"
RETRY = "retry"
CANCEL = "cancel"
_NOT_STARTED_PREFIX = f"{NOT_STARTED_CAUSE}:"
_STILL_DOWN_PREFIX = f"{STILL_DOWN_CAUSE}:"
#: The Stuck flag the failure watch sets once a worker's restarts ran out.
RESTARTS_DIDNT_HELP = re.compile(r"(urgent, and )?\d+ restarts? didn't help: .*", re.S)
#: Set with that flag when the board has no coordinator to take it, so a person is asked.
STILL_DOWN_ASK_LABEL = "stuck-ask"
#: How long a new task waits before it counts as stalled: filing starts the router, and the
#: failure watch revives one within a minute, so a person is asked only once both have had a go.
NOT_STARTED_GRACE_SECONDS = 3 * 60


def not_started_ask_id(project_id: str) -> str:
    """The id of an agent's not-started question: one cause, one agent, so the same on
    every read."""
    return f"{_NOT_STARTED_PREFIX}{project_id}"


def still_down_ask_id(project_id: str) -> str:
    """The id of an agent's still-down question, one per agent like the not-started one."""
    return f"{_STILL_DOWN_PREFIX}{project_id}"


def board_of_ask(ask_id: str) -> str | None:
    """The agent's board a question id names, or ``None`` for an id no question has."""
    for prefix in (_NOT_STARTED_PREFIX, _STILL_DOWN_PREFIX):
        if ask_id.startswith(prefix):
            return ask_id[len(prefix) :] or None
    return None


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
    return router_session_is_down(session, router)


def router_session_is_down(session: Conversation | None, router: str) -> bool:
    """:func:`router_is_down` for a session already read and checked."""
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


def is_still_down(row: Mapping[str, Any]) -> bool:
    """Whether a listed task is open and flagged Stuck because its worker's restarts ran out."""
    reason = row["stuck_reason"]
    return (
        row["state"] != "done"
        and reason is not None
        and RESTARTS_DIDNT_HELP.fullmatch(reason) is not None
    )


def _for_a_person(row: Mapping[str, Any], *, router_down: bool) -> bool:
    """Whether a still-down task is the person's to answer rather than the coordinator's.

    The coordinator is told and retries or cancels it. A person is asked when there's no
    coordinator to tell, or when the work is Urgent and can't wait on one.
    """
    if router_down or row["priority"] == "urgent":
        return True
    if str(row["stuck_reason"]).startswith("urgent, and "):
        return True
    return any(label.get("key") == STILL_DOWN_ASK_LABEL for label in row["labels"])


def still_down_ask(
    project: Project, pairs: Sequence[tuple[Mapping[str, Any], Mapping[str, Any]]]
) -> dict[str, Any]:
    """The question for an agent's stuck tickets, each paired with the task it belongs to.

    A stuck sub-task is answered on its task, the row the person sees, which may be on
    another agent's board. Try again acts on the stuck tickets themselves. Cancel cancels
    the tasks on this board, and stuck work under another board's task on its own, since
    that task isn't this agent's to end. Its time is the oldest task's.
    """

    def ref(row: Mapping[str, Any]) -> dict[str, str]:
        return {"project_id": row["project_id"], "ticket_id": row["id"]}

    def unique(rows: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
        seen = {(row["project_id"], row["id"]): row for row in rows}
        return sorted(seen.values(), key=lambda row: row["created_at"])

    covered = unique([task for _stuck, task in pairs])
    count = len(covered)
    options = [{"id": RETRY, "label": "Try again"}]
    if cancel_stage(project) is not None:
        label = "Cancel the task" if count == 1 else f"Cancel {count} tasks"
        options.append({"id": CANCEL, "label": label})
    noun = "task" if count == 1 else "tasks"
    return {
        "id": still_down_ask_id(project.id),
        "question": f"{project.name} couldn't keep its work running, so {count} {noun} stopped.",
        "options": options,
        "ticket_ids": [ref(row) for row in covered],
        "retry_ticket_ids": [ref(row) for row in unique([stuck for stuck, _task in pairs])],
        "cancel_ticket_ids": [
            ref(row)
            for row in unique(
                [task if task["project_id"] == project.id else stuck for stuck, task in pairs]
            )
        ],
        "raised_at": covered[0]["created_at"],
        "cause": {
            "kind": STILL_DOWN_CAUSE,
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
    parents: Mapping[tuple[str, str], tuple[str, str]] | None = None,
    known_roles: Mapping[str, Roles] | None = None,
    now: float | None = None,
) -> list[dict[str, Any]]:
    """One question per agent board and cause the person has to answer.

    That's a board whose router is down with unstarted tasks on it, and a board with work
    whose worker stayed down after its restarts and no coordinator to take it (see
    :func:`_for_a_person`). Only boards the caller can edit count, since its answers change
    tasks, and only boards with Factory on, since nothing runs on the rest. Below Manager a
    question covers the caller's own tasks: everyone's are the Managers' to see. A sub-task
    that hasn't started waits on its task, so only tasks count for that; a stuck sub-task is
    asked about on its task, found through *parents*. *known_roles* are boards' roles
    this list has read already.
    """
    cutoff = (time.time() if now is None else now) - NOT_STARTED_GRACE_SECONDS
    parents = parents or {}
    by_board: dict[str, list[Mapping[str, Any]]] = {}
    down_by_board: dict[str, list[tuple[Mapping[str, Any], Mapping[str, Any]]]] = {}
    for key, row in built.items():
        if is_still_down(row):
            # One whose task isn't listed or is done is asked about on its own.
            task = built.get(parents[key]) if key in children and key in parents else None
            if task is None or task["state"] == "done":
                task = row
            down_by_board.setdefault(key[0], []).append((row, task))
            continue
        if key in children or not is_unstarted(row) or row["created_at"] > cutoff:
            continue
        by_board.setdefault(key[0], []).append(row)
    # Every board's reads are batched, so a read costs the same for one board as for many.
    candidates: list[tuple[Project, list[Mapping[str, Any]], list[tuple[Any, Any]]]] = []
    for project_id in sorted(by_board.keys() | down_by_board.keys()):
        project, level = projects[project_id]
        if level < LEVEL_EDIT or agent_block(project.config) is None:
            continue

        def theirs(row: Mapping[str, Any], level: int = level) -> bool:
            return level >= LEVEL_MANAGE or (
                user_id is not None and user_id in (row["requested_by"], row["owner_id"])
            )

        rows = [row for row in by_board.get(project_id, []) if theirs(row)]
        down = [pair for pair in down_by_board.get(project_id, []) if theirs(pair[1])]
        if rows or down:
            candidates.append((project, rows, down))
    if not candidates:
        return []
    active = factory.projects_active([project for project, _, _ in candidates])
    candidates = [entry for entry in candidates if entry[0].id in active]
    known = known_roles or {}
    read_roles = project_roles_many(
        factory.identities,
        [project for project, _, _ in candidates if project.id not in known],
    )
    roles_by_board = {**read_roles, **known}
    routed = {
        project.id: session_id
        for project, _, _ in candidates
        if (router := roles_by_board[project.id].router) is not None
        and (session_id := roles_by_board[project.id].sessions.get(router)) is not None
    }
    read = factory.read_project_sessions(
        list(routed.values()), label_keys=(PROJECT_IDENTITY_LABEL_KEY,)
    )
    asks: list[dict[str, Any]] = []
    for project, rows, down in candidates:
        roles = roles_by_board[project.id]
        router = roles.router
        session = (
            factory.eligible_project_session(project, read[routed[project.id]])
            if project.id in routed
            else None
        )
        router_down = router is not None and router_session_is_down(session, router)
        ask = unstarted_ask(project, rows, roles, router_down=router_down)
        if ask is not None:
            asks.append(ask)
        asked = [pair for pair in down if _for_a_person(pair[0], router_down=router_down)]
        if asked:
            asks.append(still_down_ask(project, asked))
    return asks
