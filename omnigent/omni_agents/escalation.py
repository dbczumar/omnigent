"""Who works a ticket on an Omni Agent's board, and who it escalates to.

On an agent's board a ticket is always assigned to an agent: by default the board's
Lead, which is the agent itself. People appear on tickets only as the person the
ticket escalates to when something needs a review or must be done by hand, stored in
the ``escalates-to`` label and defaulting to the project's owner. Each change of either
is an ordinary label edit, so the ticket's history records who made it.

A step only the ticket's requester can do, such as approving a pull request or signing
off as them, never runs on their identity: the worker hands it back to the requester
(``requested_by``) on the same ticket, so each ticket's view names them as ``hand_back_to``.

When the person a ticket escalates to loses access to the agent, the ticket keeps
naming them, so the board can say so, but escalations go to the owner until the owner,
a Manager or the Lead picks someone new. Ordinary Factory projects keep their own rules.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from omnigent.entities import Project
from omnigent.errors import ErrorCode, OmnigentError
from omnigent.factory.assignees import (
    ASSIGNEE_LABEL,
    assigned_identity,
    assigned_person,
    identity_assignee,
)
from omnigent.omni_agents import is_agent_config
from omnigent.planes.project_records import LEAD_IDENTITY_UUID
from omnigent.server.auth import LEVEL_MANAGE, LEVEL_READ

if TYPE_CHECKING:
    from omnigent.factory.access import FactoryCaller
    from omnigent.factory.runtime import FactoryRuntime

ESCALATES_TO_LABEL = "escalates-to"

PERSON_ASSIGNEE_REFUSED = (
    "Tickets here are assigned to an agent; name the person in escalates-to instead"
)
ASSIGNEE_REQUIRED = "Tickets here always have an agent assignee; assign another agent instead"


def applies(project: Project) -> bool:
    """Whether *project* follows these rules: an Omni Agent's board does."""
    return is_agent_config(project.config)


def _value(labels: Sequence[Mapping[str, Any]], key: str) -> str | None:
    return next((label.get("value") for label in labels if label.get("key") == key), None)


def with_defaults(project: Project, labels: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """*labels* for a new ticket, with the Lead as assignee and the owner to escalate to
    unless the filer named others."""
    filled = [dict(label) for label in labels]
    if not _value(filled, ASSIGNEE_LABEL):
        filled = [label for label in filled if label.get("key") != ASSIGNEE_LABEL]
        filled.append({"key": ASSIGNEE_LABEL, "value": identity_assignee(LEAD_IDENTITY_UUID)})
    if not _value(filled, ESCALATES_TO_LABEL) and project.user_id:
        filled = [label for label in filled if label.get("key") != ESCALATES_TO_LABEL]
        filled.append({"key": ESCALATES_TO_LABEL, "value": project.user_id})
    return filled


def _same_person(left: object, right: object) -> bool:
    return isinstance(left, str) and isinstance(right, str) and left.casefold() == right.casefold()


def check_filing(
    factory: FactoryRuntime, caller: FactoryCaller, labels: Sequence[Mapping[str, Any]]
) -> None:
    """Refuse a new ticket that names someone other than the owner to escalate to, unless
    the filer is the owner, a Manager or the agent's Lead.

    :raises OmnigentError: ``FORBIDDEN``.
    """
    named = _value(labels, ESCALATES_TO_LABEL)
    if named and not _same_person(named.strip(), caller.project.user_id):
        _require_picker(factory, caller)


def _require_picker(factory: FactoryRuntime, caller: FactoryCaller) -> None:
    if not may_pick_escalation(factory, caller):
        raise OmnigentError(
            "Only the owner, a Manager or the agent's Lead can change who a ticket escalates to",
            code=ErrorCode.FORBIDDEN,
        )


def check_stored_labels(
    factory: FactoryRuntime, project: Project, labels: Sequence[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    """*labels*, already in stored form, checked against the board's rules.

    :raises OmnigentError: ``INVALID_INPUT`` for a person assignee, or an escalation
        person who isn't the owner, isn't an email, or has no access to the agent.
    """
    checked = []
    for label in labels:
        value = label.get("value")
        if label.get("key") == ASSIGNEE_LABEL and assigned_identity(value) is None:
            raise OmnigentError(PERSON_ASSIGNEE_REFUSED, code=ErrorCode.INVALID_INPUT)
        if label.get("key") == ESCALATES_TO_LABEL:
            person = value.strip() if isinstance(value, str) else ""
            if _same_person(person, project.user_id):
                person = project.user_id or person
            else:
                if assigned_person(person) is None:
                    raise OmnigentError(
                        "escalates-to names a person by email", code=ErrorCode.INVALID_INPUT
                    )
                if not has_access(factory, project, person):
                    raise OmnigentError(
                        f"{person} has no access to this agent; share it with them first",
                        code=ErrorCode.INVALID_INPUT,
                    )
            label = {**label, "value": person}
        checked.append(dict(label))
    return checked


def check_edit(
    factory: FactoryRuntime,
    caller: FactoryCaller,
    added: Sequence[Mapping[str, Any]],
    removed: Sequence[str] | set[str],
) -> None:
    """Refuse an edit that leaves no agent assignee, or an escalation change by anyone
    but the owner, a Manager or the agent's Lead.

    :raises OmnigentError: ``INVALID_INPUT`` or ``FORBIDDEN``.
    """
    if ASSIGNEE_LABEL in removed:
        raise OmnigentError(ASSIGNEE_REQUIRED, code=ErrorCode.INVALID_INPUT)
    changes_escalation = ESCALATES_TO_LABEL in removed or any(
        label.get("key") == ESCALATES_TO_LABEL for label in added
    )
    if changes_escalation:
        _require_picker(factory, caller)


def may_pick_escalation(factory: FactoryRuntime, caller: FactoryCaller) -> bool:
    """Whether *caller* is the owner or a Manager in person, or the agent's Lead session."""
    session_id = caller.source_session_id
    if session_id is None:
        return caller.level_cap is None and caller.level >= LEVEL_MANAGE
    return factory.session_identity(session_id, caller.project.id) == LEAD_IDENTITY_UUID


def has_access(factory: FactoryRuntime, project: Project, person: str) -> bool:
    """Whether *person* can still read the agent's board."""
    level = factory.project_level(project, person)
    return level is not None and level >= LEVEL_READ


def _reaches(
    factory: FactoryRuntime, project: Project, person: str, known: dict[str, bool]
) -> bool:
    if person not in known:
        known[person] = _same_person(person, project.user_id) or has_access(
            factory, project, person
        )
    return known[person]


def requester_step_target(
    factory: FactoryRuntime,
    project: Project,
    requested_by: object,
    known: dict[str, bool] | None = None,
) -> str | None:
    """Who a step only the requester can do goes back to: the ticket's requester, when
    that's a person who can still see the board, else ``None`` and nobody can do it as
    them. Never their Omni, and never the person the ticket escalates to instead."""
    if not isinstance(requested_by, str) or assigned_person(requested_by.strip()) is None:
        return None
    person = requested_by.strip()
    return (
        person if _reaches(factory, project, person, known if known is not None else {}) else None
    )


def escalation_view(
    factory: FactoryRuntime,
    project: Project,
    labels: Sequence[Mapping[str, Any]],
    known: dict[str, bool] | None = None,
) -> dict[str, Any] | None:
    """Who a ticket escalates to: the named person, whether they still have access, and
    who escalations go to now, the owner when the named person lost access or none is
    named. *known* caches access answers across one page of tickets."""
    owner = project.user_id
    named = _value(labels, ESCALATES_TO_LABEL) or None
    if named is None:
        return {"person": None, "has_access": True, "escalates_to": owner}
    access = _reaches(factory, project, named, known if known is not None else {})
    return {"person": named, "has_access": access, "escalates_to": named if access else owner}


def labels_for_new_ticket(
    project: Project, labels: Sequence[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    """*labels* for a ticket filed outside the ticket writes, such as by an automation or
    another board's intake: on an agent's board, with its Lead and owner filled in."""
    return (
        with_defaults(project, labels) if applies(project) else [dict(label) for label in labels]
    )


def with_escalations(
    factory: FactoryRuntime, project: Project, views: Sequence[dict[str, Any]]
) -> None:
    """Add each ticket view's ``escalation`` and ``hand_back_to`` in place, on an agent's
    board only."""
    if not applies(project):
        return
    known: dict[str, bool] = {}
    for view in views:
        view["escalation"] = escalation_view(factory, project, view.get("labels", ()), known)
        view["hand_back_to"] = requester_step_target(
            factory, project, view.get("requested_by"), known
        )
