"""The reads a standing job's task worker runs without asking.

What a standing job files starts its worker in the harness's asking mode, since no one
watched the run that filed it. Reading the work it was filed for changes nothing, though,
so a Claude Code worker on such a task reads a pull request, issue, repo or CI run, and
a GitHub MCP server's reads, without asking, and keeps its own ticket up. Anything else
that writes still asks.

The MCP reads are launch allow rules: they take no shell. A shell command is a prefix
match to Claude Code, so ``git status > file`` would match a ``git status`` rule; instead
the server answers the worker's prompt for a command only when it's one of these reads
with no shell syntax at all (no redirect, pipe, chaining, substitution or expansion), and
none of its options that write a file, run another program or open a browser. ``git
log``, ``git diff`` and ``git show`` take ``--output``, and ``git fetch`` takes
``--upload-pack``, so they're left out.
"""

from __future__ import annotations

import logging
import re
import shlex
from typing import TYPE_CHECKING, Any

from omnigent.factory.project_settings import factory_settings
from omnigent.factory.stages import project_stages
from omnigent.mcp_selection import FACTORY_MCP_SERVICE
from omnigent.omni_agents.categories import CATEGORY_LABEL, CATEGORY_MAX_CHARS, ticket_category

if TYPE_CHECKING:
    from omnigent.entities import Conversation
    from omnigent.factory.runtime import FactoryRuntime

_logger = logging.getLogger(__name__)
#: The worker's bookkeeping on its own ticket, answered without asking.
#: A stopgap: once a standing job's workers run in Auto with one batched question for what
#: they'd otherwise ask, delete this, :func:`answers_own_ticket_prompt` and its use in the
#: permission hook route.
#: Each tool's arguments that stay bookkeeping. A stage move, a label other than the task's
#: category, a title, priority or related-ticket change, a final update or another session's
#: link still asks.
OWN_TICKET_FACTORY_TOOLS: dict[str, frozenset[str]] = {
    f"mcp__omnigent__{FACTORY_MCP_SERVICE}__{name}": frozenset(fields)
    for name, fields in (
        (
            "ticket_comment",
            ("ticket_id", "text", "audience", "outputs", "final", "expected_last_position"),
        ),
        (
            "ticket_update",
            (
                "ticket_id",
                "comment",
                "audience",
                "outputs",
                "final",
                "expected_last_position",
                "add_labels",
            ),
        ),
        ("ticket_link_session", ("ticket_id", "session_id", "involvement")),
    )
}
#: Tools that only read and take no shell, allowed when the worker starts.
READ_ONLY_CLAUDE_RULES: tuple[str, ...] = (
    "mcp__github__github_read_api_call",
    "mcp__github__github_get_api_info",
    "mcp__github__github_get_service_info",
)

#: Shell commands that only read, by their leading words.
READ_ONLY_COMMANDS: tuple[tuple[str, ...], ...] = (
    ("gh", "pr", "view"),
    ("gh", "pr", "diff"),
    ("gh", "pr", "checks"),
    ("gh", "pr", "list"),
    ("gh", "issue", "view"),
    ("gh", "issue", "list"),
    ("gh", "repo", "view"),
    ("gh", "run", "view"),
    ("gh", "run", "list"),
    ("git", "status"),
    ("git", "blame"),
    ("git", "ls-files"),
    ("git", "rev-parse"),
)

# Anything the shell acts on: redirects, pipes, chaining, substitution, expansion, globs.
_SHELL_SYNTAX = re.compile(r"[<>|;&`$(){}\[\]*?~!#\\\n\r]")
# Options that open a browser or hand off to another program, or read a file named outside
# the repo (``git blame --contents``).
_REFUSED_OPTIONS = frozenset({"--web", "--browse", "--contents", "--ignore-revs-file"})


def _refused_option(word: str) -> bool:
    if word.startswith("--"):
        return word.partition("=")[0] in _REFUSED_OPTIONS
    # Short options combine (``-cw`` is ``-c -w``) and take ``=``: refuse any with a ``w``.
    return word.startswith("-") and "w" in word.partition("=")[0]


def is_read_only_command(command: object) -> bool:
    """Whether *command* is one of :data:`READ_ONLY_COMMANDS` and nothing more."""
    if not isinstance(command, str) or not command.strip() or _SHELL_SYNTAX.search(command):
        return False
    # Only plain spaces between words: a tab, NUL or other unprinted character can split
    # words differently for the shell than for this check.
    if not command.isascii() or not command.isprintable():
        return False
    try:
        words = shlex.split(command)
    except ValueError:
        return False
    if any(_refused_option(word) for word in words):
        return False
    # Whole words: ``git statusx`` could be a configured alias that runs anything.
    return any(tuple(words[: len(prefix)]) == prefix for prefix in READ_ONLY_COMMANDS)


def filed_by_standing_job_worker(
    factory: FactoryRuntime, conversation: Conversation, *, finished: bool = False
) -> bool:
    """Whether *conversation* is the live worker of a task a standing job filed.

    With *finished*, also a worker archived because its task reached an end stage.
    """
    from omnigent.factory.ticket_workers import (
        ended_with_its_ticket,
        filed_by_standing_job,
        worker_ticket_id,
    )

    ticket_id = worker_ticket_id(conversation.labels)
    if ticket_id is None or conversation.project_id is None:
        return False
    if conversation.archived and not finished:
        return False
    project = factory.project(conversation.project_id, refresh_gate=False)
    if project is None:
        return False
    ticket = factory.tickets.get_ticket(project.id, ticket_id)
    if ticket is None:
        return False
    if conversation.archived:
        stage = project_stages(factory_settings(project.config)).get(ticket.stage_id)
        if stage is None or not stage.is_complete:
            return False
        if not ended_with_its_ticket(factory, project, ticket.id, conversation.id):
            return False
    return filed_by_standing_job(factory, project, ticket)


def read_rules(factory: FactoryRuntime, conversation: Conversation) -> list[dict[str, Any]]:
    """The read-only rules *conversation* starts with, as the launch read lists rules.

    Only a task worker whose task a standing job filed gets them; any other session's
    mode already decides what it reads unasked.
    """
    if not filed_by_standing_job_worker(factory, conversation):
        return []
    return [
        {
            "object": "standing_approval",
            "harness": "claude",
            "rule": {"type": "read", "rule": rule},
            "label": f"Read with `{rule}`",
        }
        for rule in READ_ONLY_CLAUDE_RULES
    ]


def answers_read_prompt(
    factory: FactoryRuntime,
    conversation: Conversation,
    tool_name: str,
    tool_input: dict[str, Any] | None,
) -> bool:
    """Whether the server allows *conversation*'s prompt for a read, so nobody's asked.

    Only for a standing job's worker, and only a Bash call that's a read with no shell
    syntax. Fails closed: the prompt shows.
    """
    tool_input = tool_input or {}
    if tool_name != "Bash" or not is_read_only_command(tool_input.get("command")):
        return False
    # Running outside the sandbox is a person's call, whatever the command.
    if tool_input.get("dangerouslyDisableSandbox"):
        return False
    try:
        return filed_by_standing_job_worker(factory, conversation)
    except Exception:
        # A session or task that can't be read leaves Claude Code's prompt in place.
        _logger.warning(
            "Couldn't tell whether %s may read unasked", conversation.id, exc_info=True
        )
        return False


def _names_a_category(label: Any) -> bool:
    if not isinstance(label, dict) or label.get("key") != CATEGORY_LABEL:
        return False
    value = label.get("value")
    return isinstance(value, str) and 0 < len(value.strip()) <= CATEGORY_MAX_CHARS


def answers_own_ticket_prompt(
    factory: FactoryRuntime,
    conversation: Conversation,
    tool_name: str,
    tool_input: dict[str, Any] | None,
) -> bool:
    """Whether the server allows a standing job's worker's comment, update or link on its own
    ticket, so nobody's asked.

    Any other ticket, or another board, still asks: these tools act on the session's own
    project, and the ticket they name must be the one the worker works. So does any argument
    past a comment or its own link. Fails closed.
    """
    from omnigent.factory.ticket_workers import worker_ticket_id

    fields = OWN_TICKET_FACTORY_TOOLS.get(tool_name)
    if fields is None or not isinstance(tool_input, dict) or not set(tool_input) <= fields:
        return False
    # A final update speaks for the ticket to the human; another session's link isn't its own.
    if (final := tool_input.get("final")) is not None and final is not False:
        return False
    if tool_input.get("session_id") not in (None, conversation.id):
        return False
    # The server asks every task for a category, even after its final move.
    labels = tool_input.get("add_labels", [])
    if not isinstance(labels, list) or not all(_names_a_category(label) for label in labels):
        return False
    named = tool_input.get("ticket_id")
    own = worker_ticket_id(conversation.labels)
    if not isinstance(named, str) or not named or own is None or conversation.project_id is None:
        return False
    try:
        # The final move archives the worker, and its receipt is what asks for the category.
        finished = bool(labels) and set(tool_input) <= {"ticket_id", "add_labels"}
        if not filed_by_standing_job_worker(factory, conversation, finished=finished):
            return False
        # Read as the tool reads it, so whatever form names the ticket, it's this one.
        ticket = factory.tickets.get_ticket(conversation.project_id, named)
        if ticket is None or ticket.id != own:
            return False
        # Naming the category is the worker's; changing one a person set is not.
        return not labels or ticket_category(ticket.labels) is None
    except Exception:
        _logger.warning(
            "Couldn't tell whether %s may write its ticket unasked", conversation.id, exc_info=True
        )
        return False
