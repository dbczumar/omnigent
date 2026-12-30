"""An agent's move to Done waits until the app runs the task's merged change.

A worker that checks its change on a local copy can't tell whether the deploy with its
merge is live, so its Done could come before anyone could see the change on the app. When
an agent moves a ticket into a done stage and one of its merged pull requests isn't in the
build this server runs yet, the move is held instead: the ticket keeps its stage and gets
a ``waiting`` label "on a deployed check of owner/repo@sha (#n)", which the board scan ends
once a server runs a build that includes the merge.

Only a running build that is an older commit on the merge's own line holds a move, so a
change to a repository this app isn't built from never waits. A read that fails lets the
move through, as before.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from omnigent.build_commit import running_build_commit
from omnigent.errors import ErrorCode, OmnigentError
from omnigent.factory.project_settings import factory_settings
from omnigent.factory.stages import CANCELLED, project_stages
from omnigent.factory.stall import WAITING_LABEL, DeployWait, wait_deploy
from omnigent.factory.ticket_outputs import PULL_REQUEST_OUTPUT, linked_pull_requests
from omnigent.factory.ticket_store import EVENT_PAGE_MAX, parse_id
from omnigent.factory.tickets import COMMENT_MAX_CHARS, LABELS_MAX, final_update_problem
from omnigent.server import github_pr_status

if TYPE_CHECKING:
    from omnigent.entities import Project
    from omnigent.factory.runtime import FactoryRuntime

_logger = logging.getLogger(__name__)
#: The linked pull requests a held move reads, newest first.
_LINKS_READ = 20
#: Longest a Done move waits on GitHub before it goes through unchecked.
_READ_DEADLINE_S = 10.0
#: How a running build relates to a merge it doesn't include yet: an older commit on its line.
_NOT_YET_DEPLOYED = "behind"
#: What a move to Done that was held says, so the agent leaves the ticket where it is.
HELD_NOTE = (
    "Not moved to {stage}: waiting on a deployed check. The ticket is still in {current}. "
    "The app doesn't run {merge} yet. The wait ends by itself when the deploy that includes "
    "it is live; then check the change on the deployed app and move the ticket again."
)
#: Starts the comment a held move kept, so the move that later goes through can find it.
KEPT_PREFIX = "Kept for when the move to Done goes through: "
#: Added to the held note when the move carried a comment, which waits with the move.
HELD_COMMENT_NOTE = (
    " Your comment was kept in its activity for agents, not as its summary; it becomes the "
    "final update when the move goes through, unless that move posts its own."
)

#: Reads ``(owner, repo, merge, running)`` pairs' compare statuses; see ``commit_comparisons``.
ReadComparisons = Callable[
    [Sequence[tuple[str, str, str, str]]],
    Awaitable[Mapping[tuple[str, str, str, str], str | None]],
]


def moves_to_done(project: Project, stage_id: str | None) -> str | None:
    """The done stage's name when *stage_id* is one, else ``None``; cancelling isn't held."""
    if stage_id is None:
        return None
    stage = project_stages(factory_settings(project.config)).get(stage_id)
    if stage is None or not stage.is_complete or stage.outcome == CANCELLED:
        return None
    return stage.name


def stage_name(project: Project, stage_id: str) -> str:
    """*stage_id*'s name on *project*'s board, or the id when the board has no such stage."""
    stage = project_stages(factory_settings(project.config)).get(stage_id)
    return stage.name if stage is not None else stage_id


def _linked_urls(
    factory: FactoryRuntime, project: Project, ticket_id: str, new_outputs: Sequence[Any]
) -> tuple[list[str], list[dict[str, Any]], str | None]:
    """The ticket's GitHub pull request links, with the new ones first, its labels and stage."""
    key = parse_id(ticket_id)
    ticket = factory.tickets.get_ticket(project.id, key) if key is not None else None
    if ticket is None:
        return [], [], None
    events = factory.tickets.recent_events(
        project.id, ticket.id, "output", before=ticket.next_event_position, limit=_LINKS_READ
    )
    urls = [
        str(output.get("url"))
        for output in new_outputs
        if isinstance(output, Mapping) and output.get("type") == PULL_REQUEST_OUTPUT
    ]
    urls += [
        url
        for url, _ in linked_pull_requests(
            ((event.position, event.payload) for event in events), _LINKS_READ
        )
    ]
    found = [url for url in dict.fromkeys(urls) if github_pr_status.is_github_pull_request(url)]
    return found, list(ticket.labels), ticket.stage_id


def _held_closing_note(factory: FactoryRuntime, project: Project, ticket_id: str) -> str | None:
    """The comment the latest held move to Done kept, since the ticket's last stage move.

    Only a note that reads as a final update is carried, so carrying it never refuses the
    move that brings it.
    """
    key = parse_id(ticket_id)
    if key is None:
        return None
    events = factory.tickets.list_events(project.id, key, newest_first=True, limit=EVENT_PAGE_MAX)
    for event in events.items:
        if event.kind == "updated" and "stage" in event.payload:
            return None
        text = str(event.payload.get("text") or "")
        if (
            event.kind == "comment"
            and event.payload.get("audience") == "agents"
            and text.startswith(KEPT_PREFIX)
        ):
            kept = text.removeprefix(KEPT_PREFIX).strip()
            return kept if kept and final_update_problem(kept) is None else None
    return None


async def undeployed_merge(
    urls: Sequence[str],
    *,
    running: str | None,
    scope: str,
    token: str | None,
    transport: Any = None,
) -> DeployWait | None:
    """The first merge among *urls* that the *running* build doesn't include yet."""
    if not urls or running is None:
        return None
    statuses = await github_pr_status.pull_request_statuses(
        list(urls),
        scope=scope,
        token=token,
        transport=transport,
        deadline_s=_READ_DEADLINE_S,
        checks=False,
    )
    merges: list[tuple[str, str, str, int]] = []
    for status in statuses:
        merge = status.get("merge_commit_sha")
        parts = github_pr_status.pull_request_parts(status["url"])
        if status.get("state") == "MERGED" and isinstance(merge, str) and parts is not None:
            merges.append((parts[0], parts[1], merge, parts[2]))
    if not merges:
        return None
    pairs = [(owner, repo, merge, running) for owner, repo, merge, _ in merges]
    relations = await github_pr_status.commit_comparisons(
        pairs, scope=scope, token=token, transport=transport, deadline_s=_READ_DEADLINE_S
    )
    for owner, repo, merge, number in merges:
        if relations.get((owner, repo, merge, running)) == _NOT_YET_DEPLOYED:
            return DeployWait(owner, repo, merge[:12], number)
    return None


async def hold_for_deploy(
    factory: FactoryRuntime,
    project: Project,
    arguments: dict[str, Any],
    *,
    app_state: Any,
) -> tuple[dict[str, Any], str | None]:
    """*arguments* for an agent's ticket update, held off Done while its merge isn't live.

    A held update keeps the rest of its edit without the move or a final update, and adds
    the deploy wait. Its comment is kept for agents, since a closing note as the task's
    summary would say it's done while it isn't. A later move to Done that goes through
    without a comment of its own posts that note as its final update. A move that goes
    through drops an old deploy wait, which only a done move could have left behind.

    :returns: The arguments to apply and, when held, the note for the agent.
    """
    stage = moves_to_done(project, arguments.get("stage_id"))
    if stage is None:
        return arguments, None
    urls, labels, current = await asyncio.to_thread(
        _linked_urls, factory, project, str(arguments["ticket_id"]), arguments.get("outputs") or ()
    )
    try:
        scope, token = await github_pr_status.viewer_credential(app_state, project.user_id)
        found = await undeployed_merge(
            urls,
            running=await asyncio.to_thread(running_build_commit),
            scope=scope,
            token=token,
            transport=getattr(app_state, "factory_github_transport", None),
        )
    except Exception:
        _logger.warning("Could not check whether a ticket's merge is deployed", exc_info=True)
        found = None
    waiting = next(
        (str(label.get("value", "")) for label in labels if label.get("key") == WAITING_LABEL),
        None,
    )
    if found is None:
        if arguments.get("comment") is None:
            note = await asyncio.to_thread(
                _held_closing_note, factory, project, str(arguments["ticket_id"])
            )
            if note is not None:
                arguments = {**arguments, "comment": note, "final": True}
                arguments.pop("audience", None)
        sets_waiting = any(
            label.get("key") == WAITING_LABEL for label in arguments.get("add_labels", ())
        )
        if waiting is not None and wait_deploy(waiting) is not None and not sets_waiting:
            removed = [*arguments.get("remove_labels", ()), WAITING_LABEL]
            return {**arguments, "remove_labels": list(dict.fromkeys(removed))}, None
        return arguments, None
    held = {key: value for key, value in arguments.items() if key not in ("stage_id", "final")}
    comment = held.get("comment")
    kept = comment is not None and len(KEPT_PREFIX) + len(comment) <= COMMENT_MAX_CHARS
    if comment is not None:
        held["audience"] = "agents"
    if kept:
        held["comment"] = KEPT_PREFIX + comment
    added = [
        label for label in arguments.get("add_labels", ()) if label.get("key") != WAITING_LABEL
    ]
    if len(added) >= LABELS_MAX:
        raise OmnigentError(
            f"Not moved to {stage}: waiting on a deployed check, and this update already adds "
            f"{LABELS_MAX} labels, so there's no room for the wait. Add fewer labels.",
            code=ErrorCode.INVALID_INPUT,
        )
    held["add_labels"] = [*added, {"key": WAITING_LABEL, "value": found.value}]
    held["remove_labels"] = [
        key for key in arguments.get("remove_labels", ()) if key != WAITING_LABEL
    ]
    note = HELD_NOTE.format(
        stage=stage,
        current=stage_name(project, current) if current is not None else "its stage",
        merge=found.merge,
    )
    return held, note + (HELD_COMMENT_NOTE if kept else "")
