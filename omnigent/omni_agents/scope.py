"""Each person's chat with an Omni Agent reads only that person's work.

An agent's project holds every requester's tasks, so its sessions are split by who
they work for:

- A **front lead** is a person's chat with the agent: a session on the agent's
  project that isn't a Factory role, or a helper such a chat started. It is bound
  to its root session's owner, and the server scopes it to that person. Its board
  reads see only their tasks and those tasks' milestones; it can't message another
  person's thread.
- **Coordinators and workers** (role sessions and the helpers they start) aren't
  scoped, since they don't talk to people. A worker may message a person's thread
  only when it's linked to work that person asked for, so its report reaches only
  the requester.

Milestones are the tickets related to a task (a task's child tickets are linked as
related until tickets have parents). A ticket is in a person's scope when it is:

- a task that person requested; or
- related to one of their tasks; or
- something they requested that isn't tied to anyone else's task.

Everything here reads the stores directly, off the event loop, and fails closed:
a front lead whose owner can't be read sees nothing.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from omnigent.errors import OmnigentError
from omnigent.omni_agents import agent_block
from omnigent.stores.conversation_store import PROJECT_IDENTITY_LABEL_KEY

if TYPE_CHECKING:
    from omnigent.entities import Conversation
    from omnigent.factory.runtime import FactoryRuntime

#: The label every recorded task carries, so task lists and scope checks can find them.
TASK_LABEL_KEY = "omni-task"

#: How many related tickets one scope check reads; links past it don't confer scope.
RELATED_READ_MAX = 50

#: How many linked tickets a worker's message check reads.
LINKED_READ_MAX = 200

#: What a refused read says. It reads like a missing ticket, so it reveals nothing.
OUT_OF_SCOPE = "Ticket not found"
OUT_OF_SCOPE_FILE = "File not found"
NOT_YOUR_THREAD = (
    "This chat can only message its own person's sessions and the agent's team, "
    "not another person's thread"
)
WORKER_NOT_REQUESTER = "A worker can only message the thread of someone whose task it's working on"
SUMMARY_REFUSED = (
    "ticket_summary counts every requester's tickets, so it isn't available in a "
    "person's chat; use ticket_list instead"
)


@dataclass(frozen=True)
class PersonScope:
    """A front lead's scope on its agent's project.

    :param project_id: The agent's project.
    :param person: The person the chat works for; ``None`` when their identity can't
        be read, which puts nothing in scope.
    """

    project_id: str
    person: str | None


def _labels(value: Any) -> Mapping[str, Any]:
    return getattr(value, "labels", None) or {}


def _is_role(conversation: Conversation) -> bool:
    return bool(_labels(conversation).get(PROJECT_IDENTITY_LABEL_KEY))


def _root(factory: FactoryRuntime, conversation: Conversation) -> Conversation | None:
    root_id = conversation.root_conversation_id or conversation.id
    if root_id == conversation.id:
        return conversation
    return factory.session_conversation(root_id)


def agent_project_id(factory: FactoryRuntime, conversation: Conversation) -> str | None:
    """The agent project *conversation* is filed in, or ``None`` for any other session."""
    if not conversation.project_id:
        return None
    project = factory.project(conversation.project_id, refresh_gate=False)
    if project is None or agent_block(project.config) is None:
        return None
    return project.id


def is_team_session(factory: FactoryRuntime, conversation: Conversation) -> bool:
    """Whether *conversation* is a role session or a helper one started (not a person's chat)."""
    if _is_role(conversation):
        return True
    root = _root(factory, conversation)
    return root is not None and _is_role(root)


def front_lead_scope(factory: FactoryRuntime, conversation: Conversation) -> PersonScope | None:
    """The person scope *conversation* reads under, or ``None`` when it isn't scoped.

    Unscoped: sessions outside an agent's project, the agent's role sessions and their
    helpers, and every session on a server without permissions (one person uses it).
    """
    project_id = agent_project_id(factory, conversation)
    if project_id is None or _is_role(conversation):
        return None
    root = _root(factory, conversation)
    if root is None:
        return PersonScope(project_id, None)
    if _is_role(root):
        return None
    if not factory.authenticated:
        return None
    try:
        person = factory.owner_of_session(root)
    except OmnigentError:
        person = None
    return PersonScope(project_id, person)


def _field(ticket: Any, name: str) -> Any:
    if isinstance(ticket, Mapping):
        return ticket.get(name)
    return getattr(ticket, name, None)


def is_task(ticket: Any) -> bool:
    """Whether *ticket* (a stored ticket or a ticket view) is a recorded task."""
    return any(
        isinstance(label, Mapping) and label.get("key") == TASK_LABEL_KEY
        for label in _field(ticket, "labels") or []
    )


def _related(factory: FactoryRuntime, project_id: str, ticket: Any) -> list[Any]:
    related = []
    for related_id in list(_field(ticket, "related_ids") or [])[:RELATED_READ_MAX]:
        found = factory.tickets.get_ticket(project_id, related_id)
        if found is not None:
            related.append(found)
    return related


def ticket_in_scope(factory: FactoryRuntime, scope: PersonScope, ticket: Any) -> bool:
    """Whether *scope*'s person may read *ticket* (see the module docstring)."""
    if scope.person is None or ticket is None:
        return False
    mine = _field(ticket, "requested_by") == scope.person
    if is_task(ticket):
        return mine
    tasks = [found for found in _related(factory, scope.project_id, ticket) if is_task(found)]
    if any(_field(task, "requested_by") == scope.person for task in tasks):
        return True
    return mine and not tasks


def ticket_id_in_scope(factory: FactoryRuntime, scope: PersonScope, ticket_id: str) -> bool:
    """Whether *ticket_id* names a ticket on the agent's project that is in *scope*."""
    ticket = factory.tickets.get_ticket(scope.project_id, ticket_id)
    return ticket_in_scope(factory, scope, ticket)


def _named_ticket_ids(arguments: Mapping[str, Any]) -> list[str]:
    ids: list[str] = []
    for key in ("ticket_id", "source_ticket_id"):
        value = arguments.get(key)
        if isinstance(value, str) and value:
            ids.append(value)
    related = arguments.get("related_ids")
    if isinstance(related, Iterable) and not isinstance(related, (str, bytes)):
        ids.extend(value for value in related if isinstance(value, str) and value)
    return ids


def _file_ticket_id(factory: FactoryRuntime, project_id: str, file_id: str) -> str | None:
    from omnigent.factory import files

    try:
        stored = files._scoped_file(factory, project_id, file_id)
    except OmnigentError:
        return None
    ticket_id = files.file_view(project_id, stored).get("ticket_id")
    return ticket_id if isinstance(ticket_id, str) and ticket_id else None


def refusal(
    factory: FactoryRuntime, scope: PersonScope, tool: str, arguments: Mapping[str, Any]
) -> str | None:
    """Why a front lead in *scope* can't call *tool* with *arguments*, or ``None``.

    Checks every ticket the call names (as subject, source or related ticket) and the
    ticket a named file is attached to. Listings are filtered afterwards instead
    (:func:`filter_result`). A cross-project board read needs the person on that project.
    """
    if scope.person is None:
        return OUT_OF_SCOPE
    if tool == "ticket_summary":
        return SUMMARY_REFUSED
    if tool == "project_board_read":
        target = arguments.get("project_id")
        project = factory.project(target, refresh_gate=False) if isinstance(target, str) else None
        if project is None or (factory.project_level(project, scope.person) or 0) < 1:
            return "Project not found"
        return None
    if tool == "artifact_list" and not arguments.get("ticket_id"):
        return "In a person's chat, list one ticket's files: pass ticket_id"
    for ticket_id in _named_ticket_ids(arguments):
        if not ticket_id_in_scope(factory, scope, ticket_id):
            return OUT_OF_SCOPE
    file_id = arguments.get("file_id")
    if isinstance(file_id, str) and file_id:
        ticket_id = _file_ticket_id(factory, scope.project_id, file_id)
        if ticket_id is None or not ticket_id_in_scope(factory, scope, ticket_id):
            return OUT_OF_SCOPE_FILE
    return None


#: Tools whose result lists tickets under ``data``; a front lead sees only its own.
FILTERED_LISTINGS = frozenset({"ticket_list", "ticket_search", "ticket_related"})


def filter_result(factory: FactoryRuntime, scope: PersonScope, tool: str, payload: Any) -> Any:
    """*payload* with the tickets outside *scope* removed, for :data:`FILTERED_LISTINGS`.

    The cursor is kept, so paging still walks the whole board; a page can come back
    with few or no tickets, as filtered pages already can.
    """
    if tool not in FILTERED_LISTINGS or not isinstance(payload, dict):
        return payload
    data = payload.get("data")
    if not isinstance(data, list):
        return payload
    kept = [item for item in data if ticket_in_scope(factory, scope, item)]
    return {**payload, "data": kept}


def message_refusal(
    factory: FactoryRuntime, source: Conversation, target: Conversation
) -> str | None:
    """Why *source* can't message *target* under the agents' thread rules, or ``None``.

    - A front lead may message its own person's sessions and the agent's team (role
      sessions and their helpers, on any project), never another person's thread.
    - A worker on an agent's project may message a person's thread on that project
      only when the worker is linked to a ticket in that person's scope.
    Sessions outside agents' projects are unaffected.
    """
    if is_team_session(factory, target):
        return None
    target_agent = agent_project_id(factory, target)
    scope = front_lead_scope(factory, source)
    if scope is not None:
        if scope.person is None:
            return NOT_YOUR_THREAD
        target_root = _root(factory, target)
        try:
            owner = factory.owner_of_session(target_root) if target_root is not None else None
        except OmnigentError:
            owner = None
        if owner != scope.person:
            return NOT_YOUR_THREAD
        return None
    source_agent = agent_project_id(factory, source)
    if source_agent is None or target_agent != source_agent:
        return None
    if not is_team_session(factory, source) or not factory.authenticated:
        return None
    target_scope = front_lead_scope(factory, target)
    if target_scope is None:
        return None
    if target_scope.person is None:
        return WORKER_NOT_REQUESTER
    source_root = _root(factory, source)
    candidates = {source.id}
    if source_root is not None:
        candidates.add(source_root.id)
    for ticket_id in factory.tickets.tickets_linked_to_sessions(
        source_agent, sorted(candidates), limit=LINKED_READ_MAX
    ):
        if ticket_id_in_scope(factory, target_scope, ticket_id):
            return None
    return WORKER_NOT_REQUESTER
