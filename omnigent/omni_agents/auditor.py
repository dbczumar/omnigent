"""An Omni Agent's auditor: the back-office role that reviews the agent's own work.

Every agent gets one, with no setup. It keeps one long-lived session on the agent's
project, reviews the agent's recent work on a server-kept schedule and right after a
sign that something went wrong, and fixes what it finds through the agent's normal
paths. Like the rest of the back office it's internal: people never talk to it.

On a shared agent, each person's own chats are reviewed by that person's audit helper
instead: a role of its own, whose session runs as that person, so private text stays in
that person's scope.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from omnigent.factory.ticket_store import parse_id
from omnigent.planes.project_records import (
    AUDITOR_IDENTITY_UUID,
    factory_settings,
    identity_key,
)

if TYPE_CHECKING:
    from omnigent.factory.runtime import FactoryRuntime

#: Factory setting mapping each audit helper's identity id to the person it audits for.
AUDIT_HELPERS_SETTING = "audit_helpers"

# Fixed, so a helper's id is the same on every server and every call.
_AUDIT_HELPER_NAMESPACE = uuid.UUID("6f6d6e69-6175-4469-a874-68656c706572")

AuditCallerKind = Literal["auditor", "helper"]


@dataclass(frozen=True)
class AuditCaller:
    """Who is calling, when a session works as the auditor or as an audit helper.

    *person_id* is the person a helper audits for; ``None`` for the shared auditor.
    """

    kind: AuditCallerKind
    identity_id: str
    person_id: str | None = None


def audit_helper_identity_id(project_id: str, user_id: str) -> str:
    """The identity id of *user_id*'s audit helper on project *project_id*.

    A version-5 id, so it never equals a generated (version-4) id or a reserved
    (version-0) one.

    :raises ValueError: when *project_id* isn't an id.
    """
    project = parse_id(project_id)
    if project is None:
        raise ValueError(f"not a project id: {project_id!r}")
    return uuid.uuid5(_AUDIT_HELPER_NAMESPACE, f"{project}:{user_id}").hex


def audit_helpers(settings: Mapping[str, Any], project_id: str) -> dict[str, str]:
    """The audit helpers in project *project_id*'s Factory *settings*:
    ``{identity_id: user_id}``.

    An entry counts only when its id is the one derived for that person on this project,
    so no other role can be recorded as someone's helper and read as them.
    """
    helpers = settings.get(AUDIT_HELPERS_SETTING)
    if not isinstance(helpers, Mapping) or parse_id(project_id) is None:
        return {}
    return {
        key: user
        for raw, user in helpers.items()
        if isinstance(user, str)
        and user
        and (key := identity_key(raw)) is not None
        and key == audit_helper_identity_id(project_id, user)
    }


def audit_caller_for_identity(
    identity_id: str | None, settings: Mapping[str, Any], project_id: str
) -> AuditCaller | None:
    """The auditor or audit helper that *identity_id* is on project *project_id*, given
    its Factory *settings*."""
    key = identity_key(identity_id)
    if key is None:
        return None
    if key == AUDITOR_IDENTITY_UUID:
        return AuditCaller(kind="auditor", identity_id=key)
    person = audit_helpers(settings, project_id).get(key)
    if person is None:
        return None
    return AuditCaller(kind="helper", identity_id=key, person_id=person)


def audit_caller(factory: FactoryRuntime, session_id: str, project_id: str) -> AuditCaller | None:
    """Whether *session_id* works as project *project_id*'s auditor or an audit helper.

    ``None`` for any other session, including a closed one or one that's no longer the
    role's active session.
    """
    identity_id = factory.session_identity(session_id, project_id)
    if identity_id is None:
        return None
    project = factory.project(project_id)
    if project is None:
        return None
    return audit_caller_for_identity(identity_id, factory_settings(project.config), project_id)
