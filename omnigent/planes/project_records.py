"""Project-plane record types, ids and settings readers for code outside the plane.

Everything here is a value, a type or a pure function of one, except
:func:`stored_file_view`, which only reads. Writes to project records still go
through the Factory runtime or another narrow call in this package.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from omnigent.errors import OmnigentError
from omnigent.factory.identity_store import (
    BACK_OFFICE_IDENTITY_UUID,
    BACK_OFFICE_NAME,
    LEAD_IDENTITY_UUID,
    ProjectIdentity,
    identity_key,
    retired_identities,
)
from omnigent.factory.project_settings import (
    PROJECT_MANDATE_MAX_BYTES,
    factory_enabled,
    factory_settings,
    validate_mandate,
)
from omnigent.factory.ticket_store import (
    FILTER_NULL,
    NOTIFICATION_PENDING,
    NOTIFICATION_SKIPPED,
    EventActor,
    PendingNotification,
    Ticket,
    TicketChange,
    TicketEvent,
    TicketRef,
    parent_on_another_project,
)

if TYPE_CHECKING:
    from omnigent.factory.runtime import FactoryRuntime

__all__ = [
    "BACK_OFFICE_IDENTITY_UUID",
    "BACK_OFFICE_NAME",
    "FILTER_NULL",
    "LEAD_IDENTITY_UUID",
    "NOTIFICATION_PENDING",
    "NOTIFICATION_SKIPPED",
    "PROJECT_MANDATE_MAX_BYTES",
    "EventActor",
    "PendingNotification",
    "ProjectIdentity",
    "Ticket",
    "TicketChange",
    "TicketEvent",
    "TicketRef",
    "factory_enabled",
    "factory_settings",
    "identity_key",
    "parent_on_another_project",
    "retired_identities",
    "stored_file_view",
    "validate_mandate",
]


def stored_file_view(
    factory: FactoryRuntime, project_id: str, file_id: str
) -> dict[str, Any] | None:
    """The public view of *project_id*'s file *file_id*, or ``None`` when it can't be read."""
    from omnigent.factory import files

    try:
        stored = files._scoped_file(factory, project_id, file_id)
    except OmnigentError:
        return None
    return files.file_view(project_id, stored)
