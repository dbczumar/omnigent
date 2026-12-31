"""Each worker on an Omni Agent's board starts in its own git worktree and branch.

Two tickets assigned to one role on one board start two sessions, each in a worktree of
its own on a branch made for its ticket, never the shared checkout. The host here runs
real git on a real repository, so the worktrees and branches are checked on disk. A
folder that isn't a git repository can't have worktrees, so a worker there works in a
worktree of the repo its task or agent names, cloned once per host, or asks for one.
"""

from __future__ import annotations

import asyncio
import contextlib
import subprocess
import uuid
from collections.abc import AsyncIterator, Mapping
from pathlib import Path
from typing import Any

import pytest

from omnigent.factory import tickets
from omnigent.factory.identity_store import SqlAlchemyProjectIdentityStore
from omnigent.factory.ticket_workers import TicketWorkers, open_ticket_worker
from omnigent.host.frames import (
    HOST_CAPABILITIES,
    HostCloneRepositoryFrame,
    HostCreateDirFrame,
    HostCreateWorktreeFrame,
    HostHelloFrame,
    HostLaunchRunnerFrame,
    HostListWorktreesFrame,
    HostStatFrame,
    decode_host_frame,
)
from omnigent.host.git_clone import clone_repository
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


def _on_host(path: str, home: Path | None) -> str:
    """*path* as the host sees it: ``~`` is *home*, when the host has one."""
    if home is not None and (path == "~" or path.startswith("~/")):
        return str(home) + path[1:]
    return path


@contextlib.asynccontextmanager
async def _git_host(
    app: Any,
    db_uri: str,
    *,
    answer_lists: bool = True,
    name: str = "alice-host",
    home: Path | None = None,
    remotes: Mapping[str, Path] | None = None,
) -> AsyncIterator[str]:
    """A connected host of Alice's that runs real git for worktree listings and creates.

    Without *answer_lists* it never answers a listing, as a slow host doesn't. With a
    *home*, paths under ``~`` are real folders there, and it clones each of *remotes*'
    URLs from the local repo it names, as a host with access to them would.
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

    def file_reply(frame: Any) -> tuple[Any, dict[str, Any]]:
        if isinstance(frame, HostStatFrame):
            path = Path(_on_host(frame.path, home))
            reply = {"status": "ok", "exists": path.exists(), "error": None}
            if path.exists():
                reply |= {"type": "directory" if path.is_dir() else "file"}
                reply |= {"canonical_path": str(path.resolve())}
            return conn.pending_stats, reply
        if isinstance(frame, HostCreateDirFrame):
            path = Path(_on_host(frame.path, home))
            existed = path.is_dir()
            path.mkdir(parents=True, exist_ok=True)
            error = "directory already exists" if existed else None
            return conn.pending_create_dirs, {"status": "ok", "path": str(path), "error": error}
        source = (remotes or {}).get(frame.url)
        made = clone_repository(
            HostCloneRepositoryFrame(
                request_id=frame.request_id,
                url=str(source) if source is not None else frame.url,
                path=_on_host(frame.path, home),
                branch=frame.branch,
            )
        )
        reply = {key: value for key, value in vars(made).items() if key != "request_id"}
        return conn.pending_clones, reply

    async def answer() -> None:
        while (queued := await conn.outbound_queue.get()) is not None:
            frame = decode_host_frame(queued.data)
            if home is not None and isinstance(
                frame, HostStatFrame | HostCreateDirFrame | HostCloneRepositoryFrame
            ):
                pending, reply = await asyncio.to_thread(file_reply, frame)
            elif isinstance(frame, HostStatFrame):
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


#: The repo URL tickets and boards name; the host clones it from a local repo.
_APP_URL = "https://git.example.com/team/app.git"


async def _workers_for(
    client: Any,
    db_uri: str,
    tmp_path: Path,
    *,
    titles: tuple[str, ...] = ("Fix the login form", "Fix the signup form"),
    labels: tuple[dict[str, str], ...] = (),
    description: str = "",
    board_repository: dict[str, str] | None = None,
    reply: str | None = None,
    retries: int = 0,
) -> dict[str, Any]:
    """Tickets assigned to one role on an agent's board whose folder isn't a git repo.

    The host clones :data:`_APP_URL` from a real local repo. With *board_repository*, the
    agent saves it as its default repo; with *reply*, the person answers on each ticket
    once its workers have had their start, and *retries* starts each again before that.
    """
    remote = _repo(tmp_path / "remote")
    (tmp_path / "home").mkdir()
    folder = tmp_path / "agent-folder"
    folder.mkdir()
    app, project_id, role_id, turns = await _board(client, db_uri, agent=True)
    if board_repository is not None:
        projects = SqlAlchemyProjectStore(db_uri)
        board = projects.get(project_id, user_id=ALICE)
        assert board is not None
        projects.update(
            project_id, config={**board.config, "repository": board_repository}, user_id=ALICE
        )
    factory = app.state.factory
    async with _git_host(
        app, db_uri, home=tmp_path / "home", remotes={_APP_URL: remote}
    ) as host_id:
        SqlAlchemyProjectIdentityStore(db_uri).update_identity(
            project_id,
            role_id,
            actor_user_id=ALICE,
            session_overrides={"host_id": host_id, "workspace": str(folder)},
        )
        workers = TicketWorkers(app, factory)
        workers.start()
        try:
            assigned = [{"key": "assignee", "value": role_id}, *labels]
            filed = [
                tickets.create_ticket(
                    factory,
                    _caller(app, project_id),
                    title=title,
                    description=description,
                    labels=assigned,
                )
                for title in titles
            ]
            await _settled(workers)
            for _ in range(retries):
                for ticket in filed:
                    await workers.reconcile(project_id, ticket["id"])
            asked = {
                ticket["id"]: [
                    event
                    for event in factory.tickets.list_events(project_id, ticket["id"]).items
                    if event.kind == "comment"
                ]
                for ticket in filed
            }
            if reply is not None:
                for ticket in filed:
                    tickets.comment_on_ticket(
                        factory, _caller(app, project_id), ticket["id"], text=reply
                    )
                await _settled(workers)
        finally:
            await workers.stop()
    project = factory.project(project_id)
    return {
        "factory": factory,
        "project_id": project_id,
        "filed": filed,
        "asked": asked,
        "sessions": [
            open_ticket_worker(factory, project, ticket["id"], role_id) for ticket in filed
        ],
        "kickoffs": dict(turns.sent),
        "remote": remote,
        "clones": tmp_path / "home" / "omni-agents" / ".repos",
        "folder": folder,
    }


def _check_worktrees_of_one_clone(run: dict[str, Any]) -> None:
    """Each worker has a branch of its own in a worktree of the one clone the host keeps."""
    # Worktrees sit beside their clone, in its ``-worktrees`` folder.
    clones = sorted(p for p in run["clones"].iterdir() if not p.name.endswith("-worktrees"))
    # One clone however many workers: the second start reuses the first's.
    assert len(clones) == 1, clones
    [clone] = clones
    assert _git(clone, "remote", "get-url", "origin") == str(run["remote"])
    sessions = run["sessions"]
    assert all(session is not None for session in sessions), run["filed"]
    assert len({session.git_branch for session in sessions}) == len(sessions)
    listed = {wt.branch for wt in list_worktrees(repo_path=str(clone))}
    for ticket, session in zip(run["filed"], sessions, strict=True):
        assert session.git_branch.startswith(f"omni/t-{ticket['number']}-")
        assert session.git_branch in listed
        worktree = Path(session.workspace)
        assert worktree.is_dir() and worktree.resolve() != clone.resolve()
        assert _git(worktree, "rev-parse", "--abbrev-ref", "HEAD") == session.git_branch
        # The worker can commit there.
        (worktree / "fix.txt").write_text("fixed\n")
        _git(worktree, "add", "fix.txt")
        _git(worktree, "-c", "user.email=t@e.com", "-c", "user.name=t", "commit", "-qm", "Fix")
        assert _git(worktree, "log", "-1", "--format=%s") == "Fix"
        assert f"branch `{session.git_branch}`" in run["kickoffs"][session.id]
        assert "You have no git worktree" not in run["kickoffs"][session.id]
    # The agent's own folder stays a plain folder.
    assert not (run["folder"] / ".git").exists()


async def test_a_worker_works_in_a_worktree_of_the_repo_its_task_names(
    client_for: Any,  # noqa: F811
    db_uri: str,
    tmp_path: Path,
) -> None:
    run = await _workers_for(
        client_for("factory"),
        db_uri,
        tmp_path,
        labels=({"key": "repository", "value": _APP_URL},),
        # The task's own repo wins over the agent's default.
        board_repository={"url": "https://git.example.com/team/other.git"},
    )

    _check_worktrees_of_one_clone(run)


async def test_a_worker_works_in_a_worktree_of_the_agents_default_repo(
    client_for: Any,  # noqa: F811
    db_uri: str,
    tmp_path: Path,
) -> None:
    run = await _workers_for(
        client_for("factory"), db_uri, tmp_path, board_repository={"url": _APP_URL}
    )

    _check_worktrees_of_one_clone(run)


async def test_a_worker_with_no_repo_named_asks_for_one_and_starts_once_told(
    client_for: Any,  # noqa: F811
    db_uri: str,
    tmp_path: Path,
) -> None:
    run = await _workers_for(
        client_for("factory"), db_uri, tmp_path, reply=f"Use {_APP_URL} please."
    )

    factory = run["factory"]
    for ticket in run["filed"]:
        # Before the reply: no worker in the plain folder, one plain ask on the ticket.
        asks = [
            event
            for event in run["asked"][ticket["id"]]
            if "Which repo should I work in?" in event.payload.get("text", "")
        ]
        assert len(asks) == 1, run["asked"][ticket["id"]]
        assert asks[0].payload["audience"] == "human"
        assert asks[0].payload["text"].startswith("Which repo should I work in?")
        events = factory.tickets.list_events(run["project_id"], ticket["id"]).items
        assert not any("no git worktree" in event.payload.get("text", "") for event in events)
        # The reply named a repo, so the wait's flag is gone.
        current = factory.tickets.get_ticket(run["project_id"], ticket["id"])
        assert not any(label["key"] == "stuck" for label in current.labels), current.labels
        assert any(
            event.payload.get("text") == "Flagged Stuck: Waiting for a repo to work in."
            for event in events
        )
    _check_worktrees_of_one_clone(run)


async def test_a_worker_with_no_repo_named_waits_without_asking_twice(
    client_for: Any,  # noqa: F811
    db_uri: str,
    tmp_path: Path,
) -> None:
    run = await _workers_for(
        client_for("factory"), db_uri, tmp_path, titles=("Fix the login form",), retries=3
    )

    factory = run["factory"]
    [ticket] = run["filed"]
    assert run["sessions"] == [None]
    current = factory.tickets.get_ticket(run["project_id"], ticket["id"])
    assert {"key": "stuck", "value": "Waiting for a repo to work in"} in current.labels
    asks = [
        event
        for event in factory.tickets.list_events(run["project_id"], ticket["id"]).items
        if event.kind == "comment"
        and event.payload.get("text", "").startswith("Which repo should I work in?")
    ]
    # Started again and again, as the failure watch retries, it still asked only once.
    assert len(asks) == 1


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


async def _worker_with_a_branch_moved(
    client: Any, db_uri: str, tmp_path: Path, *, old_host_dead: bool, tries: int = 1
) -> dict[str, Any]:
    """A worker in its own worktree on one host, moved toward another whose folder is plain.

    The board's folder, like an agent's own folder on a host, isn't a git repo. Each of
    *tries* is one restart try of the failure watch asking for a move.
    """
    repo = _repo(tmp_path / "repo")
    plain = tmp_path / "agent-folder"
    plain.mkdir()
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
            if old_host_dead:
                HostStore(db_uri).set_offline(old_host)
            ticket = factory.tickets.get_ticket(project_id, filed["id"])
            moves = [
                await workers.replace_worker(project, ticket, role_id, worker, True)
                for _ in range(tries)
            ]
        finally:
            await workers.stop()
    events = factory.tickets.list_events(project_id, filed["id"]).items
    return {
        "factory": factory,
        "project": project,
        "filed": filed,
        "role_id": role_id,
        "worker": worker,
        "moves": moves,
        "old_host": old_host,
        "new_host": new_host,
        "plain": plain,
        "comments": [event for event in events if event.kind == "comment"],
    }


async def test_a_worker_with_its_own_branch_is_kept_rather_than_moved_to_a_plain_folder(
    client_for: Any,  # noqa: F811
    db_uri: str,
    tmp_path: Path,
) -> None:
    run = await _worker_with_a_branch_moved(
        client_for("factory"), db_uri, tmp_path, old_host_dead=False, tries=2
    )
    worker, plain = run["worker"], run["plain"]

    # Moved, it would start in the new host's shared folder, unable to commit; it stays.
    assert run["moves"] == [None, None]
    kept = open_ticket_worker(run["factory"], run["project"], run["filed"]["id"], run["role_id"])
    assert kept is not None and kept.id == worker.id and not kept.archived
    assert kept.git_branch == worker.git_branch and kept.host_id == run["old_host"]
    said = [
        event.payload.get("text", "")
        for event in run["comments"]
        if event.actor.session_id == worker.id
    ]
    # The ticket says why, in plain words, once however many tries decline the move.
    assert len(said) == 1, said
    assert f"rather than move it to host {run['new_host']}" in said[0]
    assert f"its folder {plain} on host new-host" in said[0]
    assert "not a git repository" in said[0]


async def test_a_worker_with_its_own_branch_on_a_dead_host_still_moves_and_says_why(
    client_for: Any,  # noqa: F811
    db_uri: str,
    tmp_path: Path,
) -> None:
    run = await _worker_with_a_branch_moved(
        client_for("factory"), db_uri, tmp_path, old_host_dead=True
    )
    worker, plain = run["worker"], run["plain"]

    # Kept, it could only restart on its dead host until flagged Stuck; it moves instead.
    [moved] = run["moves"]
    assert moved is not None and moved[1:] == (run["old_host"], run["new_host"])
    fresh = open_ticket_worker(run["factory"], run["project"], run["filed"]["id"], run["role_id"])
    assert fresh is not None and fresh.id == moved[0] != worker.id
    assert fresh.host_id == run["new_host"] and fresh.git_branch is None
    texts = [event.payload.get("text", "") for event in run["comments"]]
    assert not any(text.startswith("Kept this worker") for text in texts), texts
    # The new worker's line names why it has no worktree there.
    notes = [
        event.payload["text"]
        for event in run["comments"]
        if event.actor.session_id == fresh.id
        and event.payload.get("text", "").startswith("This worker has no git worktree")
    ]
    assert len(notes) == 1, texts
    assert f"Why: its folder {plain} on host new-host" in notes[0]
