"""Guards the Tasks list's running worker and its step, read as the board's cards read them."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from omnigent.factory.ticket_card_status import session_step
from omnigent.server.auth import LEVEL_OWNER, LEVEL_READ
from tests.factory.test_ticket_journeys import FINAL
from tests.factory.test_ticket_journeys import board as board
from tests.server.conftest import _first_party_origin_on_asgi as _first_party_origin_on_asgi
from tests.server.conftest import mock_llm as mock_llm
from tests.server.conftest import runtime_init as runtime_init
from tests.server.routes.test_factory_routes import AS_ALICE, AS_BOB, _share
from tests.server.routes.test_factory_routes import server as server
from tests.server.test_project_access_provider import ALICE

pytestmark = pytest.mark.asyncio

RUNNER = "workers-runner"
TESTS = {"content": "Run the tests", "status": "in_progress", "activeForm": "Running the tests"}


async def _row(board: Any, ticket_id: str, user: Any = AS_ALICE) -> dict[str, Any]:
    listed = await board.client.get(
        "/v1/factory/tasks",
        params={"show": "all", "project": board.project, "done_days": 7},
        headers=user,
    )
    assert listed.status_code == 200, listed.text
    return next(row for row in listed.json()["data"] if row["id"] == ticket_id)


def _worker(board: Any, db_uri: str) -> tuple[Any, str]:
    from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
    from omnigent.stores.permission_store.sqlalchemy_store import SqlAlchemyPermissionStore
    from tests.server.test_project_access_provider import AGENT_ID, _seed_session

    _seed_session(db_uri, ALICE)
    sessions = SqlAlchemyConversationStore(db_uri)
    session = sessions.create_conversation(
        agent_id=AGENT_ID, project_id=board.project, runner_id=RUNNER, workspace="/"
    )
    SqlAlchemyPermissionStore(db_uri).grant(ALICE, session.id, LEVEL_OWNER)
    sessions.set_session_live_status(session.id, "idle")
    return sessions, session.id


async def test_a_task_shows_its_worker_running_and_the_step_it_reports(
    board: Any,
    db_uri: str,
) -> None:
    """Guards that a task row says a linked worker is running now, with the in-progress item
    of its own task list as the step, and clears both when the worker stops."""
    from omnigent.db.utils import now_epoch

    sessions, session_id = _worker(board, db_uri)
    ticket = await board.request("POST", title="Ship the login fix")
    await board.request("PUT", f"/{ticket['id']}/sessions/{session_id}")

    idle = await _row(board, ticket["id"])
    assert (idle["running"], idle["step"], idle["worker_session_ids"]) == (
        False,
        None,
        [session_id],
    )

    sessions.set_session_todos(
        session_id, [{"content": "Read the code", "status": "completed", "activeForm": ""}, TESTS]
    )
    sessions.set_session_live_status(session_id, "running")
    sessions.touch_runner_liveness([RUNNER], now_epoch())
    running = await _row(board, ticket["id"])
    assert (running["running"], running["step"]) == (True, "Running the tests")

    # Background work outliving the turn is still the worker running.
    sessions.set_session_live_status(session_id, "idle")
    sessions.set_background_work_running(session_id, True)
    assert (await _row(board, ticket["id"]))["running"] is True

    sessions.set_background_work_running(session_id, False)
    stopped = await _row(board, ticket["id"])
    assert (stopped["running"], stopped["step"]) == (False, None)


async def test_a_worker_the_viewer_cant_read_is_not_shown(
    board: Any,
    db_uri: str,
) -> None:
    """Guards that a board reader who can't open the worker learns nothing about it, as on
    the board's cards, until it's shared with them."""
    from omnigent.db.utils import now_epoch
    from omnigent.stores.permission_store.sqlalchemy_store import SqlAlchemyPermissionStore
    from tests.server.test_project_access_provider import BOB

    sessions, session_id = _worker(board, db_uri)
    _share(db_uri, board.project, LEVEL_READ)
    ticket = await board.request("POST", title="Private work")
    await board.request("PUT", f"/{ticket['id']}/sessions/{session_id}")
    sessions.set_session_todos(session_id, [TESTS])
    sessions.set_session_live_status(session_id, "running")
    sessions.touch_runner_liveness([RUNNER], now_epoch())

    board.app.state.factory_sharing_mode = _restricted()
    hidden = await _row(board, ticket["id"], AS_BOB)
    assert (hidden["running"], hidden["step"], hidden["worker_session_ids"]) == (False, None, [])

    SqlAlchemyPermissionStore(db_uri).grant(BOB, session_id, LEVEL_READ)
    shown = await _row(board, ticket["id"], AS_BOB)
    assert (shown["running"], shown["step"], shown["worker_session_ids"]) == (
        True,
        "Running the tests",
        [session_id],
    )


def _restricted() -> Any:
    from omnigent.server.auth import SharingMode

    return lambda: SharingMode.RESTRICTED_READ_ONLY


async def test_a_done_task_reads_no_worker(board: Any, db_uri: str) -> None:
    """Guards that a finished task isn't shown running, even while a linked session runs."""
    from omnigent.db.utils import now_epoch

    sessions, session_id = _worker(board, db_uri)
    ticket = await board.request("POST", title="Already shipped")
    await board.request("PUT", f"/{ticket['id']}/sessions/{session_id}")
    sessions.set_session_live_status(session_id, "running")
    sessions.touch_runner_liveness([RUNNER], now_epoch())
    assert (await _row(board, ticket["id"]))["running"] is True
    await board.request("PATCH", f"/{ticket['id']}", stage_id="done", comment=FINAL, final=True)

    done = await _row(board, ticket["id"])
    assert done["state"] == "done"
    assert (done["running"], done["step"], done["worker_session_ids"]) == (False, None, [])


async def test_the_worker_reads_stay_batched_as_the_list_grows(
    board: Any,
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Guards that the list reads its tasks' workers once per page of a board's tickets, not
    once per task."""
    sessions, _ = _worker(board, db_uri)
    from tests.server.test_project_access_provider import AGENT_ID

    for index in range(12):
        ticket = await board.request("POST", title=f"Task {index}")
        session = sessions.create_conversation(
            agent_id=AGENT_ID, project_id=board.project, runner_id=RUNNER, workspace="/"
        )
        await board.request("PUT", f"/{ticket['id']}/sessions/{session.id}")
    calls: list[str] = []
    tickets = board.factory.tickets
    links = tickets.card_session_ids
    links_across = tickets.card_session_ids_across
    reads = sessions.get_conversations.__func__

    def counted_links(project_id: str, ticket_ids: Any) -> Any:
        calls.append("links")
        return links(project_id, ticket_ids)

    def counted_links_across(keys: Any) -> Any:
        # The list reads every board's links in one batch; that is still one links read.
        calls.append("links")
        return links_across(keys)

    def counted_reads(store: Any, ids: Any, **kwargs: Any) -> Any:
        calls.append("sessions")
        return reads(store, ids, **kwargs)

    monkeypatch.setattr(tickets, "card_session_ids", counted_links)
    monkeypatch.setattr(tickets, "card_session_ids_across", counted_links_across)
    monkeypatch.setattr(type(board.factory.conversation_store), "get_conversations", counted_reads)
    listed = await board.client.get(
        "/v1/factory/tasks", params={"show": "all", "project": board.project}, headers=AS_ALICE
    )
    assert listed.status_code == 200, listed.text
    rows = listed.json()["data"]
    assert len(rows) == 12 and all(len(row["worker_session_ids"]) == 1 for row in rows)
    assert calls.count("links") == 1
    assert calls.count("sessions") == 1


async def test_the_list_reads_workers_only_for_the_rows_it_shows(
    board: Any,
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Guards that tasks the list's filters leave out cost no worker reads."""
    _, session_id = _worker(board, db_uri)
    ticket = await board.request("POST", title="Filtered out")
    await board.request("PUT", f"/{ticket['id']}/sessions/{session_id}")
    calls: list[str] = []
    tickets = board.factory.tickets
    links = tickets.card_session_ids

    def counted_links(project_id: str, ticket_ids: Any) -> Any:
        calls.append(project_id)
        return links(project_id, ticket_ids)

    monkeypatch.setattr(tickets, "card_session_ids", counted_links)
    listed = await board.client.get(
        "/v1/factory/tasks",
        params={"show": "all", "project": board.project, "category": "No such category"},
        headers=AS_ALICE,
    )
    assert listed.status_code == 200, listed.text
    assert listed.json()["data"] == []
    assert calls == []


@pytest.mark.parametrize(
    ("todos", "step"),
    [
        ([], None),
        ([{"content": "Plan", "status": "completed", "activeForm": "Planning"}], None),
        ([TESTS], "Running the tests"),
        ([{"content": "Deploy", "status": "in_progress", "activeForm": ""}], "Deploy"),
        (
            [
                {"content": "Lint", "status": "pending", "activeForm": "Linting"},
                {"content": "Build", "status": "in_progress", "activeForm": "Building"},
            ],
            "Building",
        ),
    ],
)
async def test_a_sessions_step_is_its_in_progress_item(
    todos: list[dict[str, str]], step: str | None
) -> None:
    assert session_step(SimpleNamespace(session_todos=todos)) == step
