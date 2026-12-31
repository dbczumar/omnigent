"""A filed review request is done only once it says what the review found.

A requester that files a review (``kind: review`` on ``project_ticket_file``) waits for the
review's findings, so a move to Done that carries none is held: the ticket keeps its
stage and gets a ``needs-findings`` label, which an auditor reads like any label, and the
agent is told what the move needs. A review of a pull request also needs a link to the
review posted on it; a review of a change with no pull request has nowhere to post one.
The kind comes from the filing's created event, which only the server writes, so a ticket
can't opt in or out by editing its labels.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from omnigent.errors import ErrorCode, OmnigentError
from omnigent.factory.deploy_hold import moves_to_done, stage_name
from omnigent.factory.ticket_store import EVENT_PAGE_MAX, parse_id
from omnigent.factory.tickets import LABELS_MAX

if TYPE_CHECKING:
    from omnigent.entities import Project
    from omnigent.factory.runtime import FactoryRuntime

#: The filing kind of a review request.
REVIEW_KIND = "review"
#: Marks a review request whose move to Done was held for its findings and link.
NEEDS_FINDINGS_LABEL = "needs-findings"
#: The label's value, so a reader knows what's missing without the ticket's history.
NEEDS_FINDINGS_VALUE = "the review's findings and a link to the posted review"
#: The value for a review of a change with no pull request.
NEEDS_FINDINGS_ONLY_VALUE = "the review's findings"
#: A link to a posted review on a GitHub pull request, or one of its comments.
REVIEW_LINK = re.compile(
    r"https://github\.com/[\w.-]+/[\w.-]+/pull/\d+(?:/(?:files|changes))?"
    r"#(?:pullrequestreview-\d+|discussion_r\d+|r\d+|issuecomment-\d+)"
)
_URL = re.compile(r"https?://\S+")
#: A request that names a pull request: by its URL, or as "PR 950", "PR-950", "PRs #950"
#: or "pull request #950".
_NAMES_PULL_REQUEST = re.compile(
    r"github\.com/[\w.-]+/[\w.-]+/pull/\d+|\bPRs?\s*[-#]?\s*\d+|\bpull requests?\s*#?\d+",
    re.IGNORECASE,
)
#: The fewest characters, links aside, that a closing comment needs to say what was found.
_FINDINGS_MIN_CHARS = 20
#: What a held move says, so the agent posts the review and moves the ticket again.
HELD_NOTE = (
    "Not moved to {stage}: this is a review request, so it's done only with the review's "
    "findings and a link to the posted review (a pull request review or review comment "
    "URL). The ticket is still in {current}. Post the review, then move the ticket again "
    "with a comment that says what you found, even if it's nothing, and links the review."
)
#: The held note for a review of a change with no pull request.
HELD_FINDINGS_ONLY_NOTE = (
    "Not moved to {stage}: this is a review request, so it's done only with the review's "
    "findings. The ticket is still in {current}. Move it again with a comment that says "
    "what you found, even if it's nothing."
)


def _review_filing(
    factory: FactoryRuntime, project: Project, ticket_id: str
) -> Mapping[str, Any] | None:
    """The created event's payload of *ticket_id* when it was filed as a review request."""
    key = parse_id(ticket_id)
    if key is None:
        return None
    first = factory.tickets.list_events(project.id, key, limit=1).items
    payload = first[0].payload if first and first[0].kind == "created" else None
    source = payload.get("source") if payload is not None else None
    if isinstance(source, Mapping) and source.get("kind") == REVIEW_KIND:
        return payload
    return None


def is_review_request(factory: FactoryRuntime, project: Project, ticket_id: str) -> bool:
    """Whether *ticket_id* on *project* was filed as a review request."""
    return _review_filing(factory, project, ticket_id) is not None


def has_findings(text: str, *, needs_link: bool = True) -> bool:
    """Whether *text* says something beyond its links and, when *needs_link*, links a
    posted review."""
    return (not needs_link or REVIEW_LINK.search(text) is not None) and len(
        _URL.sub("", text).strip()
    ) >= _FINDINGS_MIN_CHARS


def names_pull_request(text: str) -> bool:
    """Whether a review request's *text* names a pull request to post the review on."""
    return _NAMES_PULL_REQUEST.search(text) is not None


def _reported_since_move(factory: FactoryRuntime, project: Project, ticket_id: str) -> bool:
    """Whether a comment since the ticket's last stage move already gave the findings."""
    key = parse_id(ticket_id)
    if key is None:
        return False
    events = factory.tickets.list_events(project.id, key, newest_first=True, limit=EVENT_PAGE_MAX)
    for event in events.items:
        if event.kind == "updated" and "stage" in event.payload:
            return False
        if event.kind == "comment" and has_findings(str(event.payload.get("text") or "")):
            return True
    return False


def hold_for_findings(
    factory: FactoryRuntime, project: Project, arguments: dict[str, Any]
) -> tuple[dict[str, Any], str | None]:
    """*arguments* for an agent's ticket update, held off Done while a review says nothing.

    A held update keeps the rest of its edit, its comment for agents, and adds the
    ``needs-findings`` label. One that goes through drops that label.

    :returns: The arguments to apply and, when held, the note for the agent.
    """
    stage = moves_to_done(project, arguments.get("stage_id"))
    ticket_id = str(arguments.get("ticket_id", ""))
    filing = _review_filing(factory, project, ticket_id) if stage is not None else None
    if stage is None or filing is None:
        return arguments, None
    # As filed, from the event only the server writes, so editing the ticket's text
    # doesn't take a pull request's review out of needing its link.
    needs_link = names_pull_request(f"{filing.get('title', '')}\n{filing.get('description', '')}")
    # Without a link to look for, any earlier comment, such as the server's own notices,
    # would pass for findings, so only the closing comment counts.
    if has_findings(str(arguments.get("comment") or ""), needs_link=needs_link) or (
        needs_link and _reported_since_move(factory, project, ticket_id)
    ):
        removed = [*arguments.get("remove_labels", ()), NEEDS_FINDINGS_LABEL]
        return {**arguments, "remove_labels": list(dict.fromkeys(removed))}, None
    held = {key: value for key, value in arguments.items() if key not in ("stage_id", "final")}
    if held.get("comment") is not None:
        held["audience"] = "agents"
    added = [
        label
        for label in arguments.get("add_labels", ())
        if label.get("key") != NEEDS_FINDINGS_LABEL
    ]
    value = NEEDS_FINDINGS_VALUE if needs_link else NEEDS_FINDINGS_ONLY_VALUE
    if len(added) >= LABELS_MAX:
        raise OmnigentError(
            f"Not moved to {stage}: this review request needs {value}, and this update "
            f"already adds {LABELS_MAX} labels, so there's no room to mark it. "
            "Add fewer labels.",
            code=ErrorCode.INVALID_INPUT,
        )
    held["add_labels"] = [*added, {"key": NEEDS_FINDINGS_LABEL, "value": value}]
    held["remove_labels"] = [
        key for key in arguments.get("remove_labels", ()) if key != NEEDS_FINDINGS_LABEL
    ]
    key = parse_id(ticket_id)
    ticket = factory.tickets.get_ticket(project.id, key) if key is not None else None
    current = stage_name(project, ticket.stage_id) if ticket is not None else "its stage"
    note = HELD_NOTE if needs_link else HELD_FINDINGS_ONLY_NOTE
    return held, note.format(stage=stage, current=current)
