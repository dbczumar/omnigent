"""The reads a standing job's task worker runs without asking.

What a standing job files starts its worker in the harness's asking mode, since no one
watched the run that filed it. Reading the work it was filed for changes nothing, though,
so a Claude Code worker on such a task starts with allow rules for commands and tools that
only read: a pull request, issue, repo or CI run, and a GitHub MCP server's reads. Anything
that writes still asks.

Each command here has no option that writes a file or runs another program; ``git log``,
``git diff`` and ``git show`` take ``--output`` and ``git fetch`` takes ``--upload-pack``,
so they're left out. Claude Code checks each part of a chained command against the rules
on its own, so a read chained to a write still asks.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from omnigent.entities import Conversation
    from omnigent.factory.runtime import FactoryRuntime

READ_ONLY_CLAUDE_RULES: tuple[str, ...] = (
    "Bash(gh pr view:*)",
    "Bash(gh pr diff:*)",
    "Bash(gh pr checks:*)",
    "Bash(gh pr list:*)",
    "Bash(gh issue view:*)",
    "Bash(gh issue list:*)",
    "Bash(gh repo view:*)",
    "Bash(gh run view:*)",
    "Bash(gh run list:*)",
    "Bash(git status:*)",
    "Bash(git blame:*)",
    "Bash(git ls-files:*)",
    "Bash(git rev-parse:*)",
    "mcp__github__github_read_api_call",
    "mcp__github__github_get_api_info",
    "mcp__github__github_get_service_info",
)


def read_rules(factory: FactoryRuntime, conversation: Conversation) -> list[dict[str, Any]]:
    """The read-only rules *conversation* starts with, as the launch read lists rules.

    Only a task worker whose task a standing job filed gets them; any other session's
    mode already decides what it reads unasked.
    """
    from omnigent.factory.ticket_workers import filed_by_standing_job, worker_ticket_id

    ticket_id = worker_ticket_id(conversation.labels)
    if ticket_id is None or conversation.project_id is None or conversation.archived:
        return []
    project = factory.project(conversation.project_id, refresh_gate=False)
    if project is None:
        return []
    ticket = factory.tickets.get_ticket(project.id, ticket_id)
    if ticket is None or not filed_by_standing_job(factory, project, ticket):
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
