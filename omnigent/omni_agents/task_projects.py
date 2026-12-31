"""A task on an agent's board that grows becomes a project, one way only.

A task is an outcome. Most are realized compactly, through a few sub-tasks; one that
grows into a large effort over weeks, with its own plan and team, is realized through a
project instead: its own page, board and lead. :func:`scale_up` makes that project for
the agent's owner and links the two ways:

- the task carries a :data:`TASK_PROJECT_LABEL` label naming the project, which the
  Tasks list turns into a link;
- the project's config names the task under :data:`TASK_PROJECT_CONFIG_KEY`, so the
  label can't be pointed at any other project.

The task stays on the agent's board, and its sub-tasks stay its ordered children.
Children may sit on any board, so the project's lead files new ones on its own.
:func:`brief_project_lead` starts that lead with the task's context, and later asks
about the task go to it the same way.

Scaling back down isn't offered: :func:`check_label_edit` refuses removing or changing
the label, so the project never quietly drops out of the person's Projects. Sharing a
task scales it up first, because Factory shares a whole board, not one ticket.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import uuid
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from omnigent.errors import ErrorCode, OmnigentError
from omnigent.omni_agents import OMNI_AGENT_CONFIG_KEY, agent_block
from omnigent.omni_agents.folders import is_agent_folder
from omnigent.server.auth import LEVEL_MANAGE
from omnigent.stores.project_store import FACTORY_CONFIG_KEY

if TYPE_CHECKING:
    from fastapi import FastAPI

    from omnigent.entities import Project
    from omnigent.factory.access import FactoryCaller
    from omnigent.factory.runtime import FactoryRuntime
    from omnigent.planes.project_records import Ticket

_logger = logging.getLogger(__name__)

# Waits between tries to brief a task project's lead: about half a minute in all, long
# enough for hosts to reconnect after a server restart, so the person never has to ask.
_LEAD_BRIEF_RETRY_DELAYS = (1.0, 2.0, 4.0, 8.0, 15.0)
# Refusals a lead's start can outgrow: no host for it yet, or a start under way at once.
_LEAD_BRIEF_RETRY_CODES = frozenset(
    {ErrorCode.FACTORY_ROLE_AGENT_REQUIRED, ErrorCode.RUNNER_UNAVAILABLE, ErrorCode.CONFLICT}
)

#: The task's label naming the project it's realized through.
TASK_PROJECT_LABEL = "project"
#: The project's config key naming the task it realizes: ``{"board", "ticket_id"}``.
TASK_PROJECT_CONFIG_KEY = "omni_task"
#: The one line the agent tells the person when it scales a task up.
SCALE_UP_LINE = "This is big enough to track as a project, so I've made it one."
SCALE_DOWN_REFUSED = (
    "Refused: this task is tracked as a project, and stays one until it's done or "
    "dropped. Move the task to an end stage instead."
)
LABEL_SET_REFUSED = (
    f"Refused: the {TASK_PROJECT_LABEL} label is set by scaling the task up, not by hand"
)

#: One lock per task, so two scale-ups of it at once don't make two projects.
_SCALING: dict[tuple[str, str], threading.Lock] = {}
_SCALING_GUARD = threading.Lock()
#: Project config keys that belong to the agent, never copied to the project.
_AGENT_ONLY_KEYS = frozenset({OMNI_AGENT_CONFIG_KEY, FACTORY_CONFIG_KEY})
_NAME_MAX_CHARS = 120
#: How much of the person's hand-off and the task's recent comments the lead's brief carries.
_HANDOFF_MAX_CHARS = 4000
_COMMENTS_MAX_CHARS = 4000
_BRIEF_COMMENTS = 10
_BRIEF_SUB_TASKS = 30


def linked_task(project: Project) -> tuple[str, str] | None:
    """The ``(board, ticket_id)`` of the task *project* realizes, or ``None``."""
    block = (project.config or {}).get(TASK_PROJECT_CONFIG_KEY)
    if not isinstance(block, Mapping):
        return None
    board, ticket_id = block.get("board"), block.get("ticket_id")
    if isinstance(board, str) and isinstance(ticket_id, str) and board and ticket_id:
        return board, ticket_id
    return None


def scaled_up_projects(factory: FactoryRuntime, board: Project) -> list[Project]:
    """The projects scaled up from *board*'s tasks, which the board's owner holds."""
    store = factory.project_store
    if store is None:
        return []
    return [
        project
        for project in store.list(user_id=board.user_id)
        if (link := linked_task(project)) is not None and link[0] == board.id
    ]


def task_project_id(ticket: Ticket) -> str | None:
    """The project the task's label names, or ``None``."""
    return next(
        (
            label.get("value") or None
            for label in ticket.labels
            if label.get("key") == TASK_PROJECT_LABEL
        ),
        None,
    )


def check_label_edit(
    factory: FactoryRuntime,
    board_id: str,
    ticket_id: str | None,
    added: Sequence[Mapping[str, Any]],
) -> bool:
    """Refuse a label edit that would set the task's project link by hand.

    Setting it is allowed only to a project whose config names this very task, which
    only :func:`scale_up` writes. Call :func:`check_label_change` too, inside the write,
    for the ticket's current labels. A new ticket has no id yet, so pass ``None``: no
    project names it, and a link set while filing is refused.

    :returns: Whether the edit sets a link checked this way.
    """
    value = next(
        (label.get("value") for label in added if label.get("key") == TASK_PROJECT_LABEL), None
    )
    if value is None:
        return False
    project = factory.project(value, refresh_gate=False) if value else None
    if project is None or linked_task(project) != (board_id, ticket_id):
        raise OmnigentError(LABEL_SET_REFUSED, code=ErrorCode.INVALID_INPUT)
    return True


def check_label_change(
    current: Sequence[Mapping[str, Any]],
    added: Sequence[Mapping[str, Any]],
    removed: set[str],
    *,
    checked: bool = False,
) -> None:
    """Refuse removing or changing a task's project link: scaling up is one way.

    *checked* says the new link names a project that names this task back (see
    :func:`check_label_edit`). Only that may replace a link, so a link whose project
    is gone, or one filed by hand that never was the task's, can be mended.
    """
    linked = next(
        (label.get("value") for label in current if label.get("key") == TASK_PROJECT_LABEL), None
    )
    if not linked:
        return
    replacing = next(
        (label.get("value") for label in added if label.get("key") == TASK_PROJECT_LABEL), None
    )
    if TASK_PROJECT_LABEL in removed or (
        replacing is not None and replacing != linked and not checked
    ):
        raise OmnigentError(SCALE_DOWN_REFUSED, code=ErrorCode.INVALID_INPUT)


def _task(factory: FactoryRuntime, board: Project, task_id: str) -> Ticket:
    from omnigent.factory.stages import project_stages
    from omnigent.planes.project_records import factory_settings

    ticket = factory.tickets.get_ticket(board.id, task_id)
    if ticket is None:
        raise OmnigentError("Task not found", code=ErrorCode.NOT_FOUND)
    family = factory.tickets.get_family(board.id, ticket.id)
    if family is not None and family.parent is not None:
        raise OmnigentError(
            "That ticket is a sub-task of another task; scale up the task itself",
            code=ErrorCode.INVALID_INPUT,
        )
    stage = project_stages(factory_settings(board.config)).get(ticket.stage_id)
    if stage is not None and stage.is_complete and task_project_id(ticket) is None:
        raise OmnigentError(
            "That task is finished, so it doesn't need a project", code=ErrorCode.INVALID_INPUT
        )
    return ticket


def _outcome(task: Ticket, board: Project) -> str:
    """The project's starting mandate: the outcome it's for, as the task recorded it."""
    lines = [
        "## Outcome",
        f"This project realizes {board.name}'s task T-{task.number}: {task.title}",
    ]
    if task.description.strip():
        lines += ["", task.description.strip()]
    lines += [
        "",
        "The task's sub-tasks are its ordered child tickets on any board. Plan the rest "
        "here, keep them true, and make the last one confirm the outcome.",
    ]
    return "\n".join(lines)


def _create(factory: FactoryRuntime, board: Project, task: Ticket) -> Project:
    """Make the project as the agent's owner, with its own lead, running like the agent."""
    from omnigent.factory.role_agents import mint_lead_agent

    store = factory.project_store
    if store is None:
        raise OmnigentError("This server has no projects", code=ErrorCode.NOT_FOUND)
    owner = board.user_id
    # The agent's own runtime (host, directory, agent) so the lead launches where it does.
    config = {
        key: value for key, value in (board.config or {}).items() if key not in _AGENT_ONLY_KEYS
    }
    if is_agent_folder(config.get("workspace")):
        # The agent's own folder holds its files; a task project's chats pick their own.
        del config["workspace"]
    config[TASK_PROJECT_CONFIG_KEY] = {"board": board.id, "ticket_id": task.id}
    title = task.title.strip()[:_NAME_MAX_CHARS] or f"T-{task.number}"
    taken = {project.name.casefold() for project in store.list(user_id=owner)}
    name = title
    suffix = 1
    while name.casefold() in taken:
        name = (
            f"{title} (T-{task.number})" if suffix == 1 else f"{title} (T-{task.number}, {suffix})"
        )
        suffix += 1
    project = store.create(uuid.uuid4().hex, name, owner, config)
    try:
        enabled = factory.settings.update(
            project.id,
            actor_user_id=owner,
            changes={"enabled": True, "mandate": _outcome(task, board)},
        )
        if enabled is None:
            raise OmnigentError("The project couldn't be set up", code=ErrorCode.NOT_FOUND)
        project = enabled
        mint_lead_agent(factory, project, owner)
    except Exception:
        # A half-made project would leave the task unlinked and a retry would make another.
        try:
            store.delete(project.id, user_id=owner)
        except Exception:
            _logger.exception("Couldn't remove half-made project %s", project.id)
        raise
    factory.ticket_activity_hinted(project.id)
    factory.refresh_project_gate(project.id, project)
    return project


def _task_lock(board_id: str, task_id: str) -> threading.Lock:
    with _SCALING_GUARD:
        return _SCALING.setdefault((board_id, task_id), threading.Lock())


def _linked_project(factory: FactoryRuntime, board: Project, task: Ticket) -> Project | None:
    """The project the task's link names, when that project names the task back."""
    existing = task_project_id(task)
    project = factory.project(existing, refresh_gate=False) if existing else None
    if project is None or linked_task(project) != (board.id, task.id):
        return None
    return project


def scale_up(factory: FactoryRuntime, caller: FactoryCaller, task_id: str) -> tuple[Project, bool]:
    """Make *task_id* on the caller's agent board a project, or return the one it is.

    Blocking. Needs Manager access to the agent: the project runs as the agent's
    owner, like an agent it makes. The project belongs to that owner, gets its own
    lead, and starts with the task's outcome as its mandate.

    :returns: The project and whether this call made it.
    :raises OmnigentError: ``INVALID_INPUT`` outside an agent's board, for a sub-task
        or for a finished task; ``NOT_FOUND`` for an unknown task; ``FORBIDDEN`` below
        Manager or while the agent is at its monthly spend limit.
    """
    from omnigent.factory import tickets
    from omnigent.omni_agents.budget import read_budget

    board = caller.project
    if agent_block(board.config) is None:
        raise OmnigentError(
            "Only a task on an agent's board scales up", code=ErrorCode.INVALID_INPUT
        )
    if caller.level < LEVEL_MANAGE:
        raise OmnigentError(
            "Scaling a task up needs Manager access to this agent", code=ErrorCode.FORBIDDEN
        )
    factory.require_coordination(caller.source_session_id, "Editing tickets")
    with _task_lock(board.id, task_id):
        task = _task(factory, board, task_id)
        linked = _linked_project(factory, board, task)
        if linked is not None:
            return linked, False
        # A new project's lead spends outside the agent's limit, so none starts at it.
        budget = read_budget(factory, board)
        if budget is not None and budget.at_limit:
            raise OmnigentError(
                "This agent is at its monthly spend limit, so it can't start a project",
                code=ErrorCode.FORBIDDEN,
            )
        project = _create(factory, board, task)
        try:
            tickets.update_ticket(
                factory,
                caller,
                task.id,
                add_labels=[{"key": TASK_PROJECT_LABEL, "value": project.id}],
                comment=f"{SCALE_UP_LINE} Project: {project.name}.",
            )
        except Exception:
            # A link that committed before the failure stands; only an unlinked project goes.
            current = factory.tickets.get_ticket(board.id, task.id)
            if current is not None and task_project_id(current) == project.id:
                _logger.warning("Linked task %s after a late failure", task.id, exc_info=True)
                return project, True
            store = factory.project_store
            assert store is not None
            store.delete(project.id, user_id=project.user_id)
            raise
    return project, True


def scale_up_view(project: Project, made: bool) -> dict[str, Any]:
    """What the agent and the share route report about a scaled-up task."""
    return {
        "project_id": project.id,
        "project_name": project.name,
        "made": made,
        # Already a project: nothing to announce again.
        "announcement": SCALE_UP_LINE if made else None,
    }


def _sub_task_lines(factory: FactoryRuntime, board: Project, task: Ticket) -> list[str]:
    from omnigent.factory.stages import project_stages
    from omnigent.planes.project_records import factory_settings

    family = factory.tickets.get_family(board.id, task.id)
    stages = project_stages(factory_settings(board.config))
    lines = []
    for ref in (family.children if family is not None else [])[:_BRIEF_SUB_TASKS]:
        child = factory.tickets.get_ticket(ref.project_id, ref.ticket_id)
        if child is None:
            continue
        if ref.project_id == board.id:
            stage = stages.get(child.stage_id)
            where = f" ({stage.name})" if stage is not None else ""
            lines.append(f"- T-{child.number} (ticket_id {ref.ticket_id}): {child.title}{where}")
        else:
            lines.append(f"- T-{child.number}: {child.title} (on another board)")
    return lines


def _recent_comments(factory: FactoryRuntime, board: Project, task: Ticket) -> str:
    events = factory.tickets.list_events(
        board.id, task.id, limit=_BRIEF_COMMENTS * 3, newest_first=True
    ).items
    texts = [
        str(event.payload.get("text") or "").strip()
        for event in events
        if event.kind == "comment" and event.actor.user_id is not None
    ]
    picked = [text for text in texts if text][:_BRIEF_COMMENTS]
    return "\n\n".join(reversed(picked))


def project_lead_brief(
    factory: FactoryRuntime,
    board: Project,
    task: Ticket,
    *,
    handoff: str | None,
    made: bool,
) -> str:
    """The turn that tells a task project's lead what it's for and what's already under way.

    Blocking. Every brief carries the whole context, so a Lead whose first brief never
    arrived still learns it from the next. Titles, the person's words and comments are
    fenced as untrusted text.
    """
    from omnigent.factory.instructions import fenced_data

    if made:
        lines = [
            f"You're this project's Lead, started because a task on the agent's board, "
            f"T-{task.number}, grew into a project. Its outcome is the project's mandate. "
            "Start now: plan the work, keep this board true and give it to the right roles.",
        ]
    else:
        lines = [
            f"There's a new ask about the agent's task T-{task.number}, which this project "
            "realizes. Act on it as this project's Lead.",
        ]
    lines += [
        "",
        fenced_data("TASK", "The task's title", task.title, max_chars=_NAME_MAX_CHARS),
        f"Read the task and its sub-tasks on that board with project_board_read (get or "
        f"comments), project_id {board.id}: the task is ticket_id {task.id}.",
    ]
    if handoff and handoff.strip():
        lines += [
            "",
            "What the person asked, and what they've already told the agent:",
            fenced_data(
                "HANDOFF", "Passed on by the agent", handoff.strip(), max_chars=_HANDOFF_MAX_CHARS
            ),
        ]
    comments = _recent_comments(factory, board, task)
    if comments:
        lines += [
            "",
            "The task's recent comments, oldest first:",
            fenced_data(
                "COMMENTS", "Comments on the task", comments, max_chars=_COMMENTS_MAX_CHARS
            ),
        ]
    sub_tasks = _sub_task_lines(factory, board, task)
    if sub_tasks:
        lines += [
            "",
            "Work already under way: the task's sub-tasks, which the agent's workers carry "
            "out and this project's list shows under the task. Don't file copies of them; "
            "file only new work on your own board.",
            fenced_data("SUB_TASKS", "The task's sub-tasks", "\n".join(sub_tasks)),
        ]
    return "\n".join(lines)


async def brief_project_lead(
    app: FastAPI,
    factory: FactoryRuntime,
    project: Project,
    *,
    handoff: str | None,
    made: bool,
) -> bool:
    """Start the task project's lead if it isn't running, and give it the task's context.

    A just-made project's lead is briefed once, however often this runs; each later ask is
    its own turn. Nothing is sent for an existing project without an ask. Returns whether
    a brief went to a lead's session on a host, started or live. A start that fails, or
    that finds no host to run on, is tried again for about half a minute before this
    gives up.
    """
    from omnigent.factory.session_overlay import uses_sandbox_placement
    from omnigent.inner._subprocess_lifecycle import to_thread_joined

    if not made and not (handoff and handoff.strip()):
        return False
    workers = getattr(app.state, "ticket_workers", None)
    link = linked_task(project)
    if workers is None or link is None:
        return False
    board = await to_thread_joined(factory.project, link[0], refresh_gate=False)
    task = (
        await to_thread_joined(factory.tickets.get_ticket, link[0], link[1])
        if board is not None
        else None
    )
    if board is None or task is None:
        return False
    text = await to_thread_joined(
        project_lead_brief, factory, board, task, handoff=handoff, made=made
    )
    # The same ask said again later is a new turn, not a repeat to drop. Each try keeps the
    # key, so a brief that did go through before a later failure is still one turn.
    key = "made" if made else uuid.uuid4().hex
    brief = (text, f"task-project-{key}")
    hostless = False
    for delay in (*_LEAD_BRIEF_RETRY_DELAYS, None):
        try:
            session_id = await workers.keep_coordinator(
                project, brief=brief, replace_hostless=hostless
            )
        except OmnigentError as exc:
            if delay is None or exc.code not in _LEAD_BRIEF_RETRY_CODES:
                raise
            _logger.info("Lead of %s didn't take its brief; retrying", project.id, exc_info=True)
            session_id = ""
        except Exception:
            if delay is None:
                raise
            _logger.info("Lead of %s didn't take its brief; retrying", project.id, exc_info=True)
            session_id = ""
        if session_id is None:
            # The board has no lead to brief.
            return False
        if session_id:
            session = await to_thread_joined(factory.project_session, project, session_id)
            # A sandbox lead gets its host when its launch binds it, so it's briefed already.
            if session is not None and (
                session.host_id is not None
                or session.runner_id is not None
                or uses_sandbox_placement({}, project.config)
            ):
                return True
            # A lead started with no host holds its brief where nothing can run it.
            hostless = session is not None
        if delay is None:
            return False
        await asyncio.sleep(delay)
    return False
