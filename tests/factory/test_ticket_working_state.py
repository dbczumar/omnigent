"""A ticket worker's checkpoint and memory paths resolve to its own ticket, and only there."""

from __future__ import annotations

import pytest

from omnigent.factory.beta.memory import working_state_path
from omnigent.factory.beta.store import BetaStoreError
from omnigent.factory.beta.tools import _ticket_memory_path
from omnigent.factory.ticket_workers import TICKET_WORKER_LABEL_KEY, worker_ticket_id


@pytest.mark.parametrize(
    ("labels", "expected"),
    [(None, None), ({}, None), ({TICKET_WORKER_LABEL_KEY: "t1"}, "t1")],
    ids=["no-labels", "long-lived", "ticket-worker"],
)
def test_worker_ticket_id_is_the_label_value_for_ticket_workers_only(
    labels: dict[str, str] | None, expected: str | None
) -> None:
    """Only a session carrying the ticket-worker label counts as a worker."""
    assert worker_ticket_id(labels) == expected


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        # The role's checkpoint, and the ticket's own entries, resolve to the ticket's entry.
        ("/identities/R/working-state", "/identities/R/tickets/T/working-state"),
        ("/identities/R/tickets/T/notes", "/identities/R/tickets/T/notes"),
        # Other tickets' entries are refused, whichever role's folder they sit in.
        ("/identities/R/tickets/U/working-state", BetaStoreError),
        ("/identities/R/tickets", BetaStoreError),
        ("/identities/S/tickets/U/working-state", BetaStoreError),
        # Everything else is left as it was.
        ("/identities/R/notes", "/identities/R/notes"),
        ("/project/notes", "/project/notes"),
    ],
)
def test_ticket_worker_memory_path_stays_on_its_ticket(path: str, expected: object) -> None:
    """A ticket worker's role checkpoint and own entries stay on its ticket; others are refused."""
    if isinstance(expected, type):
        with pytest.raises(expected):
            _ticket_memory_path(path, "R", "T")
    else:
        assert _ticket_memory_path(path, "R", "T") == expected


def test_working_state_path_is_per_ticket_for_workers_and_per_role_otherwise() -> None:
    """A worker's checkpoint path names its ticket; a long-lived session's names only the role."""
    assert working_state_path("R") == "/identities/R/working-state"
    assert working_state_path("R", "T") == "/identities/R/tickets/T/working-state"
