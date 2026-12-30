"""A wake whose first delivery fails retries on its own backoff, not the digest window.

Runs through the real server and runner. A worker finishes its ticket while the coordinator
has no active session, so the finish's wake to the coordinator fails at once. The coordinator
is bound again a few seconds later, and the retry must reach it within the backoff. Before the
fix, the failed wake waited for the router's ten-minute digest window.

The finish is timed early in a digest window, so the window closes at least 150 s after it.
A base run can then only pass by the window, which is past the test's deadline.

Needs a server with Factory on: run with ``OMNIGENT_FEATURES=factory``.
"""

from __future__ import annotations

import time
import uuid

import httpx
import pytest

from omnigent.factory.assignees import ASSIGNEE_LABEL, identity_assignee
from omnigent.factory.identity_store import LEAD_IDENTITY_UUID, SqlAlchemyProjectIdentityStore
from tests._helpers.session import bind_session_runner
from tests.e2e_ui.conftest import _server_state, configure_mock_llm
from tests.e2e_ui.projects.test_agent_board_finish_wake import (
    _FINISHED_REPLY,
    _call,
    _ticket_worker,
    _worker_role,
)
from tests.e2e_ui.projects.test_agent_board_wake_latency import (
    _agent_board,
    _bind_coordinator,
    _board_session,
    _texts,
)
from tests.e2e_ui.projects.test_agent_board_wake_latency import pytestmark as _needs_factory

pytestmark = _needs_factory

#: Past the first retry's 30 s backoff and the 5 s poll, and well under the digest window.
_RETRY_WITHIN_S = 120.0
_WINDOW_S = 600
#: An event written this early in its window leaves at least 150 s before the window closes.
_EARLIEST_OFFSET_S = 450


def _start_early_in_a_digest_window() -> None:
    offset = time.time() % _WINDOW_S
    if offset >= _EARLIEST_OFFSET_S:
        time.sleep(_WINDOW_S - offset)


@pytest.mark.timeout(480)
def test_a_wake_whose_first_delivery_failed_reaches_the_coordinator_within_its_backoff(
    live_server: str, mock_llm_server_url: str
) -> None:
    db_uri = str(_server_state["database_uri"])
    project_id = _agent_board(live_server, db_uri)
    coordinator = _board_session(live_server, project_id)
    _bind_coordinator(db_uri, project_id, coordinator)
    role_id = _worker_role(db_uri, project_id)
    token = uuid.uuid4().hex[:8]
    shipped = f"Shipped the upload retry {token}."
    # Several copies so a title-generation call matching the notice can't drain the queue.
    configure_mock_llm(mock_llm_server_url, [{"text": _FINISHED_REPLY}] * 3, match=shipped)

    ticket = _call(
        live_server,
        coordinator,
        "ticket_create",
        {
            "title": f"Add an upload retry {token}",
            "labels": [{"key": ASSIGNEE_LABEL, "value": identity_assignee(role_id)}],
        },
    )
    worker = _ticket_worker(db_uri, project_id, ticket["id"])
    bind_session_runner(httpx.patch, live_server, worker, str(_server_state["runner_id"]))

    _start_early_in_a_digest_window()
    # The Lead has no active session, so the finish's wake has no one to reach and fails.
    store = SqlAlchemyProjectIdentityStore(db_uri)
    assert store.release_active_session(project_id, LEAD_IDENTITY_UUID, coordinator)
    receipt = _call(
        live_server,
        worker,
        "ticket_update",
        {
            "ticket_id": ticket["id"],
            "stage_id": "done",
            "final": True,
            "comment": (
                f"{shipped} Uploads that fail now retry three times with backoff before "
                "showing an error, so short outages no longer lose work. One caveat: very "
                "large files still fail on the first timeout. The tests are in the linked "
                "pull request."
            ),
        },
    )
    assert receipt["stage_id"] == "done"
    time.sleep(3)
    _bind_coordinator(db_uri, project_id, coordinator)

    noticed_at = replied_at = None
    deadline = time.monotonic() + _RETRY_WITHIN_S
    while time.monotonic() < deadline:
        if noticed_at is None and any(
            shipped in text for text in _texts(live_server, coordinator, "user")
        ):
            noticed_at = time.monotonic()
        if noticed_at is not None and _FINISHED_REPLY in "".join(
            _texts(live_server, coordinator, "assistant")
        ):
            replied_at = time.monotonic()
            break
        time.sleep(0.2)

    assert noticed_at is not None, (
        f"the coordinator heard nothing of the finish within {_RETRY_WITHIN_S} s of rebinding"
    )
    assert replied_at is not None, (
        f"the coordinator's turn about the finish didn't run within {_RETRY_WITHIN_S} s"
    )
