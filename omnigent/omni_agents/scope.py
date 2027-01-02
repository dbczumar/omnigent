"""Each person's chat with an Omni Agent reads only that person's work.

An agent's project holds every requester's tasks, so its sessions are split by who
they work for:

- A **front lead** is a person's chat with the agent: a session on the agent's
  project that isn't a Factory role, or a helper such a chat started. It is bound
  to its root session's owner, and the server scopes it to that person. Its board
  reads see only their tasks and those tasks' sub-tasks; it can't message another
  person's thread.
- **Coordinators and workers** (role sessions and the helpers they start) read the
  whole board, since they don't talk to people. A worker may message a person's
  thread only when it's linked to work that person asked for, so its report reaches
  only the requester.
- A **ticket worker** (the session a role starts for one ticket on an agent's board,
  and its helpers) also *writes* only to its own ticket and the tickets of the person
  that ticket is for, and the tickets it files are requested by that person
  (:func:`worker_scope`, :func:`worker_refusal`, :func:`worker_create_fields`).

Sub-tasks are the tickets that relate to a task (a task's child tickets record it in
their related tickets until scope follows parent links too). A ticket is in a person's scope when
it is:

- a task that person requested; or
- a ticket whose related tickets include one of their tasks.

Relations are stored one way and can't be read in reverse, so a ticket related only
from the task's side is in no one's scope; and a non-task ticket needs that relation,
since ``requested_by`` on a ticket a worker filed names the session's owner, not the
person it's for. A person's chat therefore files new tickets as tasks or relates them
to one of their tasks.

Everything here reads the stores directly, off the event loop, and fails closed:
a front lead whose owner can't be read sees nothing.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from omnigent.errors import OmnigentError
from omnigent.factory.stages import DONE, project_stages
from omnigent.factory.stall import HANDED_OFF_LABEL
from omnigent.omni_agents import agent_block, agent_name
from omnigent.planes.project_records import factory_settings
from omnigent.server.auth import LEVEL_EDIT, LEVEL_READ
from omnigent.stores.conversation_store import PROJECT_IDENTITY_LABEL_KEY

_logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from omnigent.entities import Conversation, Project
    from omnigent.factory.runtime import FactoryRuntime

#: The label every recorded task carries, so task lists and scope checks can find them.
TASK_LABEL_KEY = "omni-task"

#: How many of a worker's linked tickets one message check reads, a page at a time.
LINKED_READ_MAX = 1000
LINKED_READ_PAGE = 100

#: What a refused read says. It reads like a missing ticket, so it reveals nothing.
OUT_OF_SCOPE = "Ticket not found"
OUT_OF_SCOPE_FILE = "File not found"
NOT_YOUR_THREAD = (
    "This chat can only message its own person's sessions and the agent's team, "
    "not another person's thread"
)
WORKER_NOT_REQUESTER = "A worker can only message the thread of someone whose task it's working on"
UNRELATED_CREATE = (
    "In a person's chat, record new work with omni_task_record, or relate the new "
    "ticket to one of their tasks"
)
LINK_OTHER_SESSION = "A person's chat can only link its own sessions to tickets"
SUMMARY_REFUSED = (
    "ticket_summary counts every requester's tickets, so it isn't available in a "
    "person's chat; use ticket_list instead"
)
FINISHED_HAND_OFF_REOPEN = (
    "Not reopened: the agent it was handed to has finished it, so nothing would work on it. "
    "Record the change as new work with omni_task_record."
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


def _is_back_office(factory: FactoryRuntime, conversation: Conversation) -> bool:
    """Whether *conversation* is the back office, or a helper it started."""
    from omnigent.planes.project_records import BACK_OFFICE_IDENTITY_UUID, identity_key

    role = _labels(conversation).get(PROJECT_IDENTITY_LABEL_KEY) or _labels(
        _root(factory, conversation)
    ).get(PROJECT_IDENTITY_LABEL_KEY)
    return isinstance(role, str) and identity_key(role) == BACK_OFFICE_IDENTITY_UUID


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


def serves_scaled_up_skills(factory: FactoryRuntime, conversation: Conversation) -> bool:
    """Whether *conversation* on a project scaled up from a task uses the agent's skills.

    Role sessions, their helpers and the task's workers do; a person's chat there doesn't,
    since the people the project is shared with can open it.
    """
    if conversation.project_id is None:
        return False
    return is_team_session(factory, conversation) or is_task_worker(
        factory, conversation.project_id, conversation
    )


def front_lead_scope(factory: FactoryRuntime, conversation: Conversation) -> PersonScope | None:
    """The person scope *conversation* reads under, or ``None`` when it isn't scoped.

    Unscoped: sessions outside an agent's project, the agent's role sessions and their
    helpers, and every session on a server without permissions (one person uses it).
    """
    if not factory.authenticated:
        return None
    return front_lead_scope_in(factory, conversation, agent_project_id(factory, conversation))


def front_lead_scope_in(
    factory: FactoryRuntime, conversation: Conversation, project_id: str | None
) -> PersonScope | None:
    """:func:`front_lead_scope`, given *conversation*'s :func:`agent_project_id`."""
    if not factory.authenticated or project_id is None or _is_role(conversation):
        return None
    root = _root(factory, conversation)
    if root is None:
        return PersonScope(project_id, None)
    if _is_role(root):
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


def _related_ids(ticket: Any) -> list[str]:
    return [value for value in _field(ticket, "related_ids") or [] if isinstance(value, str)]


def _read_related(
    factory: FactoryRuntime, project_id: str, tickets: Iterable[Any]
) -> Mapping[str, Any]:
    """The tickets *tickets* relate to, by id, in one read (tasks need none)."""
    wanted = {
        related_id
        for ticket in tickets
        if ticket is not None and not is_task(ticket)
        for related_id in _related_ids(ticket)
    }
    return factory.tickets.get_tickets(project_id, sorted(wanted)) if wanted else {}


def ticket_in_scope(
    factory: FactoryRuntime,
    scope: PersonScope,
    ticket: Any,
    related: Mapping[str, Any] | None = None,
) -> bool:
    """Whether *scope*'s person may read *ticket* (see the module docstring).

    :param related: *ticket*'s related tickets by id, when the caller already read them.
    """
    if scope.person is None or ticket is None:
        return False
    if is_task(ticket):
        return _field(ticket, "requested_by") == scope.person
    if related is None:
        related = _read_related(factory, scope.project_id, [ticket])
    return any(
        is_task(task) and _field(task, "requested_by") == scope.person
        for related_id in _related_ids(ticket)
        if (task := related.get(related_id)) is not None
    )


def ticket_id_in_scope(factory: FactoryRuntime, scope: PersonScope, ticket_id: str) -> bool:
    """Whether *ticket_id* names a ticket on the agent's project that is in *scope*."""
    ticket = factory.tickets.get_ticket(scope.project_id, ticket_id)
    return ticket_in_scope(factory, scope, ticket)


def reopens_finished_hand_off(
    ticket: Any, stage_id: str, end_stage_ids: Iterable[str], done_stage_ids: Iterable[str]
) -> bool:
    """Whether moving *ticket* to *stage_id* reopens a task another agent has finished.

    A handed-off task is labeled with the agent it went to. Once that agent's work closes it
    as done, no worker is left to pick a reopened copy up, so it waits on nothing. A
    cancelled one can still be reopened, so a mistaken cancel can be undone.
    """
    handed_off = any(
        isinstance(label, Mapping) and label.get("key") == HANDED_OFF_LABEL
        for label in _field(ticket, "labels") or []
    )
    return (
        handed_off
        and _field(ticket, "stage_id") in set(done_stage_ids)
        and stage_id not in set(end_stage_ids)
    )


def _reopens_hand_off(
    factory: FactoryRuntime, scope: PersonScope, arguments: Mapping[str, Any]
) -> bool:
    """Fails open: a project or ticket that can't be read leaves the call to the board."""
    ticket_id = arguments.get("ticket_id")
    stage_id = arguments.get("stage_id")
    if not isinstance(ticket_id, str) or not isinstance(stage_id, str):
        return False
    try:
        project = factory.project(scope.project_id, refresh_gate=False)
        ticket = factory.tickets.get_ticket(scope.project_id, ticket_id)
        if project is None or ticket is None:
            return False
        ends = project_stages(factory_settings(project.config)).end_stages
    except Exception:
        _logger.warning("Couldn't check a reopen of %s", ticket_id, exc_info=True)
        return False
    done = [stage.id for stage in ends if stage.outcome == DONE]
    return reopens_finished_hand_off(ticket, stage_id, [stage.id for stage in ends], done)


def _named_ticket_ids(arguments: Mapping[str, Any]) -> list[str]:
    ids: list[str] = []
    for key in ("ticket_id", "source_ticket_id", "parent_ticket_id"):
        value = arguments.get(key)
        if isinstance(value, str) and value:
            ids.append(value)
    related = arguments.get("related_ids")
    if isinstance(related, Iterable) and not isinstance(related, (str, bytes)):
        ids.extend(value for value in related if isinstance(value, str) and value)
    return ids


def _labels_task(arguments: Mapping[str, Any]) -> bool:
    labels = arguments.get("labels")
    return isinstance(labels, list) and any(
        isinstance(label, Mapping) and label.get("key") == TASK_LABEL_KEY for label in labels
    )


def _own_session(factory: FactoryRuntime, scope: PersonScope, session_id: str) -> bool:
    """Whether *session_id* is one of *scope*'s person's chats or their helpers."""
    found = factory.session_conversation(session_id)
    if found is None:
        return False
    theirs = front_lead_scope(factory, found)
    return theirs is not None and theirs == scope


def file_in_scope(factory: FactoryRuntime, scope: PersonScope, file_id: str) -> bool:
    """Whether *scope*'s person may use *file_id*: it's on an in-scope ticket, or, when
    on no ticket, it was saved from their own chat."""
    from omnigent.planes.project_records import stored_file_view

    view = stored_file_view(factory, scope.project_id, file_id)
    if view is None:
        return False
    ticket_id = view.get("ticket_id")
    if isinstance(ticket_id, str) and ticket_id:
        return ticket_id_in_scope(factory, scope, ticket_id)
    session_id = view.get("session_id")
    return (
        isinstance(session_id, str)
        and bool(session_id)
        and _own_session(factory, scope, session_id)
    )


def refusal(
    factory: FactoryRuntime, scope: PersonScope, tool: str, arguments: Mapping[str, Any]
) -> str | None:
    """Why a front lead in *scope* can't call *tool* with *arguments*, or ``None``.

    Checks every ticket the call names (as subject, source or related ticket), every
    file it names (read, updated or replaced) and every session it links. A new ticket
    must be a task or relate to one. Listings are filtered afterwards instead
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
    if (
        tool == "ticket_create"
        and not _labels_task(arguments)
        and not arguments.get("related_ids")
    ):
        return UNRELATED_CREATE
    for key in ("file_id", "replace_id"):
        file_id = arguments.get(key)
        if isinstance(file_id, str) and file_id and not file_in_scope(factory, scope, file_id):
            return OUT_OF_SCOPE_FILE
    if tool in CHILD_WRITES:
        refused = _child_refusal(factory, scope, tool, arguments)
        if refused is not None:
            return refused
    if tool == "ticket_update" and _reopens_hand_off(factory, scope, arguments):
        return FINISHED_HAND_OFF_REOPEN
    session_id = arguments.get("session_id")
    if (
        tool in {"ticket_link_session", "ticket_unlink_session"}
        and isinstance(session_id, str)
        and session_id
        and not _own_session(factory, scope, session_id)
    ):
        return LINK_OTHER_SESSION
    return None


#: Tools that change a ticket's children; the child is checked as well as the parent.
CHILD_WRITES = frozenset({"ticket_child_place", "ticket_child_remove"})
#: Tools whose result carries a ticket's ``parent`` and ``children`` links.
FAMILY_RESULTS = frozenset({"ticket_get", "ticket_children", *CHILD_WRITES})


def _person_level(factory: FactoryRuntime, scope: PersonScope, project_id: str) -> int:
    project = factory.project(project_id, refresh_gate=False)
    if project is None or scope.person is None:
        return 0
    return factory.project_level(project, scope.person) or 0


def _child_refusal(
    factory: FactoryRuntime, scope: PersonScope, tool: str, arguments: Mapping[str, Any]
) -> str | None:
    """A child on the agent's project must be in scope; one on another project needs
    the person's own Editor access there to be added."""
    from omnigent.util.uuid import parse_uuid as parse_id

    child_id = parse_id(arguments.get("child_ticket_id"))
    if child_id is None:
        return OUT_OF_SCOPE
    given = arguments.get("child_project_id")
    project_id = scope.project_id if given is None else parse_id(given)
    if project_id is None:
        return OUT_OF_SCOPE
    if project_id == parse_id(scope.project_id):
        return None if ticket_id_in_scope(factory, scope, child_id) else OUT_OF_SCOPE
    if tool == "ticket_child_place" and _person_level(factory, scope, project_id) < LEVEL_EDIT:
        return OUT_OF_SCOPE
    return None


def _scoped_family(factory: FactoryRuntime, scope: PersonScope, payload: dict[str, Any]) -> Any:
    """*payload* with each link's ticket hidden unless the person may read it: in scope on
    the agent's project, or on a project the person can read themselves."""
    from omnigent.util.uuid import parse_uuid as parse_id

    readable: dict[str, bool] = {}

    def shown(link: Any) -> Any:
        if not isinstance(link, dict) or link.get("ticket") is None:
            return link
        project_id = link.get("project_id")
        if project_id == parse_id(scope.project_id):
            visible = ticket_id_in_scope(factory, scope, str(link.get("ticket_id")))
        else:
            key = str(project_id)
            if key not in readable:
                readable[key] = _person_level(factory, scope, key) >= LEVEL_READ
            visible = readable[key]
        return link if visible else {**link, "ticket": None}

    children = payload.get("children")
    return {
        **payload,
        "parent": shown(payload.get("parent")),
        "children": [shown(link) for link in children] if isinstance(children, list) else children,
    }


#: Tools whose result lists tickets under ``data``; a front lead sees only its own.
FILTERED_LISTINGS = frozenset({"ticket_list", "ticket_search", "ticket_related"})


def filter_result(factory: FactoryRuntime, scope: PersonScope, tool: str, payload: Any) -> Any:
    """*payload* with the tickets outside *scope* removed, for :data:`FILTERED_LISTINGS`.

    The cursor is kept, so paging still walks the whole board; a page can come back
    with few or no tickets, as filtered pages already can.
    """
    if tool in FAMILY_RESULTS and isinstance(payload, dict):
        return _scoped_family(factory, scope, payload)
    if tool not in FILTERED_LISTINGS or not isinstance(payload, dict):
        return payload
    data = payload.get("data")
    if not isinstance(data, list):
        return payload
    related = _read_related(factory, scope.project_id, data)
    kept = [item for item in data if ticket_in_scope(factory, scope, item, related)]
    return {**payload, "data": kept}


def _linked_requesters(
    factory: FactoryRuntime, project_id: str, conversation: Conversation, *, strict: bool
) -> set[str] | None:
    """The people whose tasks the session (or its root) is linked to.

    ``None`` when that can't be read in full: too many links, or with *strict* a linked
    ticket that belongs to no person's task.
    """
    root = _root(factory, conversation)
    candidates = sorted({conversation.id} | ({root.id} if root is not None else set()))
    people: set[str] = set()
    after: str | None = None
    for _page in range(LINKED_READ_MAX // LINKED_READ_PAGE):
        linked = factory.tickets.tickets_linked_to_sessions(
            project_id, candidates, after=after, limit=LINKED_READ_PAGE
        )
        tickets = factory.tickets.get_tickets(project_id, linked) if linked else {}
        related = _read_related(factory, project_id, tickets.values())
        for ticket in tickets.values():
            tasks = (
                [ticket]
                if is_task(ticket)
                else [related[i] for i in _related_ids(ticket) if i in related]
            )
            requesters = {
                person
                for task in tasks
                if is_task(task) and isinstance(person := _field(task, "requested_by"), str)
            }
            if strict and not requesters:
                return None
            people |= requesters
        if len(linked) < LINKED_READ_PAGE:
            return people
        after = linked[-1]
    # Too many links to read them all: another person's task may be among the rest.
    return None


#: A ticket cited by its number, with or without the ``T-`` prefix.
_TICKET_NUMBER_REF = re.compile(r"(?:T-)?([0-9]{1,9})", re.IGNORECASE)


def cited_task_requester(factory: FactoryRuntime, project_id: str, ref: str) -> str | None:
    """The one person whose task the ticket *ref* names is, or is a step of, else ``None``.

    *ref* names the ticket by its id or its number.
    """
    from omnigent.util.uuid import parse_uuid as parse_id

    ref = ref.strip()
    number = _TICKET_NUMBER_REF.fullmatch(ref)
    if number is not None:
        ticket = factory.tickets.get_ticket_by_number(project_id, int(number[1]))
    elif (ticket_id := parse_id(ref)) is not None:
        ticket = factory.tickets.get_ticket(project_id, ticket_id)
    else:
        return None
    if ticket is None:
        return None
    tasks = [ticket] if is_task(ticket) else _read_related(factory, project_id, [ticket]).values()
    people = {
        person
        for task in tasks
        if is_task(task) and isinstance(person := _field(task, "requested_by"), str)
    }
    return next(iter(people)) if len(people) == 1 else None


def task_requester(
    factory: FactoryRuntime, project_id: str, conversation: Conversation, *, strict: bool = False
) -> str | None:
    """The one person whose tasks the session (or its root) is linked to, else ``None``.

    With *strict*, also ``None`` when any linked ticket belongs to no person's task.
    """
    people = _linked_requesters(factory, project_id, conversation, strict=strict)
    return next(iter(people)) if people and len(people) == 1 else None


@dataclass(frozen=True)
class ActingFor:
    """Whose rights a worker's write uses: the least-privileged person it works for.

    :param person: That person's id, or ``None`` when no single person's tasks are read.
    :param level: Their level on the agent, or ``None`` when they have no access.
    """

    person: str | None
    level: int | None


def acting_for(
    factory: FactoryRuntime, project: Project, conversation: Conversation
) -> ActingFor | None:
    """Whose rights a worker acts with, or ``None`` for a session linked to no ticket.

    A session linked to one person's tasks acts with that person's rights. One linked to
    several acts with the least: if any of them lacks a right, so does the write. That
    makes a Manager's session edit the mandate only when every person it works for is a
    Manager.
    """
    from omnigent.omni_agents.automations import agent_level

    if not is_task_worker(factory, project.id, conversation):
        return None
    people = _linked_requesters(factory, project.id, conversation, strict=True)
    if not people:
        return ActingFor(None, None)
    levels = {person: agent_level(factory, project, person) for person in people}
    least = min(
        sorted(people), key=lambda person: -1 if (level := levels[person]) is None else level
    )
    return ActingFor(least, levels[least])


def is_task_worker(factory: FactoryRuntime, project_id: str, conversation: Conversation) -> bool:
    """Whether *conversation* (or its root) is linked to a ticket on the project.

    Such a session works on someone's task, so it acts with that task's requester's
    rights. A linked session with no single requester must be refused, not treated as
    an unrestricted role. A server without permissions has one person, so nothing here.
    """
    if not factory.authenticated:
        return False
    root = _root(factory, conversation)
    candidates = sorted({conversation.id} | ({root.id} if root is not None else set()))
    return bool(factory.tickets.tickets_linked_to_sessions(project_id, candidates, limit=1))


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
    after: str | None = None
    for _page in range(LINKED_READ_MAX // LINKED_READ_PAGE):
        linked = factory.tickets.tickets_linked_to_sessions(
            source_agent, sorted(candidates), after=after, limit=LINKED_READ_PAGE
        )
        tickets = factory.tickets.get_tickets(source_agent, linked) if linked else {}
        related = _read_related(factory, source_agent, tickets.values())
        if any(
            ticket_in_scope(factory, target_scope, ticket, related) for ticket in tickets.values()
        ):
            return None
        if len(linked) < LINKED_READ_PAGE:
            break
        after = linked[-1]
    return WORKER_NOT_REQUESTER


#: What a chat does with the relay line: its answer comes back as a message, so the chat
#: never needs to hold its turn open waiting for it.
RELAY_NEXT = (
    "Once nothing else is left this turn, send the person `reply` as is, unless your "
    "instructions give another line for this send, and end your turn. The agent's answer "
    "comes back to this chat as a new message, so don't wait, sleep or read its history "
    "for it now."
)


def relay_line(factory: FactoryRuntime, source: Conversation, target: Conversation) -> str | None:
    """The line a person's chat says the moment it passes *target*'s agent a message.

    The send only queues the message, and the answer comes back later as its own
    message, so the chat can say this at once instead of staying silent until then.
    ``None`` unless *source* is a front lead and *target* is on another agent, or when
    *source* is answering a message *target* sent it.
    """
    if front_lead_scope(factory, source) is None:
        return None
    target_agent = agent_project_id(factory, target)
    if target_agent is None or target_agent == agent_project_id(factory, source):
        return None
    if _answers(factory, source, target):
        return None
    project = factory.project(target_agent, refresh_gate=False)
    if project is None:
        return None
    return f"Passed to {agent_name(project.name, project.config)}; I'll tell you when it answers."


#: How many of a chat's latest messages are read to find the input it's answering.
_LATEST_INPUTS_READ = 20


def _answers(factory: FactoryRuntime, source: Conversation, target: Conversation) -> bool:
    """Whether *source*'s latest input is a message from *target*, which it now answers."""
    from omnigent.server.session_orchestration import PEER_MESSAGE_PREFIX

    store = factory.conversation_store
    if store is None:
        return False
    items = store.list_items(source.id, limit=_LATEST_INPUTS_READ, order="desc", type="message")
    for item in items.data:
        data = item.to_api_dict()
        if data.get("role") != "user":
            continue
        parts = data.get("content") or []
        text = next((part.get("text") for part in parts if isinstance(part, dict)), None)
        return isinstance(text, str) and text.startswith(f"{PEER_MESSAGE_PREFIX}{target.id}]")
    return False


#: What a ticket worker's refused write says.
WORKER_OTHER_TICKET = (
    "A worker can only change its own ticket and the tickets of the person whose work it is"
)

#: Factory tools that change a ticket or a ticket's files; a ticket worker's calls to
#: them are checked against its person. Reads stay unscoped.
WORKER_WRITE_TOOLS = frozenset(
    {
        "ticket_create",
        "ticket_update",
        "ticket_comment",
        "ticket_link_session",
        "ticket_unlink_session",
        "artifact_save",
        "link_save",
        "link_update",
        "file_comments",
    }
)

#: Factory tools a ticket worker can't call at all: reshaping the board moves other
#: people's tickets, which isn't one ticket's work.
WORKER_REFUSED_TOOLS = frozenset({"stages_set"})

#: Why the back office can't start a session: a ticket assigned to a role starts its own
#: worker, so a start here only repeats that, and one that fails reads as the work failing.
BACK_OFFICE_STARTS_NO_SESSIONS = (
    "The back office doesn't start sessions: a ticket assigned to a role starts its worker "
    "on its own, so nothing has failed. File the work as tickets and follow their stages."
)


@dataclass(frozen=True)
class WorkerScope:
    """What a ticket worker on an agent's board may write to.

    :param ticket_id: The ticket the worker was started for.
    :param person: Whose work the ticket is; ``person.person`` is ``None`` when the
        ticket is no one's task and relates to none, which leaves only the own ticket.
    :param task_id: That person's task: the worker's ticket, or the task it relates to.
    :param session_ids: The worker's session and its root, which own its unattached files.
    """

    ticket_id: str
    person: PersonScope
    task_id: str | None
    session_ids: frozenset[str]


def _same_id(left: str, right: str) -> bool:
    from omnigent.util.uuid import parse_uuid as parse_id

    return (parse_id(left) or left) == (parse_id(right) or right)


def _task_of(factory: FactoryRuntime, project_id: str, ticket: Any) -> Any:
    """The person's task *ticket* is: itself, or the task it relates to, else ``None``."""
    if ticket is None or is_task(ticket):
        return ticket
    related = _read_related(factory, project_id, [ticket])
    return next(
        (
            found
            for related_id in _related_ids(ticket)
            if (found := related.get(related_id)) is not None and is_task(found)
        ),
        None,
    )


def worker_scope(factory: FactoryRuntime, conversation: Conversation) -> WorkerScope | None:
    """The write scope of *conversation* when it's a ticket worker on an agent's board.

    ``None`` for every other session, including the agent's Lead and role sessions not
    started for one ticket, and on a server without permissions.
    """
    if not factory.authenticated:
        return None
    return worker_scope_in(factory, conversation, agent_project_id(factory, conversation))


def worker_scope_in(
    factory: FactoryRuntime, conversation: Conversation, project_id: str | None
) -> WorkerScope | None:
    """:func:`worker_scope`, given *conversation*'s :func:`agent_project_id`."""
    from omnigent.factory.ticket_workers import TICKET_WORKER_LABEL_KEY

    if not factory.authenticated or project_id is None:
        return None
    if not is_team_session(factory, conversation):
        return None
    root = _root(factory, conversation)
    ticket_id = _labels(conversation).get(TICKET_WORKER_LABEL_KEY) or (
        _labels(root).get(TICKET_WORKER_LABEL_KEY) if root is not None else None
    )
    if not isinstance(ticket_id, str) or not ticket_id:
        return None
    sessions = frozenset({conversation.id, *([root.id] if root is not None else [])})
    task = _task_of(factory, project_id, factory.tickets.get_ticket(project_id, ticket_id))
    person = _field(task, "requested_by") if task is not None else None
    return WorkerScope(
        ticket_id=ticket_id,
        person=PersonScope(project_id, person if isinstance(person, str) and person else None),
        task_id=_field(task, "id") if task is not None else None,
        session_ids=sessions,
    )


def _worker_may_write_ticket(factory: FactoryRuntime, scope: WorkerScope, ticket_id: str) -> bool:
    return _same_id(ticket_id, scope.ticket_id) or ticket_id_in_scope(
        factory, scope.person, ticket_id
    )


def _worker_may_write_file(factory: FactoryRuntime, scope: WorkerScope, file_id: str) -> bool:
    from omnigent.planes.project_records import stored_file_view

    view = stored_file_view(factory, scope.person.project_id, file_id)
    if view is None:
        return False
    ticket_id = view.get("ticket_id")
    if isinstance(ticket_id, str) and ticket_id:
        return _worker_may_write_ticket(factory, scope, ticket_id)
    return view.get("session_id") in scope.session_ids


def worker_refusal(
    factory: FactoryRuntime,
    scope: WorkerScope,
    conversation: Conversation,
    tool: str,
    arguments: Mapping[str, Any],
) -> str | None:
    """Why the ticket worker in *scope* can't make this write, or ``None``.

    Every ticket a write names (subject, source or related) must be the worker's own
    ticket or one in its person's scope, and every file it changes must be on such a
    ticket or saved by the worker. A refusal is logged as a warning, since it means
    the worker was steered at someone else's work.
    """
    if tool == "identity_session" and _is_back_office(factory, conversation):
        return BACK_OFFICE_STARTS_NO_SESSIONS
    if tool in WORKER_REFUSED_TOOLS:
        refused: str | None = "the board"
    elif tool not in WORKER_WRITE_TOOLS or (
        tool == "file_comments" and arguments.get("action") == "list"
    ):
        return None
    else:
        refused = next(
            (
                ticket_id
                for ticket_id in _named_ticket_ids(arguments)
                if not _worker_may_write_ticket(factory, scope, ticket_id)
            ),
            None,
        )
    if refused is None:
        for key in ("file_id", "replace_id"):
            file_id = arguments.get(key)
            if (
                isinstance(file_id, str)
                and file_id
                and not _worker_may_write_file(factory, scope, file_id)
            ):
                refused = f"file {file_id}"
                break
    if refused is None:
        return None
    _logger.warning(
        "Refused %s from ticket worker %s (ticket %s, for %s) on %s outside its person's work",
        tool,
        conversation.id,
        scope.ticket_id,
        scope.person.person or "no one",
        refused,
    )
    return WORKER_OTHER_TICKET


def filing_task(
    factory: FactoryRuntime, scope: WorkerScope, conversation: Conversation
) -> str | None:
    """The task a back-office worker files its tickets under: the one it works, else ``None``.

    The back office works one task per session and files that task's work as its children,
    so the link is made by the server rather than remembered by the model.
    """
    if scope.task_id is None or not _same_id(scope.task_id, scope.ticket_id):
        return None
    return scope.task_id if _is_back_office(factory, conversation) else None


def worker_create_fields(scope: WorkerScope, arguments: Mapping[str, Any]) -> dict[str, Any]:
    """Fields that make a ticket a worker files requested by its person.

    The new ticket follows up the person's task, so it takes the task's owner as
    requester and relates to the task, where that person's chat can see it. A source
    ticket the worker named stays related. Nothing changes when the worker's ticket is
    no one's task, or the task has no requester to carry over.
    """
    if scope.task_id is None or scope.person.person is None:
        return {}
    related = [value for value in arguments.get("related_ids") or [] if isinstance(value, str)]
    source = arguments.get("source_ticket_id")
    if isinstance(source, str) and source and not _same_id(source, scope.task_id):
        related.append(source)
    return {
        "source_ticket_id": scope.task_id,
        "follow_up_for": "source_owner",
        "related_ids": list(dict.fromkeys(related)),
    }


def sub_task_create_fields(
    factory: FactoryRuntime,
    conversation: Conversation,
    project_id: str | None,
    arguments: Mapping[str, Any],
) -> dict[str, Any]:
    """Fields that make a sub-task a team session files requested by its task's person.

    A sub-task the agent's Lead files under someone's task would otherwise name the
    session's owner as its requester, so its questions and the skills its worker drafts
    would wait on the owner rather than on the person who asked.
    """
    from omnigent.util.uuid import parse_uuid as parse_id

    parent = arguments.get("parent_ticket_id")
    if project_id is None or not isinstance(parent, str):
        return {}
    # The session chose whose follow-up it is: that stands.
    if arguments.get("source_ticket_id") or arguments.get("follow_up_for"):
        return {}
    parent_id = parse_id(parent)
    if parent_id is None or not is_team_session(factory, conversation):
        return {}
    task = _task_of(factory, project_id, factory.tickets.get_ticket(project_id, parent_id))
    person = _field(task, "requested_by") if task is not None else None
    if not isinstance(person, str) or not person:
        return {}
    return worker_create_fields(
        WorkerScope(
            ticket_id=parent_id,
            person=PersonScope(project_id, person),
            task_id=_field(task, "id"),
            session_ids=frozenset(),
        ),
        arguments,
    )
