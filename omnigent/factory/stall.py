"""The stall rules the board scanner and the ticket cards share.

Everything here is a pure function of a ticket's labels and stage, the project's
reliability settings and its recorded activity, so the scanner and a card read the
same answer.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from omnigent.factory.assignees import assigned_identity, assigned_person

DEFAULT_STALL_MINUTES = 30
WAITING_LABEL = "waiting"
#: A task an agent's chat handed to another of the person's agents; that chat follows it up.
HANDED_OFF_LABEL = "omni-via"
NEEDS_HUMAN_LABEL = "needs-human"
#: The waits a ``waiting`` label may hold, named for the person who sets it.
WAIT_FORMS = (
    "an ISO time with a timezone, such as 2026-12-30T09:00:00+00:00, "
    "optionally followed by a note",
    "question, while the ticket has an open question",
    "budget, while the spend budget holds it",
    "go, until the person who asked says to start it",
    "on T-12, while another ticket in this project is not done",
    "on owner/repo@branch past 1a2b3c4, until that GitHub branch's head moves past the commit",
    "on a deployed check of owner/repo@1a2b3c4, optionally followed by its pull request as "
    "(#12), until the app runs a build with that merge",
)
_WAIT_ON_TICKET = re.compile(r"on T-(\d+)")
_WAIT_ON_BRANCH = re.compile(
    r"on ([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)@(\S+) past ([0-9a-fA-F]{7,40})"
)
_WAIT_ON_DEPLOY = re.compile(
    r"on a deployed check of ([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)@([0-9a-fA-F]{7,40})"
    r"(?: \(#([0-9]+)\))?"
)
#: A task the person said not to start yet waits on this until they say go.
WAIT_FOR_GO = "go"
#: The text the task hand-off writes, naming the agent that does the work.
_HAND_OFF_WAIT = re.compile(r"on .+, which does it")


def system_event(event: Any) -> bool:
    """An agent identity writing without an acting session is a system writer."""
    return event.actor.agent_id is not None and event.actor.session_id is None


def positive_minutes(value: object, default: float) -> float:
    """*value* when it's a positive number of minutes, else *default*."""
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
        return value
    return default


@dataclass(frozen=True)
class StallRules:
    """A project's reliability settings for stall reminders, read once per pass.

    :param enabled: Whether reminders run at all.
    :param watched: Stage ids whose idle cards can stall, each mapped to its name.
    :param thresholds: The raw per-stage minutes, as the project stored them.
    :param default_minutes: The project's stall minutes, which a stage without its own uses.
    """

    enabled: bool
    watched: dict[str, str] = field(default_factory=dict)
    thresholds: Mapping[str, Any] = field(default_factory=dict)
    default_minutes: float = DEFAULT_STALL_MINUTES

    def minutes_for(self, stage_id: str) -> float:
        """The idle minutes a card in *stage_id* may stay before it stalls."""
        value = self.thresholds.get(stage_id, self.default_minutes)
        return positive_minutes(value, self.default_minutes)


def stall_rules(project_config: Mapping[str, Any], stages: Iterable[Any]) -> StallRules:
    """The stall rules for a project's *stages*: each has ``id``, ``name``, ``is_complete``."""
    raw = project_config.get("reliability")
    settings = raw if isinstance(raw, dict) else {}
    thresholds = settings.get("stage_minutes")
    thresholds = thresholds if isinstance(thresholds, dict) else {}
    stall_minutes = settings.get("stall_minutes", DEFAULT_STALL_MINUTES)
    default = positive_minutes(stall_minutes, DEFAULT_STALL_MINUTES)
    return StallRules(
        enabled=settings.get("enabled") is not False,
        watched={
            stage.id: stage.name
            for stage in stages
            if not stage.is_complete and thresholds.get(stage.id) not in (0, False)
        },
        thresholds=thresholds,
        default_minutes=default,
    )


def _label_value(labels: Sequence[Mapping[str, Any]], key: str) -> object:
    return next((label.get("value") for label in labels if label.get("key") == key), None)


def assignee_role(labels: Sequence[Mapping[str, Any]]) -> str:
    """The role id a ticket's assignee names, or empty for a person, a legacy name or none."""
    return assigned_identity(_label_value(labels, "assignee")) or ""


def assignee_person(labels: Sequence[Mapping[str, Any]]) -> str:
    """The email of a person assignee, or empty for a role, a legacy name or none."""
    return assigned_person(_label_value(labels, "assignee")) or ""


def agent_label(labels: Sequence[Mapping[str, Any]]) -> str:
    """The recorded agent of a handed-off ticket; empty when no agent is recorded."""
    value = _label_value(labels, "agent")
    return value if isinstance(value, str) else ""


def _asked_or_waiting(labels: Sequence[Mapping[str, Any]]) -> bool:
    return any(label.get("key") in (WAITING_LABEL, NEEDS_HUMAN_LABEL) for label in labels)


def without_holds(labels: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """*labels* without ``waiting`` or ``needs-human``, which never hide a merged linked PR."""
    return [
        label for label in labels if label.get("key") not in (WAITING_LABEL, NEEDS_HUMAN_LABEL)
    ]


def needs_link(
    labels: Sequence[Mapping[str, Any]], stage_id: str, watched: Mapping[str, str]
) -> bool:
    """A person's unlabelled ticket that qualifies only with a linked agent session."""
    return (
        stage_id in watched
        and bool(assignee_person(labels))
        and not agent_label(labels)
        and not _asked_or_waiting(labels)
    )


def stall_watched(
    labels: Sequence[Mapping[str, Any]],
    stage_id: str,
    watched: Mapping[str, str],
    roles: Mapping[str, str],
    *,
    linked: bool,
    prose_wait_ok: bool = False,
) -> bool:
    """Whether a reminder can name this ticket if it goes quiet.

    :param watched: The stages a reminder watches, by id.
    :param roles: The project's role names by id.
    :param linked: Whether the ticket has at least one linked session.
    :param prose_wait_ok: Allow a role's initial-stage wait with no parsed timestamp.
    """
    if (
        stage_id not in watched
        or held_for_go(labels)
        or any(label.get("key") in (NEEDS_HUMAN_LABEL, HANDED_OFF_LABEL) for label in labels)
    ):
        return False
    if any(label.get("key") == WAITING_LABEL for label in labels):
        return prose_wait_ok and assignee_role(labels) in roles
    handled = bool(assignee_person(labels)) and bool(agent_label(labels))
    if assignee_role(labels) in roles or handled:
        return True
    return needs_link(labels, stage_id, watched) and linked


def held_for_go(labels: Sequence[Mapping[str, Any]]) -> bool:
    """Whether the person who asked said not to start this ticket until they say go."""
    return any(
        label.get("key") == WAITING_LABEL and str(label.get("value", "")).strip() == WAIT_FOR_GO
        for label in labels
    )


#: The failure watch's Stuck flag, and the roll-up naming the sub-task or hand-off it came from.
_STUCK_LABEL = "stuck"
_STUCK_VIA_LABEL = "stuck-via"


def closing_labels(
    labels: Sequence[Mapping[str, Any]], *, asks: bool = False, keeps_wait: bool = False
) -> list[dict[str, Any]]:
    """*labels* for a ticket moving into an end stage: a closed ticket waits on nothing and
    is stuck on nothing.

    The watches that end waits and Stuck flags read only open tickets, so one kept here would
    never end. The watch's own flag is written only on a ticket with no open question, and
    the ``needs-human`` beside it is that flag's question, so it goes too, unless the closing
    edit *asks* one itself. A roll-up asks nothing, so a question beside one is someone
    else's and stays. A wait the closing edit sets itself is one it *keeps_wait*.
    """
    keys = {label.get("key") for label in labels}
    dropped = {_STUCK_LABEL, _STUCK_VIA_LABEL}
    if not keeps_wait:
        dropped.add(WAITING_LABEL)
    if _STUCK_LABEL in keys and _STUCK_VIA_LABEL not in keys and not asks:
        dropped.add(NEEDS_HUMAN_LABEL)
    return [dict(label) for label in labels if label.get("key") not in dropped]


def wait_ticket_number(value: str) -> int | None:
    """The ticket number a wait on another ticket names, or ``None`` for any other wait."""
    match = _WAIT_ON_TICKET.fullmatch(value.strip())
    return int(match.group(1)) if match else None


@dataclass(frozen=True)
class BranchWait:
    """A wait for a GitHub branch's head to move past *sha*, a commit prefix in lower case."""

    owner: str
    repo: str
    branch: str
    sha: str

    @property
    def key(self) -> tuple[str, str, str]:
        return (self.owner.lower(), self.repo.lower(), self.branch)

    def is_head(self, head: str) -> bool:
        """Whether *head*, a full commit id, is still the commit the wait was set on."""
        return head.lower().startswith(self.sha)


def wait_branch(value: str) -> BranchWait | None:
    """The branch a wait on a branch's head names, or ``None`` for any other wait."""
    match = _WAIT_ON_BRANCH.fullmatch(value.strip())
    if match is None:
        return None
    owner, repo, branch, sha = match.groups()
    if not owner.strip(".") or not repo.strip("."):
        # "." and ".." would walk the API path off the repo.
        return None
    return BranchWait(owner, repo, branch, sha.lower())


@dataclass(frozen=True)
class DeployWait:
    """A wait for the app to run a build that includes *sha*, a merge in *owner*/*repo*.

    *pull_request* is the number of the pull request that merged it, when known; people
    read the wait by that number, which the ticket lists, rather than by the commit.
    """

    owner: str
    repo: str
    sha: str
    pull_request: int | None = None

    @property
    def value(self) -> str:
        """The ``waiting`` label's text: the merge the board scan checks, then its PR."""
        merge = f"on a deployed check of {self.owner}/{self.repo}@{self.sha}"
        return merge if self.pull_request is None else f"{merge} (#{self.pull_request})"

    @property
    def merge(self) -> str:
        """The merge as an agent reads it, ``owner/repo@sha``."""
        return f"{self.owner}/{self.repo}@{self.sha}"

    @property
    def shown(self) -> str:
        """The merge as a person reads it: its pull request, else its short commit."""
        return f"#{self.pull_request}" if self.pull_request is not None else self.sha


def wait_deploy(value: str) -> DeployWait | None:
    """The merge a wait on the app's deploy names, or ``None`` for any other wait."""
    match = _WAIT_ON_DEPLOY.fullmatch(value.strip())
    if match is None:
        return None
    owner, repo, sha, number = match.groups()
    if not owner.strip(".") or not repo.strip("."):
        return None
    return DeployWait(owner, repo, sha.lower(), int(number) if number else None)


def check_wait_value(value: str) -> str:
    """*value* as a ``waiting`` label stores it, or ``ValueError`` naming the accepted forms.

    A wait that no watch can end, such as free text, is refused rather than stored.
    """
    text = value.strip()
    if (
        text in ("question", "budget", WAIT_FOR_GO)
        or wait_ticket_number(text) is not None
        or wait_branch(text) is not None
        or wait_deploy(text) is not None
    ):
        return text
    if _HAND_OFF_WAIT.fullmatch(text):
        return text
    when, _, _note = text.partition(" ")
    try:
        parsed = datetime.fromisoformat(when)
    except ValueError:
        parsed = None
    if parsed is not None and parsed.tzinfo is not None:
        return text
    raise ValueError(
        "A waiting label must say what it waits on. Use one of: " + "; ".join(WAIT_FORMS) + "."
    )


def parse_wait(labels: Sequence[Mapping[str, Any]]) -> tuple[str, float, str] | None:
    """Read a waiting timestamp with an explicit timezone and its optional note."""
    for label in labels:
        if label["key"] != "waiting":
            continue
        raw = label.get("value", "")
        when, _, note = raw.strip().partition(" ")
        try:
            parsed = datetime.fromisoformat(when)
            # Never guess the setter's timezone; retain ambiguous waits for correction.
            if parsed.tzinfo is not None:
                return raw, parsed.timestamp(), note.strip()
        except (ValueError, OverflowError):
            pass
    return None


def untimed_wait_watched(
    labels: Sequence[Mapping[str, Any]],
    stage_id: str,
    first_stage_id: str,
    watched: Mapping[str, str],
    roles: Mapping[str, str],
) -> bool:
    """A role's wait past the first stage that no ISO time can time.

    Such a wait is judged from the ticket's last genuine activity, like an idle card: its
    first reminder comes once the stage's stall time has passed.
    """
    return (
        stage_id != first_stage_id
        and stage_id in watched
        and assignee_role(labels) in roles
        and any(label.get("key") == WAITING_LABEL for label in labels)
        and parse_wait(labels) is None
        and not held_for_go(labels)
        and not any(label.get("key") == NEEDS_HUMAN_LABEL for label in labels)
    )


def genuine_activity(events: Iterable[Any]) -> Any | None:
    """The newest event a person or an agent session caused; reminders don't count."""
    ordered = sorted(events, key=lambda event: event.position, reverse=True)
    return next((event for event in ordered if not system_event(event)), None)
