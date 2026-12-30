"""Pre-authorized shipping for a project's ticket workers, when its owner turns it on.

With the owner-only :data:`WORKERS_SHIP_PRS_SETTING` on, a ticket's worker starts with
Claude Code allow rules for pushing its own branch and for squash-merging that branch's PR
pinned to a commit. Rules are fixed at launch but the review sign-off lands later, so the
merge rule is a prefix and :func:`merge_refusal`, run on every tool call, refuses any
merge of the branch other than the exact one for the commit the sign-off names, once no
sign-off is still owed. Auto mode still judges everything else, so a force push, another
branch, or any other merge still needs a person.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from omnigent.entities import Conversation, Project
    from omnigent.factory.runtime import FactoryRuntime
    from omnigent.factory.ticket_store import Ticket

#: Owner-only project setting; off unless the owner sets it to ``true``.
WORKERS_SHIP_PRS_SETTING = "workers_ship_prs"

# What ticket_branch_name makes: only a ticket's own worker is started on one.
_WORKER_BRANCH = re.compile(r"omni/t-(\d+)-[0-9a-f]{8}")
_BRANCH = r"omni/t-\d+-[0-9a-f]{8}"
_FULL_SHA = re.compile(r"[0-9a-f]{40}")
_SHIPPING_COMMAND = re.compile(
    rf"git push (?:-u )?origin {_BRANCH}|gh pr merge {_BRANCH} --squash --match-head-commit"
)
# One step of a shell command: what a Claude Code rule is matched against.
#: Server-owned session label: whether its last launch read got the shipping rules,
#: which then stay in Claude Code's allow list for that whole run.
SHIPPING_ISSUED_LABEL_KEY = "omnigent.factory_worker_ships"
# Any spelling of a PR merge, or of a push, however wrapped, quoted or prefixed.
_MERGE_WORDS = re.compile(r"\bpr\b.*\bmerge\b", re.DOTALL)
_PUSH_WORDS = re.compile(r"\bpush\b")
# The one shape a merge command may have besides the bare merge: run from a folder.
_CD_PREFIX = re.compile(r"cd [^\s;&|`$()<>\\'\"]+ && ")


def push_commands(branch: str) -> tuple[str, ...]:
    """The exact pushes of *branch* a worker may run; no force, no other ref."""
    return (f"git push -u origin {branch}", f"git push origin {branch}")


def merge_prefix(branch: str) -> str:
    """The squash-merge of *branch*'s PR, short of the commit it is pinned to."""
    return f"gh pr merge {branch} --squash --match-head-commit"


def merge_command(branch: str, sha: str) -> str:
    """The exact squash-merge of *branch*'s PR, refused by GitHub unless its head is *sha*."""
    return f"{merge_prefix(branch)} {sha}"


def is_shipping_command(command: object) -> bool:
    """Whether *command* has one of the shapes :func:`shipping_commands` gives."""
    return isinstance(command, str) and _SHIPPING_COMMAND.fullmatch(command) is not None


def claude_rule(command: str) -> str:
    """The Claude Code allow rule for a shipping *command*: the merge takes one commit."""
    return f"Bash({command}:*)" if command.endswith("--match-head-commit") else f"Bash({command})"


def ships_prs(settings: dict[str, Any]) -> bool:
    """Whether the project's owner turned pre-authorized shipping on."""
    return settings.get(WORKERS_SHIP_PRS_SETTING) is True


def _worker_ticket(
    factory: FactoryRuntime, conversation: Conversation
) -> tuple[Project, Ticket, str, dict[str, Any]] | None:
    """The open ticket *conversation* works on its own branch, when its project ships."""
    from omnigent.factory.project_settings import factory_settings
    from omnigent.factory.stages import project_stages
    from omnigent.factory.ticket_workers import worker_ticket_id

    ticket_id = worker_ticket_id(conversation.labels)
    branch = conversation.git_branch
    match = _WORKER_BRANCH.fullmatch(branch) if branch else None
    if ticket_id is None or match is None or branch is None or conversation.project_id is None:
        return None
    if conversation.archived or conversation.parent_conversation_id is not None:
        return None
    project = factory.project(conversation.project_id, refresh_gate=False)
    if project is None or not factory.project_active(project):
        return None
    settings = factory_settings(project.config)
    if not ships_prs(settings):
        return None
    ticket = factory.tickets.get_ticket(project.id, ticket_id)
    if ticket is None or ticket.number != int(match.group(1)):
        return None
    stage = project_stages(settings).get(ticket.stage_id)
    if stage is None or stage.is_complete:
        return None
    return project, ticket, branch, settings


def shipping_commands(factory: FactoryRuntime, conversation: Conversation) -> list[str]:
    """The commands *conversation*, a ticket's worker, may run without asking.

    None unless the project's owner turned shipping on, the session is the ticket's own
    worker on its own branch, and the ticket is still open. The last is the merge's prefix,
    which :func:`merge_refusal` holds to the reviewed commit.
    """
    found = _worker_ticket(factory, conversation)
    if found is None:
        return []
    branch = found[2]
    return [*push_commands(branch), merge_prefix(branch)]


def _owed(project: Project, ticket: Ticket, settings: dict[str, Any]) -> list[str]:
    """The sign-offs the ticket's end stages still need."""
    from omnigent.factory.signoffs import pending_sign_offs
    from omnigent.factory.stages import project_stages

    return list(
        dict.fromkeys(
            key
            for end in project_stages(settings).end_stages
            for key in pending_sign_offs(
                ticket.labels,
                requested_by=ticket.requested_by,
                owner=project.user_id,
                stage_id=end.id,
                settings=settings,
            )
        )
    )


def rules_issued(conversation: Conversation) -> bool:
    """Whether *conversation*'s Claude run started with the shipping rules."""
    return (conversation.labels or {}).get(SHIPPING_ISSUED_LABEL_KEY) == "1"


def _approved_sha(ticket: Ticket) -> str:
    from omnigent.factory.signoffs import APPROVED_LABEL, label_values

    return label_values(ticket.labels).get(APPROVED_LABEL, "").strip().lower()


def merge_refusal(factory: FactoryRuntime, conversation: Conversation, command: str) -> str | None:
    """Why *command* may not run under a worker's shipping rules, or ``None``.

    Judged only in a run that started with the rules, which stay allowed for that whole
    run. Any command that might merge a PR must then be exactly the approved merge of
    the worker's branch, so no wrapper or spelling the rule might match runs unjudged;
    once the rules no longer apply (the ticket closed, shipping was turned off), its
    merges and its branch's pushes are refused. Everything else is left to Auto mode.
    """
    branch = conversation.git_branch
    if not branch or not rules_issued(conversation):
        return None
    merging = _MERGE_WORDS.search(command) is not None
    pushing = _PUSH_WORDS.search(command) is not None and branch in command
    if not merging and not pushing:
        return None
    try:
        found = _worker_ticket(factory, conversation)
    except Exception:  # noqa: BLE001 - a failed read must hold the rules, not free them
        found = None
    if found is None:
        return (
            "This run's pre-approved pushes and merge no longer apply: the ticket is closed "
            "or the project's owner turned workers' shipping off. A person has to approve "
            "this, and the worker has to be started again to pick up the project's rules."
        )
    if not merging:
        return None
    project, ticket, branch, settings = found
    sha = _approved_sha(ticket)
    if not _FULL_SHA.fullmatch(sha):
        return (
            f"Not yet: T-{ticket.number} has no review sign-off naming the reviewed commit. "
            "It needs the ticket's `approved` sign-off on the full commit sha first."
        )
    try:
        owed = _owed(project, ticket, settings)
    except Exception:  # noqa: BLE001 - as above
        owed = ["(couldn't read the ticket's sign-offs)"]
    if owed:
        return (
            f"Not yet: T-{ticket.number} still needs these sign-offs before it merges: "
            f"{', '.join(owed)}."
        )
    allowed = merge_command(branch, sha)
    if _CD_PREFIX.sub("", command.strip(), count=1) != allowed:
        return (
            f"Only `{allowed}` is pre-approved, run on its own: the reviewed commit, with "
            "nothing added. Any other merge needs a person's approval."
        )
    return None


def shipping_rules(factory: FactoryRuntime, conversation: Conversation) -> list[dict[str, Any]]:
    """:func:`shipping_commands` as the launch read lists rules, for the runner to apply."""
    return [
        {
            "object": "standing_approval",
            "harness": "claude",
            "rule": {"type": "command", "tool": "Bash", "command": command},
            "label": f"Run `{command}`",
        }
        for command in shipping_commands(factory, conversation)
    ]


def kickoff_note(branch: str) -> str:
    """What a worker whose project ships PRs is told it may run without asking."""
    return (
        "This project lets you ship your own PR without asking, run exactly as written, "
        f"each as its own command: `{push_commands(branch)[0]}`, and, once the ticket's "
        "`approved` sign-off names the reviewed commit and no other sign-off is owed, "
        f"`{merge_prefix(branch)} <that full sha>`. Any other push or merge still needs a "
        "person's approval."
    )
