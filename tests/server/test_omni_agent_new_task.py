"""A task filed from the Tasks page's New task opens in the agent's chat and gets picked up.

Runs through the real server app. The person creates an agent, files a task on it the way
the Tasks page does, and the task must be what an agent's own task is: the chat about it
opens, and the agent's back office starts a session on it.
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any

import pytest

from omnigent.factory.assignees import identity_assignee
from omnigent.factory.identity_store import BACK_OFFICE_IDENTITY_UUID
from omnigent.factory.instructions import FactoryInstructionsProvider
from omnigent.factory.ticket_store import SqlAlchemyProjectTicketStore
from omnigent.factory.ticket_workers import TicketWorkers, open_ticket_worker
from omnigent.factory.tools import FactoryTools
from omnigent.omni_agents.back_office import BACK_OFFICE_SETUP_FAILED
from omnigent.omni_agents.tools import OmniTaskTools
from omnigent.server.routes import omni_agents as omni_agents_routes
from omnigent.server.session_instructions import register_session_instructions_provider
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    HEADERS,
    client_for,  # noqa: F401
)
from tests.server.test_factory_ticket_workers import _settled, _Turns
from tests.server.test_omni_agent_back_office import _stop
from tests.server.test_omni_failure_watch import _say

pytestmark = pytest.mark.asyncio

BOB = {"X-Forwarded-Email": "bob@example.com"}


async def _created_agent(client: Any) -> dict[str, Any]:
    created = await client.post("/v1/omni-agents", headers=HEADERS, json={"name": "Research"})
    assert created.status_code == 200, created.text
    return created.json()


async def test_a_task_filed_from_new_task_opens_in_the_agent_chat_and_is_picked_up(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    app = client._transport.app
    factory = app.state.factory
    stops = [
        register_session_instructions_provider(FactoryInstructionsProvider(factory)),
        factory.register_tool_provider(FactoryTools(factory)),
        factory.register_tool_provider(OmniTaskTools(factory)),
    ]
    turns = _Turns()
    app.state.turn_delivery = turns
    workers = TicketWorkers(app, factory)
    workers.start()
    stops.append(workers.stop)
    try:
        agent = await _created_agent(client)
        agent_id = agent["id"]
        # The agent's sessions run on managed sandboxes, so the back office can start here
        # without a connected host.
        projects = SqlAlchemyProjectStore(db_uri)
        project = projects.get(agent["project_id"], user_id=ALICE)
        assert project is not None
        projects.update(
            agent["project_id"], config={**project.config, "host_type": "managed"}, user_id=ALICE
        )

        # New task, as the Tasks page files it for an agent.
        filed = await client.post(
            f"/v1/omni-agents/{agent_id}/tasks",
            headers=HEADERS,
            json={
                "title": "Summarize the release notes",
                "description": "Last two minor versions.",
                "target_date": "2027-01-08",
                "priority": "none",
            },
        )
        assert filed.status_code == 200, filed.text
        ticket = filed.json()
        ticket_id = ticket["id"]
        assert ticket["number"] is not None

        # The task is a real agent task: it's labeled as one and assigned to the back office.
        stored = SqlAlchemyProjectTicketStore(db_uri).get_ticket(agent["project_id"], ticket_id)
        assert stored is not None
        labels = {label["key"]: label["value"] for label in stored.labels}
        assert "omni-task" in labels
        assert labels["assignee"] == identity_assignee(BACK_OFFICE_IDENTITY_UUID)
        assert labels["target-date"] == "2027-01-08"

        # The chat about the task opens for the person who filed it, and not for anyone else.
        chat_url = f"/v1/omni-agents/{agent_id}/tasks/{ticket_id}/chat"
        opened = await client.get(chat_url, headers=HEADERS)
        assert opened.status_code == 200, opened.text
        assert opened.json()["ticket_id"] == ticket_id
        assert opened.json()["conversation_id"] is None
        assert (await client.get(chat_url, headers=BOB)).status_code == 404

        # The agent picks it up: its back office starts a session on the task.
        await _settled(workers)
        project = factory.project(agent["project_id"])
        back_office = open_ticket_worker(factory, project, ticket_id, BACK_OFFICE_IDENTITY_UUID)
        assert back_office is not None
        assert any(
            session_id == back_office.id and f"T-{ticket['number']}" in text
            for session_id, text in turns.sent
        )
    finally:
        await _stop(stops)


async def test_new_task_refuses_a_blank_title_and_someone_without_the_agent(
    client_for: Any,  # noqa: F811
) -> None:
    client = client_for("factory")
    agent_id = (await _created_agent(client))["id"]
    url = f"/v1/omni-agents/{agent_id}/tasks"

    blank = await client.post(url, headers=HEADERS, json={"title": "   "})
    assert blank.status_code == 422, blank.text
    # An agent that isn't the caller's, and isn't shared with them, isn't found.
    stranger = await client.post(url, headers=BOB, json={"title": "Sneak one in"})
    assert stranger.status_code == 404, stranger.text


async def test_new_task_refuses_a_target_date_that_isnt_a_day(
    client_for: Any,  # noqa: F811
) -> None:
    client = client_for("factory")
    agent_id = (await _created_agent(client))["id"]
    bad = await client.post(
        f"/v1/omni-agents/{agent_id}/tasks",
        headers=HEADERS,
        json={"title": "Ship it", "target_date": "tomorrow"},
    )
    assert bad.status_code == 422, bad.text


async def test_new_task_says_why_when_the_agent_has_no_back_office(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Stands in for a back office that couldn't be set up (retired, or its creation
    # failed), which a fresh test agent can't reach on its own.
    monkeypatch.setattr(omni_agents_routes, "ensure_back_office", lambda *_: False)
    client = client_for("factory")
    agent = await _created_agent(client)
    filed = await client.post(
        f"/v1/omni-agents/{agent['id']}/tasks", headers=HEADERS, json={"title": "Ship it"}
    )
    assert filed.status_code == 200, filed.text
    ticket = filed.json()
    back_office = identity_assignee(BACK_OFFICE_IDENTITY_UUID)
    assert not any(label.get("value") == back_office for label in ticket["labels"])
    events = (
        SqlAlchemyProjectTicketStore(db_uri).list_events(agent["project_id"], ticket["id"]).items
    )
    assert any(
        event.kind == "comment" and event.payload.get("text") == BACK_OFFICE_SETUP_FAILED
        for event in events
    )


def _fake_owner_host(app: Any, monkeypatch: pytest.MonkeyPatch) -> str:
    """The owner's connected host, answering an agent folder's checks and a git worktree."""
    from omnigent.host.frames import (
        HostCreateDirFrame,
        HostCreateWorktreeFrame,
        HostListWorktreesFrame,
        HostStatFrame,
        decode_host_frame,
    )
    from tests.server.routes.test_factory_identity_sessions import _online_host

    host = _online_host(app, monkeypatch)
    answer = app.state.host_registry.send_text

    def answer_agent_folder(connection: Any, payload: Any) -> None:
        frame = decode_host_frame(payload)
        if isinstance(frame, HostStatFrame):
            connection.pending_stats[frame.request_id].set_result(
                {
                    "status": "ok",
                    "exists": True,
                    "type": "directory",
                    "canonical_path": frame.path.replace("~", "/home/alice", 1),
                }
            )
        elif isinstance(frame, HostCreateDirFrame):
            connection.pending_create_dirs[frame.request_id].set_result(
                {"status": "ok", "path": frame.path, "error": None}
            )
        elif isinstance(frame, HostListWorktreesFrame):
            connection.pending_list_worktrees[frame.request_id].set_result(
                {
                    "status": "ok",
                    "worktrees": [{"path": frame.repo_path, "branch": "main", "is_main": True}],
                }
            )
        elif isinstance(frame, HostCreateWorktreeFrame):
            connection.pending_create_worktrees[frame.request_id].set_result(
                {
                    "status": "ok",
                    "worktree_path": f"{frame.repo_path}/.worktrees/{frame.branch_name}",
                    "branch": frame.branch_name,
                }
            )
        else:
            answer(connection, payload)

    monkeypatch.setattr(app.state.host_registry, "send_text", answer_agent_folder)
    return host


class _NewRoleBoard:
    """An agent's board on the owner's connected host, where the back office has added a
    role and is about to file a sub-task for it, as a back office session does."""

    def __init__(self, app: Any, workers: TicketWorkers, monkeypatch: pytest.MonkeyPatch):
        from omnigent.factory import identity_sessions

        self.app = app
        self.factory = app.state.factory
        self.workers = workers
        #: Whether a ticket worker's start fails, as a host dropping it does.
        self.fail_starts = False
        self.failed: list[str] = []
        #: Set to make a ticket worker's start wait until it's set, as a slow worktree does.
        self.hang: asyncio.Event | None = None
        real_start = identity_sessions.start_identity_session

        async def start(*args: Any, **kwargs: Any) -> Any:
            ticket = kwargs.get("ticket")
            if self.hang is not None and ticket is not None:
                await self.hang.wait()
            if self.fail_starts and ticket is not None:
                self.failed.append(ticket.ticket_id)
                raise RuntimeError("the host dropped the start")
            return await real_start(*args, **kwargs)

        monkeypatch.setattr(identity_sessions, "start_identity_session", start)

    async def set_up(self, client: Any, db_uri: str) -> None:
        from tests.server.routes.test_factory_identity_sessions import NATIVE_AGENT_ID

        agent = await _created_agent(client)
        self.project_id = agent["project_id"]
        # A board that names its default agent, so a new role gets its own copy.
        projects = SqlAlchemyProjectStore(db_uri)
        stored = projects.get(self.project_id, user_id=ALICE)
        assert stored is not None
        projects.update(
            self.project_id, config={**stored.config, "agent_id": NATIVE_AGENT_ID}, user_id=ALICE
        )
        filed = await client.post(
            f"/v1/omni-agents/{agent['id']}/tasks", headers=HEADERS, json={"title": "Ship it"}
        )
        assert filed.status_code == 200, filed.text
        self.task_id = filed.json()["id"]
        await _settled(self.workers)
        project = self.factory.project(self.project_id)
        self.office = open_ticket_worker(
            self.factory, project, self.task_id, BACK_OFFICE_IDENTITY_UUID
        )
        assert self.office is not None and self.office.host_id == self.host
        self.tools = FactoryTools(self.factory)
        self.role_id = await self.add_role("Release notes writer")

    async def add_role(self, name: str) -> str:
        role = await self.tools.call(
            self.office, "identity_create", {"name": name, "instructions": f"Be the {name}."}, None
        )
        assert not role.get("isError"), role
        return json.loads(role["result"]["output"])["id"]

    async def file_sub_task(
        self, assignee: str = "Release notes writer", *labels: dict[str, str]
    ) -> str:
        child = await self.tools.call(
            self.office,
            "ticket_create",
            {
                "title": "Write the release notes",
                "parent_ticket_id": self.task_id,
                "labels": [
                    {"key": "assignee", "value": assignee},
                    {"key": "task-source", "value": "chat"},
                    *labels,
                ],
            },
            None,
        )
        assert not child.get("isError"), child
        return json.loads(child["result"]["output"])["id"]

    def worker(self, ticket_id: str) -> Any:
        project = self.factory.project(self.project_id)
        return open_ticket_worker(self.factory, project, ticket_id, self.role_id)

    def stuck(self, ticket_id: str) -> str | None:
        ticket = self.factory.tickets.get_ticket(self.project_id, ticket_id)
        assert ticket is not None
        return next((lab["value"] for lab in ticket.labels if lab["key"] == "stuck"), None)

    def lines(self, ticket_id: str) -> list[str]:
        events = self.factory.tickets.list_events(self.project_id, ticket_id, limit=100).items
        return [text for event in events if isinstance(text := event.payload.get("text"), str)]


@pytest.fixture
async def new_role_board(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> Any:
    client = client_for("factory")
    app = client._transport.app
    factory = app.state.factory
    stops = [
        register_session_instructions_provider(FactoryInstructionsProvider(factory)),
        factory.register_tool_provider(FactoryTools(factory)),
        factory.register_tool_provider(OmniTaskTools(factory)),
    ]
    app.state.turn_delivery = _Turns()
    host = _fake_owner_host(app, monkeypatch)
    workers = TicketWorkers(app, factory)
    workers.start()
    stops.append(workers.stop)
    board = _NewRoleBoard(app, workers, monkeypatch)
    board.host = host
    try:
        await board.set_up(client, db_uri)
        yield board
    finally:
        await _stop(stops)


class _Retries:
    """The watch's background starts, as the server wires them, counted."""

    def __init__(self, workers: TicketWorkers) -> None:
        self.workers = workers
        self.began: list[str] = []

    def __call__(self, project_id: str, ticket_id: str) -> bool:
        began = self.workers.retry_start(project_id, ticket_id)
        if began:
            self.began.append(ticket_id)
        return began


def _watch(board: _NewRoleBoard, db_uri: str, clock: list[float]) -> Any:
    """The board's failure watch, wired as the server wires it, on a clock the test moves."""
    from omnigent.omni_agents.failure_watch import FailureWatch
    from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore

    board.retries = _Retries(board.workers)
    return FailureWatch(
        board.factory,
        SqlAlchemyConversationStore(db_uri),
        board.app.state.turn_delivery,
        reconcile=board.workers.reconcile,
        replace_worker=board.workers.replace_worker,
        retry_start=board.retries,
        start_under_way_for=board.workers.start_under_way_for,
        start_role=board.workers.start_role,
        clock=lambda: clock[0],
    )


def _filed_at(board: _NewRoleBoard, ticket_id: str) -> float:
    filed = board.factory.tickets.get_ticket(board.project_id, ticket_id)
    assert filed is not None
    return float(filed.created_at)


_NOT_PICKED_UP = "Release notes writer hasn't picked it up after 4 min"


async def test_a_role_added_while_the_lead_runs_gets_a_worker_within_a_minute_of_its_ticket(
    new_role_board: _NewRoleBoard,
) -> None:
    """A guard on the write's own start, which passes without the failure watch's retry."""
    from omnigent.factory.identity_store import LEAD_IDENTITY_UUID

    board = new_role_board
    lead = board.factory.identities.get_identity(board.project_id, LEAD_IDENTITY_UUID)
    assert lead is not None and lead.active_session_id is not None
    began = time.monotonic()
    child_id = await board.file_sub_task()
    await _settled(board.workers)
    worker = board.worker(child_id)
    assert worker is not None, "no worker started for the back office's sub-task"
    assert worker.host_id == board.host
    assert time.monotonic() - began < 60


async def test_a_sub_task_whose_start_fails_is_flagged_within_five_minutes_and_started_again(
    new_role_board: _NewRoleBoard,
    db_uri: str,
) -> None:
    board = new_role_board
    board.fail_starts = True
    child_id = await board.file_sub_task()
    await _settled(board.workers)
    assert board.failed == [child_id] and board.worker(child_id) is None
    filed_at = _filed_at(board, child_id)
    clock = [filed_at]
    watch = _watch(board, db_uri, clock)

    # A pass a minute, landing anywhere in the minute: the flag is up within five.
    clock[0] += 59
    flagged_at = None
    while clock[0] <= filed_at + 300:
        await watch.check_once()
        await _settled(board.workers)
        if board.stuck(child_id) is not None:
            flagged_at = clock[0]
            break
        clock[0] += 60
    assert flagged_at is not None, "nothing said within five minutes of the ticket"
    assert board.stuck(child_id) == _NOT_PICKED_UP
    assert f"Flagged Stuck: {_NOT_PICKED_UP}." in board.lines(child_id)
    # Started again once the write's own start had a pass, then not until the stall window.
    assert board.retries.began == [child_id]
    assert len(board.failed) > 1

    # Once a start works, the next try starts the worker, and the pass after it begins lifts
    # the flag. The flag's own write was a try, so the next is a stall window after it.
    board.fail_starts = False
    clock[0] = flagged_at + 300
    await watch.check_once()
    await _settled(board.workers)
    assert board.retries.began == [child_id, child_id]
    worker = board.worker(child_id)
    assert worker is not None and worker.host_id == board.host
    _say(SqlAlchemyConversationStore(db_uri), worker.id, "assistant")
    clock[0] += 60
    await watch.check_once()
    assert board.stuck(child_id) is None
    assert "Work on it has started." in board.lines(child_id)


async def test_a_hung_start_on_a_free_lock_never_holds_up_the_pass_or_its_flag(
    new_role_board: _NewRoleBoard,
    db_uri: str,
) -> None:
    board = new_role_board
    board.fail_starts = True
    child_id = await board.file_sub_task()
    await _settled(board.workers)
    assert board.workers.start_under_way_for(board.project_id, child_id) is None
    # The next start waits on its host, as one creating a slow worktree does.
    board.hang = asyncio.Event()
    clock = [_filed_at(board, child_id) + 299]
    try:
        await asyncio.wait_for(_watch(board, db_uri, clock).check_once(), timeout=30)
        assert board.stuck(child_id) == _NOT_PICKED_UP
        # The flag's write left a start running in the background, and none other began.
        assert board.retries.began == []
        for _ in range(100):
            if board.workers.start_under_way_for(board.project_id, child_id) is not None:
                break
            await asyncio.sleep(0.01)
        assert board.workers.start_under_way_for(board.project_id, child_id) is not None
    finally:
        board.hang.set()
        board.hang = None
    await _settled(board.workers)


async def test_a_sub_task_whose_worker_never_began_is_flagged_and_given_its_turn_again(
    new_role_board: _NewRoleBoard,
    db_uri: str,
) -> None:
    """Its worker is on a host but its first turn never ran, and the back office restarts."""
    board = new_role_board
    child_id = await board.file_sub_task()
    await _settled(board.workers)
    worker = board.worker(child_id)
    assert worker is not None and worker.host_id == board.host
    turns: list[tuple[str, str]] = board.app.state.turn_delivery.sent
    first_turns = len([sent for sent, _ in turns if sent == worker.id])
    filed_at = _filed_at(board, child_id)
    clock = [filed_at + 56]
    watch = _watch(board, db_uri, clock)

    flagged_at = None
    while clock[0] <= filed_at + 300:
        await watch.check_once()
        await _settled(board.workers)
        if board.stuck(child_id) is not None:
            flagged_at = clock[0]
            break
        clock[0] += 60
    assert flagged_at is not None, "nothing said within five minutes of the ticket"
    assert board.stuck(child_id) == _NOT_PICKED_UP
    # The same worker, given a turn to begin, since starting it again would keep it idle.
    assert board.worker(child_id).id == worker.id
    kicks = [text for sent, text in turns if sent == worker.id][first_turns:]
    assert len(kicks) == 1 and "haven't begun it" in kicks[0], kicks
    assert "Its worker hadn't begun, so it was given its turn again." in board.lines(child_id)

    # Once it writes, the flag lifts.
    _say(SqlAlchemyConversationStore(db_uri), worker.id, "assistant")
    clock[0] += 60
    await watch.check_once()
    assert board.stuck(child_id) is None
    assert "Work on it has started." in board.lines(child_id)
    assert "The back office wasn't running, so it was started again." in board.lines(board.task_id)


async def test_a_sub_task_whose_worker_failed_before_it_began_is_left_to_its_restart(
    new_role_board: _NewRoleBoard,
    db_uri: str,
) -> None:
    board = new_role_board
    child_id = await board.file_sub_task()
    await _settled(board.workers)
    worker = board.worker(child_id)
    assert worker is not None
    SqlAlchemyConversationStore(db_uri).set_session_live_status(worker.id, "failed")
    turns: list[tuple[str, str]] = board.app.state.turn_delivery.sent
    before = len(turns)
    clock = [_filed_at(board, child_id) + 299]
    watch = _watch(board, db_uri, clock)
    await watch.check_once()
    await _settled(board.workers)
    # Not idle: a dead worker isn't given a turn it can't take, nor flagged as unstarted.
    assert not any("haven't begun it" in text for _, text in turns[before:])
    assert board.stuck(child_id) != _NOT_PICKED_UP


async def test_a_start_under_way_is_flagged_only_once_it_has_run_past_the_wait(
    new_role_board: _NewRoleBoard,
    db_uri: str,
) -> None:
    board = new_role_board
    board.fail_starts = True
    child_id = await board.file_sub_task()
    await _settled(board.workers)
    key = (board.project_id, child_id)
    # A start for the ticket holds its lock, as one waiting on a slow worktree does.
    lock = board.workers._locks.setdefault(key, asyncio.Lock())
    await lock.acquire()
    try:
        board.workers._began[key] = time.time()
        clock = [_filed_at(board, child_id) + 299]
        watch = _watch(board, db_uri, clock)
        await asyncio.wait_for(watch.check_once(), timeout=30)
        # Just begun, so it may yet work: no flag, and no second start beside it.
        assert board.stuck(child_id) is None
        assert board.retries.began == []
        assert board.workers.retry_start(board.project_id, child_id) is False

        board.workers._began[key] = time.time() - 300
        await asyncio.wait_for(watch.check_once(), timeout=30)
        assert board.stuck(child_id) == _NOT_PICKED_UP
        assert board.retries.began == []
    finally:
        board.workers._began.pop(key, None)
        lock.release()


async def test_a_reassigned_sub_task_is_timed_from_its_reassignment(
    new_role_board: _NewRoleBoard,
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnigent.factory import ticket_store

    board = new_role_board
    await board.add_role("Docs writer")
    board.fail_starts = True
    child_id = await board.file_sub_task("Docs writer")
    await _settled(board.workers)
    filed_at = _filed_at(board, child_id)
    # Ten minutes on, it goes to another role, whose start is just under way.
    monkeypatch.setattr(ticket_store, "now_epoch", lambda: int(filed_at) + 600)
    moved = await board.tools.call(
        board.office,
        "ticket_update",
        {
            "ticket_id": child_id,
            "add_labels": [{"key": "assignee", "value": "Release notes writer"}],
        },
        None,
    )
    assert not moved.get("isError"), moved
    await _settled(board.workers)
    clock = [filed_at + 600 + 120]
    watch = _watch(board, db_uri, clock)
    await watch.check_once()
    await _settled(board.workers)
    assert board.stuck(child_id) is None

    clock[0] = filed_at + 600 + 299
    await watch.check_once()
    assert board.stuck(child_id) == _NOT_PICKED_UP


async def test_a_sub_task_held_for_go_is_neither_flagged_nor_started(
    new_role_board: _NewRoleBoard,
    db_uri: str,
) -> None:
    from omnigent.factory.stall import WAIT_FOR_GO, WAITING_LABEL

    board = new_role_board
    child_id = await board.file_sub_task(
        "Release notes writer", {"key": WAITING_LABEL, "value": WAIT_FOR_GO}
    )
    await _settled(board.workers)
    clock = [_filed_at(board, child_id) + 900]
    watch = _watch(board, db_uri, clock)
    await watch.check_once()
    await _settled(board.workers)
    assert board.stuck(child_id) is None
    assert board.retries.began == []
    assert board.worker(child_id) is None


async def test_a_worker_with_no_host_is_flagged_and_its_no_host_reason_shown_over_it(
    new_role_board: _NewRoleBoard,
    db_uri: str,
) -> None:
    from omnigent.factory.ticket_workers import STRANDED_AFTER_SECONDS
    from omnigent.omni_agents.failure_watch import RESTART_COOLDOWN_S
    from omnigent.omni_agents.hand_offs import OWN_WORK_NO_HOST_REASON
    from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore

    board = new_role_board
    child_id = await board.file_sub_task()
    await _settled(board.workers)
    worker = board.worker(child_id)
    assert worker is not None
    # Its host binding is gone and it never got a runner, so it can't run.
    conversations = SqlAlchemyConversationStore(db_uri)
    conversations.clear_host_binding(worker.id)
    conversations.set_session_live_status(worker.id, "running")
    board.fail_starts = True
    clock = [_filed_at(board, child_id) + max(299, STRANDED_AFTER_SECONDS + 60)]
    watch = _watch(board, db_uri, clock)
    await watch.check_once()
    await _settled(board.workers)
    assert board.stuck(child_id) == _NOT_PICKED_UP

    # The flag doesn't stop the usual restarts of a worker that can't run.
    restarts = [line for line in board.lines(child_id) if line.startswith("Restarting")]
    clock[0] += RESTART_COOLDOWN_S + 60
    await watch.check_once()
    await _settled(board.workers)
    again = [line for line in board.lines(child_id) if line.startswith("Restarting")]
    assert len(again) > len(restarts), board.lines(child_id)

    # Placement finding no host says why, in place of the flag.
    project = board.factory.project(board.project_id)
    await board.workers._mark_unplaced(project, child_id, unplaced=True)
    assert board.stuck(child_id) == OWN_WORK_NO_HOST_REASON


@pytest.mark.parametrize("left", ["moved on", "given to another role", "held for a go"])
async def test_a_not_picked_up_flag_lifts_once_no_one_is_to_pick_it_up(
    new_role_board: _NewRoleBoard,
    db_uri: str,
    left: str,
) -> None:
    from omnigent.factory.project_settings import factory_settings
    from omnigent.factory.stages import project_stages
    from omnigent.factory.stall import WAIT_FOR_GO, WAITING_LABEL

    board = new_role_board
    board.fail_starts = True
    child_id = await board.file_sub_task()
    await _settled(board.workers)
    clock = [_filed_at(board, child_id) + 299]
    watch = _watch(board, db_uri, clock)
    await watch.check_once()
    await _settled(board.workers)
    assert board.stuck(child_id) == _NOT_PICKED_UP

    if left == "moved on":
        project = board.factory.project(board.project_id)
        stages = project_stages(factory_settings(project.config)).stages
        change: dict[str, Any] = {
            "stage_id": next(stage.id for stage in stages[1:] if not stage.is_complete)
        }
    elif left == "given to another role":
        back_office = identity_assignee(BACK_OFFICE_IDENTITY_UUID)
        change = {"add_labels": [{"key": "assignee", "value": back_office}]}
    else:
        change = {"add_labels": [{"key": WAITING_LABEL, "value": WAIT_FOR_GO}]}
    moved = await board.tools.call(
        board.office, "ticket_update", {"ticket_id": child_id, **change}, None
    )
    assert not moved.get("isError"), moved
    await _settled(board.workers)
    clock[0] += 60
    await watch.check_once()
    await _settled(board.workers)
    assert board.stuck(child_id) is None
