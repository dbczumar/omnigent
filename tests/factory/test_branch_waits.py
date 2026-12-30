"""A wait on a GitHub branch's head ends when any merge moves that branch past it."""

from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime

import httpx
import pytest

from omnigent.db.db_models import DEFAULT_WORKSPACE_ID, workspace_scope
from omnigent.factory import tickets
from omnigent.factory.board_scan import (
    ACTIVE_BOARDS_PER_TICK,
    CATCH_UP_BOARDS_PER_TICK,
    SCAN_LEASE,
)
from omnigent.factory.stall import WAITING_LABEL, check_wait_value, wait_branch
from omnigent.factory.ticket_store import NOTIFICATION_QUEUED
from omnigent.server import github_pr_status
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.factory import test_board_scan
from tests.factory.test_board_scan import _owner_account, _reminders, _ticket, _worker
from tests.factory.test_notifications import OWNER

# The board scan's fixtures, shared by name.
scan_board = test_board_scan.scan_board
github = test_board_scan.github

OLD = "7d5c73dcd4" + "0" * 30
NEW = "1a2b3c4d5e" + "f" * 30
#: A head the branch had before OLD, which a lagging read can still return.
EARLIER = "420add4763" + "e" * 30


class _Branches:
    """GitHub's branch and repository reads, with one head per branch and a failure switch."""

    def __init__(self) -> None:
        self.heads: dict[str, str | None] = {"omni-agents": OLD}
        self.failing: int | None = None
        self.reads: Counter[str] = Counter()
        # The branch's commits, oldest first; any other commit is on another line.
        self.history = [EARLIER, OLD, NEW]
        self.compare_failing: int | None = None
        self.compares: Counter[tuple[str, str]] = Counter()

    def _place(self, commit: str) -> int | None:
        return next(
            (at for at, sha in enumerate(self.history) if sha.startswith(commit.lower())), None
        )

    def _compare(self, base: str, head: str) -> httpx.Response:
        self.compares[(base, head)] += 1
        if self.compare_failing is not None:
            return httpx.Response(self.compare_failing, json={"message": "unavailable"})
        since, now = self._place(base), self._place(head)
        if since is None:
            return httpx.Response(404, json={"message": "Not Found"})
        if now is None:
            status = "diverged"
        else:
            status = "ahead" if now > since else "behind" if now < since else "identical"
        return httpx.Response(200, json={"status": status})

    def __call__(self, request: httpx.Request) -> httpx.Response:
        parts = request.url.path.strip("/").split("/")
        if len(parts) == 3:  # repos/<owner>/<repo>
            return httpx.Response(200, json={"full_name": f"{parts[1]}/{parts[2]}"})
        if parts[3] == "compare":
            # Past the first page, so the changed files never come back.
            assert request.url.params.get("page") == "2"
            base, head = parts[4].split("...")
            return self._compare(base, head)
        branch = httpx.URL(request.url).path.split("/branches/", 1)[1]
        self.reads[branch] += 1
        if self.failing is not None:
            return httpx.Response(self.failing, json={"message": "unavailable"})
        head = self.heads.get(branch)
        if head is None:
            return httpx.Response(404, json={"message": "Branch not found"})
        return httpx.Response(200, json={"name": branch, "commit": {"sha": head}})


def _scanner(board, clock, fake: _Branches):
    worker = _worker(board, clock)
    worker._board_scan._github_transport = httpx.MockTransport(fake)
    worker._board_scan._github_credential = _owner_account
    return worker


def _waiting(board, project, role, value: str):
    ticket = _ticket(board, project, role)
    tickets.update_ticket(
        board.factory,
        board.agent(project, role.active_session_id),
        ticket["id"],
        add_labels=[{"key": WAITING_LABEL, "value": value}],
    )
    for event in board.factory.tickets.list_events(project.id, ticket["id"]).items:
        board.factory.tickets.set_notification_state(event, NOTIFICATION_QUEUED)
    return ticket


def _wait_of(board, project, ticket) -> str | None:
    stored = board.factory.tickets.get_ticket(project.id, ticket["id"])
    assert stored is not None
    return next((x["value"] for x in stored.labels if x["key"] == WAITING_LABEL), None)


def _texts(board, project, ticket) -> list[str]:
    return [
        str(event.payload.get("text"))
        for event in board.factory.tickets.list_events(project.id, ticket["id"]).items
    ]


@pytest.mark.parametrize(
    "value",
    [
        "on dbczumar/omnigent@omni-agents past 7d5c73d",
        "on owner/repo@feature/nested past " + "A" * 40,
    ],
)
def test_a_wait_on_a_branch_is_stored(value: str) -> None:
    assert check_wait_value(value) == value
    wait = wait_branch(value)
    assert wait is not None and wait.sha == wait.sha.lower()


@pytest.mark.parametrize(
    "value",
    [
        "on owner/repo@main",
        "on owner/repo@main past 7d5c7",
        "on owner/repo@main past " + "a" * 41,
        "on owner/repo@main past nothex1",
        "on repo@main past 7d5c73d",
        "on ../..@main past 7d5c73d",
        "on owner/.@main past 7d5c73d",
    ],
)
def test_a_branch_wait_without_a_commit_is_refused(value: str) -> None:
    with pytest.raises(ValueError) as refused:
        check_wait_value(value)
    assert "on owner/repo@branch past" in str(refused.value)


def test_the_head_matches_the_waits_commit_by_prefix() -> None:
    wait = wait_branch("on o/r@main past 7D5C73D")
    assert wait is not None
    assert wait.is_head(OLD) and wait.is_head(OLD.upper())
    assert not wait.is_head(NEW)


@pytest.mark.asyncio
async def test_a_merge_on_the_branch_ends_the_wait_and_wakes_the_worker(scan_board, github):
    board, clock = scan_board
    project = board.project()
    role = board.role(project, "Engineer")
    fake = _Branches()
    worker = _scanner(board, clock, fake)
    value = "on dbczumar/omnigent@omni-agents past 7d5c73d"
    first, second = (_waiting(board, project, role, value) for _ in range(2))
    board.sent.turns.clear()

    # The head is still the commit the worker saw: nothing ends, and nobody is woken.
    clock.now += 61
    await worker._board_scan.maybe_scan(leased=False)
    await worker.run_pass()
    assert _wait_of(board, project, first) == value
    assert _wait_of(board, project, second) == value
    assert fake.reads["omni-agents"] == 1  # Both waits share one read.
    assert not board.sent.turns

    # Another PR's merge moves the branch: both waits end, and their worker hears at once.
    fake.heads["omni-agents"] = NEW
    clock.now += 61
    await worker._board_scan.maybe_scan(leased=False)
    await worker.run_pass()
    assert fake.reads["omni-agents"] == 2
    for ticket in (first, second):
        assert _wait_of(board, project, ticket) is None
        moved = f"No longer waiting: dbczumar/omnigent@omni-agents moved to {NEW[:12]}"
        assert moved in _texts(board, project, ticket)
    assert any(
        "no longer waiting" in turn.text.lower()
        for turn in board.sent.turns
        if turn.session_id == role.active_session_id
    )


@pytest.mark.asyncio
async def test_boards_behind_many_chat_projects_end_their_waits_in_one_tick(scan_board, github):
    board, clock = scan_board
    # Projects without a board sort first, as most of a deployment's projects do.
    chats = SqlAlchemyProjectStore(board.db_uri)
    for index in range(50):
        chats.create(f"{index + 1:08x}" + "0" * 24, f"Chat {index}", "owner@example.com")
    boards = [board.project(prefix * 32) for prefix in ("e", "f")]
    fake = _Branches()
    worker = _scanner(board, clock, fake)
    value = "on dbczumar/omnigent@omni-agents past 7d5c73d"
    waiting = [
        (project, _waiting(board, project, board.role(project, "Engineer"), value))
        for project in boards
    ]

    assert board.factory.tickets.scan_project_keys(None) == [(0, p.id) for p in boards]
    fake.heads["omni-agents"] = NEW
    clock.now += 61
    await worker._board_scan.maybe_scan(leased=False)
    # Neither board waits behind the chats, or behind the other board.
    for project, ticket in waiting:
        assert _wait_of(board, project, ticket) is None


@pytest.mark.asyncio
async def test_a_lease_handoff_resumes_the_rotation_to_a_waiting_board(scan_board, github):
    # Two servers share the scan lease. A handoff must resume the rotation where the last
    # holder stopped, or a board behind a dozen others never has its wait checked.
    board, clock = scan_board
    off = [board.project(f"{index:x}" * 32) for index in range(1, 7)]
    active = [board.project(f"{index:x}" * 32) for index in range(7, 12)]
    behind = board.project("c" * 32)
    for project in off:
        _ticket(board, project, board.role(project, "Engineer"))
        board.factory.settings.update(project.id, actor_user_id=OWNER, changes={"enabled": False})
    for project in active:
        _ticket(board, project, board.role(project, "Engineer"))
    value = "on dbczumar/omnigent@omni-agents past 7d5c73d"
    ticket = _waiting(board, behind, board.role(behind, "Engineer"), value)
    assert all(project.id < behind.id for project in off + active)  # Twelfth in the rotation.
    fake = _Branches()
    fake.heads["omni-agents"] = NEW
    servers = [_scanner(board, clock, fake), _scanner(board, clock, fake)]
    for server in servers:
        # Past the startup catch-up, which would reach every board in its first tick.
        server._board_scan._catch_up.done = True

    ended_at = None
    for tick in range(3):
        server = servers[tick % 2]._board_scan
        clock.now += 61
        await server.maybe_scan(leased=True)
        # The lease moves to the other server for the next tick.
        with workspace_scope(DEFAULT_WORKSPACE_ID):
            board.factory.beta.release_lease(SCAN_LEASE, server._holder)
        if ended_at is None and _wait_of(board, behind, ticket) is None:
            ended_at = tick
    assert ended_at == 1


@pytest.mark.asyncio
async def test_a_failed_rotation_save_still_moves_the_rotation_on(scan_board, github, monkeypatch):
    # A server that keeps the lease but can't save its rotation must not rescan the same boards.
    board, clock = scan_board
    for index in range(1, 6):
        project = board.project(f"{index:x}" * 32)
        _ticket(board, project, board.role(project, "Engineer"))
    behind = board.project("6" * 32)
    value = "on dbczumar/omnigent@omni-agents past 7d5c73d"
    ticket = _waiting(board, behind, board.role(behind, "Engineer"), value)
    fake = _Branches()
    fake.heads["omni-agents"] = NEW
    server = _scanner(board, clock, fake)._board_scan

    def refused(*args, **kwargs):
        raise RuntimeError("write failed")

    monkeypatch.setattr(board.factory.beta, "checkpoint_lease", refused)
    for _ in range(2):
        clock.now += 61
        await server.maybe_scan(leased=True)
    assert _wait_of(board, behind, ticket) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [500, 403, 401])
async def test_a_failed_branch_read_keeps_the_wait(scan_board, github, status):
    board, clock = scan_board
    project = board.project()
    role = board.role(project, "Engineer")
    fake = _Branches()
    fake.failing = status
    worker = _scanner(board, clock, fake)
    value = "on dbczumar/omnigent@omni-agents past 7d5c73d"
    ticket = _waiting(board, project, role, value)
    board.sent.turns.clear()

    for _ in range(2):
        clock.now += 61
        await worker._board_scan.maybe_scan(leased=False)
    await worker.run_pass()
    assert _wait_of(board, project, ticket) == value
    assert not any(text.startswith("No longer waiting") for text in _texts(board, project, ticket))
    assert not board.sent.turns
    # A failed read isn't reused: the next tick reads again.
    assert fake.reads["omni-agents"] >= 2


@pytest.mark.asyncio
async def test_a_deleted_branch_ends_the_wait_saying_so(scan_board, github):
    board, clock = scan_board
    project = board.project()
    role = board.role(project, "Engineer")
    fake = _Branches()
    worker = _scanner(board, clock, fake)
    ticket = _waiting(board, project, role, "on dbczumar/omnigent@gone past 7d5c73d")

    clock.now += 61
    await worker._board_scan.maybe_scan(leased=False)
    assert _wait_of(board, project, ticket) is None
    assert "No longer waiting: dbczumar/omnigent@gone was deleted" in _texts(
        board, project, ticket
    )


@pytest.mark.asyncio
async def test_branch_heads_tells_a_deleted_branch_from_an_unreadable_one(github):
    def transport(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/repos/hidden/repo") or "/repos/hidden/" in path:
            return httpx.Response(404, json={"message": "Not Found"})
        if path.endswith("/branches/main"):
            return httpx.Response(200, json={"commit": {"sha": NEW}})
        if "/branches/" in path:
            return httpx.Response(404, json={"message": "Branch not found"})
        return httpx.Response(200, json={})

    heads = await github_pr_status.branch_heads(
        [("o", "r", "main"), ("o", "r", "gone"), ("hidden", "repo", "main")],
        scope="account:owner",
        token="owner-token",
        transport=httpx.MockTransport(transport),
    )
    assert heads == {
        ("o", "r", "main"): NEW,
        ("o", "r", "gone"): github_pr_status.BRANCH_DELETED,
        ("hidden", "repo", "main"): None,
    }


async def _public(_user_id: str | None) -> tuple[str, str | None]:
    return github_pr_status.PUBLIC_SCOPE, None


@pytest.mark.asyncio
async def test_a_reused_read_older_than_the_wait_never_ends_it(scan_board, github):
    board, clock = scan_board
    project = board.project()
    role = board.role(project, "Engineer")
    fake = _Branches()
    worker = _scanner(board, clock, fake)
    # Public reads are reused across ticks, so an earlier tick's head can predate a new wait.
    worker._board_scan._github_credential = _public
    _waiting(board, project, role, "on dbczumar/omnigent@omni-agents past 7d5c73d")
    clock.now += 61
    await worker._board_scan.maybe_scan(leased=False)
    assert fake.reads["omni-agents"] == 1

    # The branch moves; a worker sees the new head broken and waits past it.
    fake.heads["omni-agents"] = NEW
    value = "on dbczumar/omnigent@omni-agents past 1a2b3c4"
    later = _waiting(board, project, role, value)
    clock.now += 61
    await worker._board_scan.maybe_scan(leased=False)
    # The cached old head would end the new wait; the fresh read shows it still holds.
    assert _wait_of(board, project, later) == value
    assert fake.reads["omni-agents"] == 2


def _boards_ahead(board, count: int) -> None:
    """*count* active boards that sort ahead of ``"c" * 32``, so the rotation reaches it late."""
    for index in range(count):
        project = board.project(f"{index:02x}" + "a" * 30)
        _ticket(board, project, board.role(project, "Engineer"))


@pytest.mark.asyncio
async def test_a_wait_met_when_set_ends_on_the_next_tick(scan_board, github):
    # The branch already passed the commit when the wait was set. Its board is third in line
    # for the rotation, but the wait ends on the next tick, within a minute.
    board, clock = scan_board
    _boards_ahead(board, 8)
    behind = board.project("c" * 32)
    fake = _Branches()
    fake.heads["omni-agents"] = NEW
    server = _scanner(board, clock, fake)._board_scan
    value = "on dbczumar/omnigent@omni-agents past 7d5c73d"
    ticket = _waiting(board, behind, board.role(behind, "Engineer"), value)

    clock.now += 61
    await server.maybe_scan(leased=True)
    assert _wait_of(board, behind, ticket) is None


@pytest.mark.asyncio
async def test_a_push_ends_a_wait_on_the_next_tick(scan_board, github):
    board, clock = scan_board
    _boards_ahead(board, 8)
    behind = board.project("c" * 32)
    fake = _Branches()
    server = _scanner(board, clock, fake)._board_scan
    value = "on dbczumar/omnigent@omni-agents past 7d5c73d"
    ticket = _waiting(board, behind, board.role(behind, "Engineer"), value)

    clock.now += 61
    await server.maybe_scan(leased=True)
    assert _wait_of(board, behind, ticket) == value
    # A merge lands. The rotation hasn't reached the board yet, but its wait ends.
    fake.heads["omni-agents"] = NEW
    clock.now += 61
    await server.maybe_scan(leased=True)
    assert _wait_of(board, behind, ticket) is None


@pytest.mark.asyncio
async def test_a_server_without_the_lease_still_ends_the_waits_it_knows(scan_board, github):
    board, clock = scan_board
    holder, other = (_scanner(board, clock, _Branches()) for _ in range(2))
    clock.now += 61
    await holder._board_scan.maybe_scan(leased=True)  # Takes the lease and keeps it.
    project = board.project("c" * 32)
    fake = _Branches()
    fake.heads["omni-agents"] = NEW
    other._board_scan._github_transport = httpx.MockTransport(fake)
    value = "on dbczumar/omnigent@omni-agents past 7d5c73d"
    ticket = _waiting(board, project, board.role(project, "Engineer"), value)

    await other._board_scan.maybe_scan(leased=True)
    assert _wait_of(board, project, ticket) is None
    with workspace_scope(DEFAULT_WORKSPACE_ID):  # The holder kept the lease throughout.
        assert board.factory.beta.acquire_lease(SCAN_LEASE, other._board_scan._holder, 120) is None


@pytest.mark.asyncio
async def test_a_wait_on_a_board_with_its_factory_off_still_ends(scan_board, github):
    board, clock = scan_board
    project = board.project()
    value = "on dbczumar/omnigent@omni-agents past 7d5c73d"
    ticket = _waiting(board, project, board.role(project, "Engineer"), value)
    board.factory.settings.update(project.id, actor_user_id=OWNER, changes={"enabled": False})
    fake = _Branches()
    fake.heads["omni-agents"] = NEW
    server = _scanner(board, clock, fake)._board_scan

    clock.now += 61
    await server.maybe_scan(leased=True)
    assert _wait_of(board, project, ticket) is None
    assert f"No longer waiting: dbczumar/omnigent@omni-agents moved to {NEW[:12]}" in _texts(
        board, project, ticket
    )


@pytest.mark.asyncio
async def test_a_stale_read_of_an_older_head_never_ends_the_wait(scan_board, github):
    board, clock = scan_board
    project = board.project()
    fake = _Branches()
    # A lagging read still returns the head the branch had before the wait's commit.
    fake.heads["omni-agents"] = EARLIER
    server = _scanner(board, clock, fake)._board_scan
    value = "on dbczumar/omnigent@omni-agents past 7d5c73d"
    ticket = _waiting(board, project, board.role(project, "Engineer"), value)

    clock.now += 61
    await server.maybe_scan(leased=True)
    assert _wait_of(board, project, ticket) == value
    assert not any("No longer waiting" in text for text in _texts(board, project, ticket))

    # The read catches up to a merge past the wait's commit: the wait ends then.
    fake.heads["omni-agents"] = NEW
    clock.now += 61
    await server.maybe_scan(leased=True)
    assert _wait_of(board, project, ticket) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("value", "case"),
    [
        # A force-push drops the wait's commit, so no later head would descend from it.
        ("on dbczumar/omnigent@omni-agents past 7d5c73d", "rewritten"),
        # GitHub doesn't know the commit, say one the worker never pushed.
        ("on dbczumar/omnigent@omni-agents past 0badc0de", "unknown commit"),
    ],
)
async def test_a_head_no_later_head_could_pass_ends_the_wait(scan_board, github, value, case):
    board, clock = scan_board
    project = board.project()
    fake = _Branches()
    fake.heads["omni-agents"] = "9" * 40 if case == "rewritten" else NEW
    server = _scanner(board, clock, fake)._board_scan
    ticket = _waiting(board, project, board.role(project, "Engineer"), value)

    clock.now += 61
    await server.maybe_scan(leased=True)
    assert _wait_of(board, project, ticket) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [403, 500])
async def test_a_failed_compare_keeps_the_wait_and_reads_it_again(scan_board, github, status):
    board, clock = scan_board
    project = board.project()
    fake = _Branches()
    fake.heads["omni-agents"] = NEW
    fake.compare_failing = status
    server = _scanner(board, clock, fake)._board_scan
    value = "on dbczumar/omnigent@omni-agents past 7d5c73d"
    ticket = _waiting(board, project, board.role(project, "Engineer"), value)

    clock.now += 61
    await server.maybe_scan(leased=True)
    assert _wait_of(board, project, ticket) == value
    failed = fake.compares[("7d5c73d", NEW)]
    assert failed

    # A failed compare isn't kept: the next tick asks again.
    fake.compare_failing = None
    clock.now += 61
    await server.maybe_scan(leased=True)
    assert _wait_of(board, project, ticket) is None
    assert fake.compares[("7d5c73d", NEW)] > failed


@pytest.mark.asyncio
async def test_a_pair_of_commits_is_compared_once(scan_board, github):
    board, clock = scan_board
    project = board.project()
    fake = _Branches()
    fake.heads["omni-agents"] = EARLIER
    server = _scanner(board, clock, fake)._board_scan
    value = "on dbczumar/omnigent@omni-agents past 7d5c73d"
    role = board.role(project, "Engineer")
    for _ in range(2):
        _waiting(board, project, role, value)

    for _ in range(3):
        clock.now += 61
        await server.maybe_scan(leased=True)
    assert fake.compares[("7d5c73d", EARLIER)] == 1


@pytest.mark.asyncio
async def test_a_branch_wait_set_before_a_restart_ends_within_two_ticks(scan_board, github):
    # Set through the server before a deploy, so the new one never noted it. Its board is
    # thirteenth in the rotation, several ticks away at the normal rate.
    board, clock = scan_board
    _boards_ahead(board, 12)
    behind = board.project("c" * 32)
    value = "on dbczumar/omnigent@omni-agents past 7d5c73d"
    ticket = _waiting(board, behind, board.role(behind, "Engineer"), value)
    fake = _Branches()
    fake.heads["omni-agents"] = NEW
    restarted = _scanner(board, clock, fake)._board_scan

    for _ in range(2):
        clock.now += 61
        await restarted.maybe_scan(leased=True)
    assert _wait_of(board, behind, ticket) is None


@pytest.mark.asyncio
async def test_a_timed_wait_set_before_a_restart_wakes_on_time(scan_board, github):
    board, clock = scan_board
    _boards_ahead(board, 12)
    behind = board.project("c" * 32)
    role = board.role(behind, "Engineer")
    ticket = _ticket(board, behind, role)
    until = datetime.fromtimestamp(clock() + 90, UTC).isoformat() + " Re-check the tip"
    tickets.update_ticket(
        board.factory,
        board.agent(behind, role.active_session_id),
        ticket["id"],
        add_labels=[{"key": WAITING_LABEL, "value": until}],
    )
    restarted = _scanner(board, clock, _Branches())._board_scan

    clock.now += 61
    await restarted.maybe_scan(leased=True)
    assert _reminders(board, behind, ticket) == []
    # Due now. The first tick's catch-up read the board, so the due pass wakes it.
    clock.now += 61
    await restarted.maybe_scan(leased=True)
    assert len(_reminders(board, behind, ticket)) == 1


@pytest.mark.asyncio
async def test_the_catch_up_rate_ends_after_one_round(scan_board, github):
    board, clock = scan_board
    _boards_ahead(board, 40)
    server = _scanner(board, clock, _Branches())._board_scan

    active = []
    for _ in range(5):
        clock.now += 61
        await server.maybe_scan(leased=True)
        active.append(server._tick_counts["active"])
    # Round once at the catch-up rate, then back to the normal one.
    assert active == [CATCH_UP_BOARDS_PER_TICK] * 2 + [8] + [ACTIVE_BOARDS_PER_TICK] * 2


@pytest.mark.asyncio
async def test_a_round_ended_by_another_lease_holder_ends_the_catch_up(scan_board, github):
    # Two servers restarted together hand the lease back and forth, so each sees the rotation
    # reach the end on the other's tick.
    board, clock = scan_board
    _boards_ahead(board, 40)
    servers = [_scanner(board, clock, _Branches())._board_scan for _ in range(2)]

    active = []
    for tick in range(6):
        server = servers[tick % 2]
        clock.now += 61
        await server.maybe_scan(leased=True)
        with workspace_scope(DEFAULT_WORKSPACE_ID):
            board.factory.beta.release_lease(SCAN_LEASE, server._holder)
        active.append(server._tick_counts["active"])
    assert active[4:] == [ACTIVE_BOARDS_PER_TICK] * 2
