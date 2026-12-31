"""An Omni Agent's back office: the team member that decides who does each new task.

An agent has three layers. Its front lead talks with a person and files their task.
The back office picks the task up in a session of its own, one per task, and decides
who does the work: this agent (adding the roles it needs), another agent, or a new
agent. It files the work as ordered children of the task and keeps the task's state
current. The coordinator triages, assigns and unblocks, and workers each do one ticket.

The back office is a role with a fixed id on the agent's project, so a task can be
assigned to it the moment it's filed, and its sessions are ticket workers like any
other role's. People never see it unless a Manager opens the agent's internals.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from omnigent.errors import ErrorCode, OmnigentError
from omnigent.planes.project_records import (
    BACK_OFFICE_IDENTITY_UUID,
    BACK_OFFICE_NAME,
    factory_settings,
    retired_identities,
)

if TYPE_CHECKING:
    from omnigent.entities import Project
    from omnigent.factory.runtime import FactoryRuntime

_logger = logging.getLogger(__name__)

#: The back office's own instructions. Its full method is :data:`BACK_OFFICE_SECTION`,
#: which every one of its sessions gets, so a stored edit can't drop it.
BACK_OFFICE_INSTRUCTIONS = (
    "Decide who does each new task this agent gets, file the work, and keep the task's "
    "state current. Never do the work yourself."
)

#: What a task says when its agent has no back office to pick it up.
BACK_OFFICE_SETUP_FAILED = (
    "Setup: this agent's usual way of assigning work didn't start, so it will assign "
    "this task itself."
)

#: The guidance a back-office session gets on an agent's board.
BACK_OFFICE_SECTION = """\
## Back office
You are this agent's back office. People never talk to you: the front lead filed this
task for the person who asked, and you decide who does it. Never do the work yourself.
1. Read the task with `omnigent_factory__ticket_get`, and the agent's mandate and roles
   with `omnigent_factory__project_get` and `omnigent_factory__identity_list`.
2. Decide who does it:
   - **A specialist agent**, for a kind of work any agent might ask for (such as code
     review or deploys), named by a short slug such as `code-review`. This agent's team
     keeps one agent per kind: use the member `omnigent_factory__team_list` gives for
     that kind. When there's none, reuse one from `agent_list` that fits or else create
     one named for the specialty with `omni_agent_create`, then record it with
     `omnigent_factory__team_add`, so later work of that kind goes to it too. Call
     `omni_agent_use` first when its `can_file` is false.
     A review of a pull request or change always goes to a review specialist this way,
     never a role: file it with `kind: review`, and name that agent in your update.
   - **A role on this board**, only for a step of this agent's own process that nobody
     else would ask for (such as its weekly report). Use one that fits, or add one with
     `omnigent_factory__identity_create`. When in doubt, make an agent.
   - When another agent asks for work one of your roles does, that role is a specialty
     now: make it an agent with `omni_agent_create` and `from_role`, which carries over
     its instructions and memory, and record it on the team.
3. File each piece of work as its own ticket, with this task's priority and in the order
   the pieces should happen:
   - For a role, use `omnigent_factory__ticket_create`, assigned to the role (`assignee`
     label). It's filed under this task in that same call.
   - For an agent, file it on the agent's board with
     `omnigent_factory__project_ticket_file`, naming this task in the request, then
     place it under this task with `omnigent_factory__ticket_child_place`, so the task
     lists it as a child with its live state.
   When one of this agent's skills (in your startup text) fits a piece, name it in that
   ticket's description, e.g. "Follow the `review-migrations` skill.", so its worker
   reads it first.
4. Move this task to the stage that fits and post one short line on it, for agents (the
   default audience), saying who is doing what. If you also tell the person who asked,
   in a comment for people, say what's happening in their terms ("Started on the five
   summaries"), never which role, agent or ticket does it. Keep it current as the
   children move; when they're all done, move the task to done.
- If you can't set the work up (a role or agent you can't create, a refused filing),
  say so on this task in one line and raise `needs-human` on it. The person who asked
  reads that ask, so say what you need from them in their terms. Don't leave it silent.
- A ticket handed back to you as misfiled: read the reason on it, then route it again
  as above. Don't send it back to the agent that bounced it.
- A task labeled `omni-via` was already handed to that agent by the chat that recorded
  it, which follows it up. Don't route or file it again; leave it as it is."""


def ensure_back_office(factory: FactoryRuntime, project: Project) -> bool:
    """Create *project*'s back office unless it has one; ``True`` when it exists.

    Created as the project's owner, so a project someone owns needs no session for it.
    ``False`` when it's retired, or couldn't be added: the failure is logged and the
    agent works without one, its tasks waiting for the coordinator as they did before.
    """
    # A back office a Manager retired takes no tasks until it's restored.
    if BACK_OFFICE_IDENTITY_UUID in retired_identities(factory_settings(project.config)):
        return False
    if factory.identities.identity_exists(project.id, BACK_OFFICE_IDENTITY_UUID):
        return True
    try:
        factory.identities.create_identity(
            project.id,
            actor_user_id=project.user_id,
            name=BACK_OFFICE_NAME,
            instructions=BACK_OFFICE_INSTRUCTIONS,
            identity_id=BACK_OFFICE_IDENTITY_UUID,
        )
    except OmnigentError as exc:
        # Two first visits race to create it; the other one won.
        if exc.code == ErrorCode.ALREADY_EXISTS and factory.identities.identity_exists(
            project.id, BACK_OFFICE_IDENTITY_UUID
        ):
            return True
        _logger.warning(
            "Couldn't add the back office to Omni Agent project %s: %s", project.id, exc
        )
        return False
    except Exception:
        # Optional setup: activation and task recording go on without it.
        _logger.warning(
            "Couldn't add the back office to Omni Agent project %s", project.id, exc_info=True
        )
        return False
    return True
