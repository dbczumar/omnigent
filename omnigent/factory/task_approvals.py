"""Which listed tasks are stopped on a permission prompt in a session working them.

A worker's own prompt blocks only its session, so the task it works waits on the person
who can answer it even though no ask is on the ticket. The sessions working a task are
the ones linked to its ticket and, for a handed-off task, the thread it was sent into.
Prompts live in this replica's pending index; nothing new is stored.
"""

from __future__ import annotations

import logging
import re
import shlex
from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

from omnigent.factory.access import FactoryAccess
from omnigent.factory.stall import HANDED_OFF_LABEL
from omnigent.factory.ticket_card_status import _readable
from omnigent.factory.ticket_store import TICKET_PAGE_MAX
from omnigent.omni_agents.hand_offs import HAND_OFF_THREAD_LABEL
from omnigent.runtime import pending_elicitations

if TYPE_CHECKING:
    from omnigent.entities import Project
    from omnigent.factory.runtime import FactoryRuntime
    from omnigent.factory.ticket_store import Ticket

_logger = logging.getLogger(__name__)

#: Longest action a task row names, so a long command can't stretch it.
ACTION_MAX_CHARS = 60
#: Commands whose first argument says what they do: "git checkout", not just "git".
_SUBCOMMAND_TOOLS = frozenset(
    {
        "apt",
        "apt-get",
        "bazel",
        "brew",
        "cargo",
        "docker",
        "gh",
        "git",
        "go",
        "helm",
        "kubectl",
        "make",
        "npm",
        "pip",
        "pnpm",
        "systemctl",
        "terraform",
        "uv",
        "yarn",
    }
)
_SUBCOMMAND = re.compile(r"^[a-z][a-z0-9-]*$")
_ENV_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_FILE_VERBS = {"Edit": "edit", "MultiEdit": "edit", "Write": "write", "NotebookEdit": "edit"}


def _shortened(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= ACTION_MAX_CHARS else f"{text[: ACTION_MAX_CHARS - 1]}…"


#: Steps of a command chain that only set up the one that acts, so its name isn't theirs.
_SETUP_COMMANDS = frozenset({"cd", "pushd", "export", "set", "source", ".", "true"})
#: Commands that run the next word, so it's the one named.
_WRAPPERS = frozenset({"sudo", "env", "nohup", "time", "exec"})
_SUDO_VALUE_FLAGS = frozenset({"-u", "-g", "-h", "-p", "-C", "-D", "-r", "-t", "-U"})
_CHAIN_SPLIT = re.compile(r"&&|\|\||;|\||\n")


def _step_action(step: str) -> str | None:
    try:
        words = shlex.split(step)
    except ValueError:
        words = step.split()
    while words and (_ENV_ASSIGNMENT.match(words[0]) or words[0] in _WRAPPERS):
        wrapper = words.pop(0)
        while words and (words[0].startswith("-") or _ENV_ASSIGNMENT.match(words[0])):
            flag = words.pop(0)
            if wrapper == "sudo" and flag in _SUDO_VALUE_FLAGS and words:
                words.pop(0)
    if not words:
        return None
    name = words[0].rsplit("/", 1)[-1]
    if name in _SETUP_COMMANDS:
        return None
    if name in _SUBCOMMAND_TOOLS and len(words) > 1 and _SUBCOMMAND.match(words[1]):
        return f"{name} {words[1]}"
    return name


def _command_action(command: str) -> str | None:
    """The first step of *command* that does something, e.g. "git push" in
    ``cd repo && git push``, with "…" when more steps follow it."""
    steps = [step for step in _CHAIN_SPLIT.split(command) if step.strip()]
    named = [(index, action) for index, step in enumerate(steps) if (action := _step_action(step))]
    if not named:
        return None
    index, action = named[0]
    return f"{action} …" if index < len(steps) - 1 else action


def approval_action(event: dict[str, Any]) -> str:
    """What a pending prompt asks to do, in a few words, e.g. ``"approve git checkout"``.

    :param event: A stored ``response.elicitation_request`` event, as
        :func:`pending_elicitations.snapshot_for` returns it.
    """
    params = event.get("params")
    params = params if isinstance(params, dict) else {}
    tool = params.get("tool_name")
    tool_input = params.get("tool_input")
    tool_input = tool_input if isinstance(tool_input, dict) else {}
    action: str | None = None
    if tool == "Bash" and isinstance(tool_input.get("command"), str):
        action = _command_action(tool_input["command"])
    elif tool in _FILE_VERBS:
        edit = params.get("file_edit")
        edited = edit.get("tool_input") if isinstance(edit, dict) else None
        source = edited if isinstance(edited, dict) else tool_input
        path = source.get("file_path") or source.get("notebook_path")
        if isinstance(path, str) and path.strip():
            action = f"{_FILE_VERBS[tool]} {path.rstrip('/').rsplit('/', 1)[-1]}"
    elif tool == "WebFetch" and isinstance(tool_input.get("url"), str):
        try:
            host = urlparse(tool_input["url"]).hostname
        except ValueError:
            host = None
        action = f"fetch {host}" if host else None
    if action is None and isinstance(tool, str) and tool.strip():
        action = tool.strip()
    if action is None:
        message = params.get("message")
        if isinstance(message, str) and message.strip():
            # A form prompt's message is the whole question; it names the action itself.
            return _shortened(message.replace("**", ""))
        return "approve a request"
    return _shortened(f"approve {action}")


def _thread(ticket: Ticket) -> str | None:
    """The thread a handed-off task was sent into, while it's labeled handed off."""
    values = {label.get("key"): label.get("value") for label in ticket.labels}
    thread = values.get(HAND_OFF_THREAD_LABEL)
    return thread if values.get(HANDED_OFF_LABEL) and thread else None


def _working_sessions(
    factory: FactoryRuntime, tickets: Iterable[Ticket]
) -> dict[tuple[str, str], list[str]]:
    by_board: dict[str, list[str]] = {}
    working: dict[tuple[str, str], list[str]] = {}
    for ticket in tickets:
        by_board.setdefault(ticket.project_id, []).append(ticket.id)
        thread = _thread(ticket)
        if thread is not None:
            working[(ticket.project_id, ticket.id)] = [thread]
    for project_id, ticket_ids in by_board.items():
        for start in range(0, len(ticket_ids), TICKET_PAGE_MAX):
            links = factory.tickets.card_session_ids(
                project_id, ticket_ids[start : start + TICKET_PAGE_MAX]
            )
            for ticket_id, session_ids in links.items():
                working.setdefault((project_id, ticket_id), []).extend(session_ids)
    return working


def _named(event: dict[str, Any]) -> str:
    try:
        return approval_action(event)
    except Exception:  # One odd prompt mustn't fail the whole list.
        _logger.warning("Could not name a pending prompt", exc_info=True)
        return "approve a request"


def plain_yes_no(event: dict[str, Any]) -> bool:
    """Whether a prompt is answered with a plain approve or deny, with nothing to fill in.

    Questions, plans, forms, option lists and outside pages need the session's own card.
    """
    params = event.get("params")
    if not isinstance(params, dict):
        return False
    if params.get("ask_user_question") or params.get("exit_plan_mode"):
        return False
    if params.get("phase") == "ask_user_question":
        return False
    url = params.get("url")
    if isinstance(url, str) and url and not url.startswith("/approve/"):
        return False
    schema = params.get("requestedSchema")
    properties = schema.get("properties") if isinstance(schema, dict) else None
    return not properties


def _waiting_prompts(
    factory: FactoryRuntime, tickets: list[Ticket]
) -> dict[tuple[str, str], list[tuple[str, str]]]:
    """For each ticket, its working sessions that are stopped on a prompt, as
    ``(working_session_id, asking_session_id)`` pairs; the asking one is a sub-agent's
    when that's where the prompt is."""
    pending = pending_elicitations.pending_session_ids() if tickets else []
    if not pending:
        # The common case costs no link read.
        return {}
    # A sub-agent's prompt stops the session it works under too.
    waiting: dict[str, str] = {session_id: session_id for session_id in pending}
    for session_id, root in pending_elicitations.roots_for(pending).items():
        waiting.setdefault(root, session_id)
    found: dict[tuple[str, str], list[tuple[str, str]]] = {}
    for key, session_ids in _working_sessions(factory, tickets).items():
        stopped = [(sid, waiting[sid]) for sid in session_ids if sid in waiting]
        if stopped:
            found[key] = stopped
    return found


def _bare_mcp_tool(params: Any, action: str) -> str | None:
    tool = params.get("tool_name") if isinstance(params, dict) else None
    if not isinstance(tool, str) or "__" not in (tool := tool.strip()):
        return None
    return tool if action == _shortened(f"approve {tool}") else None


def _approval(session_id: str, event: dict[str, Any], *, through_agent: bool) -> dict[str, Any]:
    params = event.get("params")
    delivery = params.get("native_delivery") if isinstance(params, dict) else None
    attempt = delivery.get("attempt") if isinstance(delivery, dict) else None
    # A retry after a send the worker may not have seen must repeat the same answer.
    pinned = (
        delivery.get("action")
        if isinstance(delivery, dict) and delivery.get("state") == "unconfirmed"
        else None
    )
    action = _named(event)
    return {
        "session_id": session_id,
        "action": action,
        # Set when the action is only an MCP tool's id, so the list can word it as the chat does.
        "tool_name": _bare_mcp_tool(params, action),
        # The prompt this names, so an answer on the row can't reach a newer one.
        "elicitation_id": str(event.get("elicitation_id") or ""),
        # Answered through the agent's API, as the person can't open the worker's session.
        "through_agent": through_agent,
        "yes_no": plain_yes_no(event),
        "native_delivery_attempt": attempt if isinstance(attempt, str) else None,
        "native_delivery_action": pinned if pinned in ("accept", "decline") else None,
        # What "Don't ask again" would keep allowing, when the prompt offers it.
        "remember": _remember_label(params),
        # The scope "Don't ask again" names on the row, e.g. "Bash" or "WebFetch(domain:x)".
        "remember_kind": _remember_kind(params),
        # Sent back with "Don't ask again", so the rule saved is the one shown.
        "remember_fingerprint": _remember_fingerprint(params),
    }


def _remember_fingerprint(params: Any) -> str | None:
    fingerprint = params.get("approval_request_fingerprint") if isinstance(params, dict) else None
    return fingerprint if isinstance(fingerprint, str) and fingerprint else None


def _remember_label(params: Any) -> str | None:
    from omnigent.errors import OmnigentError
    from omnigent.omni_agents.standing_approvals import normalized_rule, offered_rule, rule_label

    offered = offered_rule(params)
    if offered is None:
        return None
    try:
        return rule_label(normalized_rule(*offered))
    except OmnigentError:
        return None


def _remember_kind(params: Any) -> str | None:
    from omnigent.errors import OmnigentError
    from omnigent.omni_agents.standing_approvals import normalized_rule, offered_rule, rule_kind

    offered = offered_rule(params)
    if offered is None:
        return None
    try:
        return rule_kind(normalized_rule(*offered))
    except OmnigentError:
        return None


def _agent_workers(factory: FactoryRuntime, project: Project, ticket_id: str) -> set[str]:
    from omnigent.factory.ticket_workers import ticket_session_ids

    return ticket_session_ids(factory, project, ticket_id)


def task_prompt(
    factory: FactoryRuntime, project: Project, ticket: Ticket, elicitation_id: str
) -> tuple[str, str, dict[str, Any]] | None:
    """The prompt *elicitation_id* that one of the agent's own workers on *ticket* is
    stopped on: the working session, the session asking (a sub-agent's, or the same)
    and its pending event. The caller checks who may answer.

    Only a session the server started for this ticket counts, so linking someone
    else's session to a ticket doesn't make its prompts the ticket's.
    """
    pairs = _waiting_prompts(factory, [ticket]).get((ticket.project_id, ticket.id), [])
    if not pairs:
        return None
    workers = _agent_workers(factory, project, ticket.id)
    for working, asking in pairs:
        if working not in workers:
            continue
        for event in pending_elicitations.snapshot_for(asking):
            if event.get("elicitation_id") == elicitation_id:
                return working, asking, event
    return None


def pending_approvals(
    factory: FactoryRuntime,
    user_id: str | None,
    tickets: Iterable[Ticket],
    *,
    theirs: Mapping[tuple[str, str], Project] | None = None,
) -> dict[tuple[str, str], dict[str, Any]]:
    """The open *tickets* a working session is stopped on a prompt for, so the prompt
    is the caller's to see and answer.

    :param tickets: Only tickets whose prompts go to the caller.
    :param theirs: The agent, by ticket key ``(project_id, ticket_id)``, of the *tickets*
        whose prompts the caller answers through the agent's API (their own task on an
        agent, or one on an agent they manage). Only the agent's own workers on such a
        ticket count, so the caller needn't be able to read them. Any other session
        shows only when the caller can read it.
    :returns: For each such ticket, keyed ``(project_id, ticket_id)``, the session
        waiting, what it asks and the prompt's id, e.g. ``{"project_id": "p1",
        "ticket_id": "t1", "session_id": "conv_1",
        "action": "approve git checkout", "tool_name": None, "elicitation_id": "elicit_1",
        "through_agent": False, "yes_no": True, "native_delivery_attempt": None,
        "native_delivery_action": None, "remember": None}``.
    """
    tickets = list(tickets)
    try:
        stopped = _waiting_prompts(factory, tickets)
        blocked = {working for pairs in stopped.values() for working, _asking in pairs}
        store = factory.conversation_store
        if not blocked or store is None:
            return {}
        sessions = store.get_conversations(sorted(blocked))
        access = FactoryAccess(
            auth_provider=None,
            conversation_store=store,
            permission_store=factory.permission_store,
        )
        readable = set(_readable(access, user_id, list(sessions.values())))
        theirs = theirs or {}
        agent_workers = {
            key: _agent_workers(factory, theirs[key], key[1]) for key in stopped if key in theirs
        }
    except Exception as exc:  # noqa: BLE001 -- Wrappers can carry private cipher diagnostics.
        _logger.warning("Could not read task session links (%s)", type(exc).__name__)
        return {}
    found: dict[tuple[str, str], dict[str, Any]] = {}
    for key, pairs in stopped.items():
        workers = agent_workers.get(key, set())
        for working, asking in pairs:
            through_agent = working in workers
            if not through_agent and working not in readable:
                continue
            events = pending_elicitations.snapshot_for(asking)
            if events:
                found[key] = {
                    # The ticket the prompt is on, as a sub-task's shows on its task's row.
                    "project_id": key[0],
                    "ticket_id": key[1],
                    **_approval(working, events[0], through_agent=through_agent),
                }
                break
    return found
