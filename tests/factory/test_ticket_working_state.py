"""A ticket worker's memory reaches its own ticket and /project, and nothing else."""

from __future__ import annotations

import pytest

from omnigent.factory.beta.memory import working_state_path
from omnigent.factory.beta.tools import _ticket_folder, _ticket_memory_path, _ticket_reachable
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
        # The bare checkpoint shortcut resolves to the ticket's own checkpoint.
        ("working-state", "/identities/R/tickets/T/working-state"),
        ("/working-state", "/identities/R/tickets/T/working-state"),
        # The role's own area, named in full or by a relative path, is the ticket's folder.
        ("/identities/R/working-state", "/identities/R/tickets/T/working-state"),
        ("/identities/R/notes", "/identities/R/tickets/T/notes"),
        ("notes", "/identities/R/tickets/T/notes"),
        ("/elsewhere/note", "/identities/R/tickets/T/elsewhere/note"),
        ("tickets/T/notes", "/identities/R/tickets/T/notes"),
        # Another ticket's folder and other roles stay put, and are then checked for reach.
        ("/identities/R/tickets/U/working-state", "/identities/R/tickets/U/working-state"),
        ("/identities/S/notes", "/identities/S/notes"),
        ("/project/notes", "/project/notes"),
    ],
)
def test_ticket_worker_checkpoint_shortcut_resolves_to_its_ticket(
    path: str, expected: str
) -> None:
    """A worker's own-area paths move to its ticket; reach is checked separately."""
    assert _ticket_memory_path(path, "R", "T") == expected


@pytest.mark.parametrize(
    ("path", "visible"),
    [
        ("/project/notes", True),
        ("/identities/R/tickets/T", True),
        ("/identities/R/tickets/T/working-state", True),
        ("/identities/R/working-state", False),
        ("/identities/R/tickets/U/working-state", False),
        ("/identities/R/Tickets/T/working-state", False),
        ("/identities/R/TICKETS/T/notes", False),
        ("/identities/S/tickets/T/notes", False),
        ("/identities/R/notes", False),
        ("/", False),
    ],
)
def test_ticket_worker_sees_only_project_and_its_own_ticket(path: str, visible: bool) -> None:
    """The allow-list is exact: every other /identities path is hidden from the worker."""
    assert _ticket_reachable(path, "R", "T") is visible


def test_ticket_worker_without_a_role_sees_only_project() -> None:
    """With no resolvable role there is no ticket area to reach, so only /project remains."""
    assert _ticket_reachable("/project/notes", None, "T") is True
    assert _ticket_reachable("/identities/R/tickets/T/notes", None, "T") is False


@pytest.mark.parametrize(
    ("path", "is_folder"),
    [
        ("/identities/R/tickets/T", True),
        ("/identities/R/TICKETS/T/notes", True),
        ("/identities/R/notes", False),
        ("/project/tickets/notes", False),
    ],
)
def test_ticket_folder_matches_the_folder_in_any_case(path: str, is_folder: bool) -> None:
    """Helpers without a ticket are denied any role's tickets folder, whatever its case."""
    assert _ticket_folder(path) is is_folder


def test_working_state_path_is_per_ticket_for_workers_and_per_role_otherwise() -> None:
    """A worker's checkpoint path names its ticket; a long-lived session's names only the role."""
    assert working_state_path("R") == "/identities/R/working-state"
    assert working_state_path("R", "T") == "/identities/R/tickets/T/working-state"
