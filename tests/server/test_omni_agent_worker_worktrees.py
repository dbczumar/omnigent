"""Each worker on an Omni Agent's board starts in its own git worktree and branch.

Two tickets assigned to one role on one board start two sessions, each in a worktree of
its own on a branch made for its ticket, never the shared checkout. The host here runs
real git on a real repository, so the worktrees and branches are checked on disk. A
folder that isn't a git repository can't have worktrees, so its workers start there.
"""

from __future__ import annotations

import asyncio
import contextlib
import subprocess
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from omnigent.factory import tickets
from omnigent.factory.identity_store import SqlAlchemyProjectIdentityStore
from omnigent.factory.ticket_workers import TicketWorkers, open_ticket_worker
from omnigent.host.frames import (
    HOST_CAPABILITIES,
    HostCreateWorktreeFrame,
    HostHelloFrame,
    HostLaunchRunnerFrame,
    HostListWorktreesFrame,
    HostStatFrame,
    decode_host_frame,
)
from omnigent.host.git_worktree import WorktreeError, create_worktree, list_worktrees
from omnigent.stores.host_store import HostStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.server.routes.test_factory_identity_routes import _NoSocket
from tests.server.routes.test_factory_identity_sessions import (  # noqa: F401
    ALICE,
    client_for,
)
from tests.server.test_factory_ticket_workers import _board, _caller, _settled

pytestmark = pytest.mark.asyncio


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


def _repo(path: Path) -> Path:
    path.mkdir()
    _git(path, "init", "-q", "-b", "main")
    _git(
        path,
        "-c",
        "user.email=t@example.com",
        "-c",
        "user.name=t",
        "commit",
        "-q",
        "--allow-empty",
        "-m",
        "start",
    )
    return path


@contextlib.asynccontextmanager
async def _git_host(
    app: Any, db_uri: str, *, answer_lists: bool = True, name: str = "alice-host"
) -> AsyncIterator[str]:
    """A connected host of Alice's that runs real git for worktree listings and creates.

    Without *answer_lists* it never answers a listing, as a slow host doesn't.
    """
    host_id = uuid.uuid4().hex
    app.state.host_store = HostStore(db_uri)
    HostStore(db_uri).upsert_on_connect(host_id, name, ALICE)
    hello = HostHelloFrame(
        version="0.1.0-test",
        frame_protocol_version=1,
        name=name,
        capabilities=HOST_CAPABILITIES,
    )
    conn = app.state.host_registry.register(
        host_id=host_id, ws=_NoSocket(), hello=hello, owner=ALICE
    )

    def worktree_reply(frame: Any) -> tuple[Any, dict[str, Any]]:
        if isinstance(frame, HostListWorktreesFrame):
            try:
                found = list_worktrees(repo_path=frame.repo_path)
            except WorktreeError as exc:
                return conn.pending_list_worktrees, {"status": "failed", "error": exc.message}
            listed = [{"path": wt.path, "branch": wt.branch} for wt in found]
            return conn.pending_list_worktrees, {"status": "ok", "worktrees": listed}
        try:
            made = create_worktree(
                repo_path=frame.repo_path,
                branch_name=frame.branch_name,
                base_branch=frame.base_branch,
            )
        except WorktreeError as exc:
            return conn.pending_create_worktrees, {"status": "failed", "error": exc.message}
        return conn.pending_create_worktrees, {
            "status": "ok",
            "error": None,
            "worktree_path": made.worktree_path,
            "workspace": made.workspace,
            "branch": made.branch,
        }

    async def answer() -> None:
        while (queued := await conn.outbound_queue.get()) is not None:
            frame = decode_host_frame(queued.data)
            if isinstance(frame, HostStatFrame):
                pending, reply = conn.pending_stats, {"status": "ok", "exists": True}
                reply |= {"type": "directory", "canonical_path": frame.path, "error": None}
            elif isinstance(frame, HostListWorktreesFrame) and not answer_lists:
                continue
            elif isinstance(frame, (HostListWorktreesFrame, HostCreateWorktreeFrame)):
                pending, reply = await asyncio.to_thread(worktree_reply, frame)
            elif isinstance(frame, HostLaunchRunnerFrame):
                pending, reply = conn.pending_launches, {"status": "launched", "error": None}
            else:
                continue
            future = pending.pop(frame.request_id, None)
            if future is not None and not future.done():
                future.set_result(reply)

    task = asyncio.create_task(answer())
    try:
        yield host_id
    finally:
        conn.outbound_queue.put_nowait(None)
        with contextlib.suppress(Exception):
            await asyncio.wait_for(task, timeout=1.0)
        task.cancel()


async def _two_workers(
    client: Any, db_uri: str, workspace: Path, *, answer_lists: bool = True
) -> tuple[list[dict[str, Any]], list[Any], dict[str, str]]:
    """Two tickets assigned to one role on an agent's board, and their worker sessions."""
    app, project_id, role_id, turns = await _board(client, db_uri, agent=True)
    factory = app.state.factory
    async with _git_host(app, db_uri, answer_lists=answer_lists) as host_id:
        SqlAlchemyProjectIdentityStore(db_uri).update_identity(
            project_id,
            role_id,
            actor_user_id=ALICE,
            session_overrides={"host_id": host_id, "workspace": str(workspace)},
        )
        workers = TicketWorkers(app, factory)
        workers.start()
        try:
            assigned = [{"key": "assignee", "value": role_id}]
            filed = [
                tickets.create_ticket(
                    factory, _caller(app, project_id), title=title, labels=assigned
                )
                for title in ("Fix the login form", "Fix the signup form")
            ]
            await _settled(workers)
        finally:
            await workers.stop()
    project = factory.project(project_id)
    sessions = [open_ticket_worker(factory, project, ticket["id"], role_id) for ticket in filed]
    assert all(session is not None for session in sessions), filed
    return filed, sessions, dict(turns.sent)


async def test_two_workers_on_one_board_each_get_their_own_worktree_and_branch(
    client_for: Any,  # noqa: F811
    db_uri: str,
    tmp_path: Path,
) -> None:
    repo = _repo(tmp_path / "repo")
    filed, sessions, kickoffs = await _two_workers(client_for("factory"), db_uri, repo)

    branches = [session.git_branch for session in sessions]
    workspaces = [session.workspace for session in sessions]
    assert len(set(branches)) == 2 and len(set(workspaces)) == 2
    for ticket, session in zip(filed, sessions, strict=True):
        assert session.git_branch.startswith(f"omni/t-{ticket['number']}-")
        # A real worktree of the repository, apart from its main checkout, on that branch.
        worktree = Path(session.workspace)
        assert worktree.is_dir() and worktree.resolve() != repo.resolve()
        assert _git(worktree, "rev-parse", "--abbrev-ref", "HEAD") == session.git_branch
        # Its first message names the branch, so it knows where to commit.
        assert f"branch `{session.git_branch}`" in kickoffs[session.id]
    listed = {wt.branch: Path(wt.path) for wt in list_worktrees(repo_path=str(repo))}
    assert set(branches) <= set(listed)
    # The shared checkout stays on its own branch.
    assert _git(repo, "rev-parse", "--abbrev-ref", "HEAD") == "main"


async def test_workers_in_a_folder_that_isnt_a_git_repo_start_there_and_say_so(
    client_for: Any,  # noqa: F811
    db_uri: str,
    tmp_path: Path,
) -> None:
    folder = tmp_path / "notes"
    folder.mkdir()
    client = client_for("factory")
    filed, sessions, kickoffs = await _two_workers(client, db_uri, folder)

    factory = client._transport.app.state.factory
    assert len({session.id for session in sessions}) == 2
    for ticket, session in zip(filed, sessions, strict=True):
        assert session.git_branch is None
        assert session.workspace == str(folder)
        # It's told it has no worktree of its own, and not to commit in the shared folder.
        assert "You have no git worktree of your own" in kickoffs[session.id]
        assert "Don't commit, rebase or switch branches here" in kickoffs[session.id]
        # Its ticket says so once, in the worker's own name, for the person to read.
        events = factory.tickets.list_events(ticket["project_id"], ticket["id"]).items
        notes = [
            event
            for event in events
            if event.kind == "comment" and "no git worktree" in event.payload.get("text", "")
        ]
        assert len(notes) == 1
        assert notes[0].actor.session_id == session.id
        assert notes[0].payload["audience"] == "human"
        # It names the cause, in plain words, so the board shows why without logs.
        assert f"Why: its folder {folder} on host alice-host" in notes[0].payload["text"]
        assert "not a git repository" in notes[0].payload["text"]
        # A retried start that joins this worker doesn't say it again.
        workers = TicketWorkers(client._transport.app, factory)
        project = factory.project(ticket["project_id"])
        workers._say_no_worktree(
            project, factory.tickets.get_ticket(ticket["project_id"], ticket["id"]), session.id
        )
        events = factory.tickets.list_events(ticket["project_id"], ticket["id"]).items
        assert sum(event.payload.get("text") == notes[0].payload["text"] for event in events) == 1


async def test_a_host_slow_to_answer_the_check_still_gives_each_worker_its_own_worktree(
    client_for: Any,  # noqa: F811
    db_uri: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnigent.factory import identity_sessions

    monkeypatch.setattr(identity_sessions, "_WORKTREE_PROBE_TIMEOUT_S", 0.2)
    repo = _repo(tmp_path / "repo")
    _filed, sessions, _kickoffs = await _two_workers(
        client_for("factory"), db_uri, repo, answer_lists=False
    )

    assert len({session.git_branch for session in sessions}) == 2
    assert all(Path(session.workspace).resolve() != repo.resolve() for session in sessions)


async def test_a_worker_with_its_own_branch_is_kept_rather_than_moved_to_a_plain_folder(
    client_for: Any,  # noqa: F811
    db_uri: str,
    tmp_path: Path,
) -> None:
    repo = _repo(tmp_path / "repo")
    # The board's folder, like an agent's own folder on a host: plain, not a git repo.
    plain = tmp_path / "agent-folder"
    plain.mkdir()
    client = client_for("factory")
    app, project_id, role_id, _turns = await _board(client, db_uri, agent=True)
    projects = SqlAlchemyProjectStore(db_uri)
    board = projects.get(project_id, user_id=ALICE)
    assert board is not None
    projects.update(project_id, config={**board.config, "workspace": str(plain)}, user_id=ALICE)
    factory = app.state.factory
    identities = SqlAlchemyProjectIdentityStore(db_uri)
    async with (
        _git_host(app, db_uri, name="old-host") as old_host,
        _git_host(app, db_uri, name="new-host") as new_host,
    ):
        identities.update_identity(
            project_id,
            role_id,
            actor_user_id=ALICE,
            session_overrides={"host_id": old_host, "workspace": str(repo)},
        )
        workers = TicketWorkers(app, factory)
        workers.start()
        try:
            assigned = [{"key": "assignee", "value": role_id}]
            filed = tickets.create_ticket(
                factory, _caller(app, project_id), title="Fix the login form", labels=assigned
            )
            await _settled(workers)
            project = factory.project(project_id)
            worker = open_ticket_worker(factory, project, filed["id"], role_id)
            assert worker is not None and worker.git_branch is not None
            # The role no longer pins a host, so the failure watch may move its worker.
            identities.update_identity(
                project_id, role_id, actor_user_id=ALICE, session_overrides={}
            )
            ticket = factory.tickets.get_ticket(project_id, filed["id"])
            moved = await workers.replace_worker(project, ticket, role_id, worker, True)
        finally:
            await workers.stop()

    # Moved, it would start in the new host's shared folder, unable to commit; it stays.
    assert moved is None
    kept = open_ticket_worker(factory, project, filed["id"], role_id)
    assert kept is not None and kept.id == worker.id and not kept.archived
    assert kept.git_branch == worker.git_branch and kept.host_id == old_host
    events = factory.tickets.list_events(project_id, filed["id"]).items
    said = [
        event.payload.get("text", "")
        for event in events
        if event.kind == "comment" and event.actor.session_id == worker.id
    ]
    # The ticket says why, in plain words, so the board shows the cause without logs.
    assert any(
        f"rather than move it to host {new_host}" in text
        and f"its folder {plain} on host new-host" in text
        and "not a git repository" in text
        for text in said
    ), said
    assert not any(text.startswith("This worker has no git worktree") for text in said), said
