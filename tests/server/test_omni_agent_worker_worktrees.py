"""Each worker on an Omni Agent's board starts in its own git worktree and branch.

Two tickets assigned to one role on one board start two sessions, each in a worktree of
its own on a branch made for its ticket, never the shared checkout. The host here runs
real git on a real repository, so the worktrees and branches are checked on disk. A
folder that isn't a git repository can't have worktrees, so a worker there works in a
worktree of the repo its task or agent names, cloned once per host. With none named, it
starts in the agent's own folder with no question, and attaches a repo mid-task when it
needs one.
"""

from __future__ import annotations

import asyncio
import contextlib
import subprocess
import uuid
from collections.abc import AsyncIterator, Callable, Mapping
from pathlib import Path
from typing import Any

import pytest

from omnigent.factory import tickets
from omnigent.factory.identity_store import SqlAlchemyProjectIdentityStore
from omnigent.factory.ticket_store import EventActor
from omnigent.factory.ticket_workers import TicketWorkers, open_ticket_worker
from omnigent.factory.worker_repos import (
    NO_REPOSITORY_ASK,
    stale_clone_note,
    waits_for_repository,
)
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
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from omnigent.server.managed_hosts import parse_repo_workspace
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
                refresh=frame.refresh,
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
#: The repo's GitHub page, which a person replying to the ask may paste instead.
_APP_PAGE = "https://github.com/team/app"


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
    between: Callable[[Path], None] | None = None,
    reply_from: str | None = None,
    reply_as_agent: bool = False,
    reply_as_worker: bool = False,
    setup: Callable[[Path], None] | None = None,
    meanwhile: Callable[[Any, str, list[dict[str, Any]]], None] | None = None,
    retries_after: int = 0,
) -> dict[str, Any]:
    """Tickets assigned to one role on an agent's board whose folder isn't a git repo.

    The host clones :data:`_APP_URL` (or :data:`_APP_PAGE`) from a real local repo. With
    *board_repository*, the agent saves it as its default repo. With *reply*, Alice
    answers each ticket's ask once its workers have had their start, through the comment
    route the app's Reply uses; *retries* starts each again before that. With *between*,
    the first ticket's worker starts before the rest are filed, and *between* gets the
    remote repo in the meantime. With *reply_from*, that person replies instead, as a
    comment that answers no question. With *reply_as_agent*, the board's Lead clears each
    ask with *reply* as its note. With *reply_as_worker*, a ticket worker's session replies
    instead, leaving the ask open. *setup* gets the agent's folder before any worker
    starts. *meanwhile* gets the factory, board and tickets once the first starts are
    done, before any reply. *retries_after* starts each again after the reply.
    """
    remote = _repo(tmp_path / "remote")
    (tmp_path / "home").mkdir()
    folder = tmp_path / "agent-folder"
    folder.mkdir()
    if setup is not None:
        setup(folder)
    app, project_id, role_id, turns = await _board(client, db_uri, agent=True)
    if board_repository is not None:
        projects = SqlAlchemyProjectStore(db_uri)
        board = projects.get(project_id, user_id=ALICE)
        assert board is not None
        projects.update(
            project_id, config={**board.config, "repository": board_repository}, user_id=ALICE
        )
    factory = app.state.factory
    remotes = {_APP_URL: remote, _APP_PAGE: remote}
    async with _git_host(app, db_uri, home=tmp_path / "home", remotes=remotes) as host_id:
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
            filed = []
            for index, title in enumerate(titles):
                filed.append(
                    tickets.create_ticket(
                        factory,
                        _caller(app, project_id),
                        title=title,
                        description=description,
                        labels=assigned,
                    )
                )
                if between is not None and index == 0:
                    await _settled(workers)
                    between(remote)
            await _settled(workers)
            for _ in range(retries):
                for ticket in filed:
                    await workers.reconcile(project_id, ticket["id"])
            asked = {
                ticket["id"]: (
                    factory.tickets.get_ticket(project_id, ticket["id"]).labels,
                    factory.tickets.list_events(project_id, ticket["id"]).items,
                )
                for ticket in filed
            }
            if meanwhile is not None:
                meanwhile(factory, project_id, filed)
                await _settled(workers)
                for ticket in filed:
                    await workers.reconcile(project_id, ticket["id"])
            if reply is not None and (reply_as_agent or reply_as_worker):
                from omnigent.factory.access import agent_caller
                from omnigent.factory.identity_store import LEAD_IDENTITY_UUID
                from omnigent.factory.ticket_workers import TICKET_WORKER_LABEL_KEY
                from omnigent.stores.conversation_store import PROJECT_IDENTITY_LABEL_KEY
                from omnigent.stores.conversation_store.sqlalchemy_store import (
                    SqlAlchemyConversationStore,
                )
                from tests.server.test_omni_agent_scope import _session

                for ticket in filed:
                    replier = _session(db_uri, project_id, ALICE)[ORCHESTRATION_SOURCE_HEADER]
                    SqlAlchemyConversationStore(db_uri).set_labels(
                        replier,
                        {
                            PROJECT_IDENTITY_LABEL_KEY: role_id,
                            TICKET_WORKER_LABEL_KEY: ticket["id"],
                        }
                        if reply_as_worker
                        else {PROJECT_IDENTITY_LABEL_KEY: LEAD_IDENTITY_UUID},
                    )
                    caller = agent_caller(
                        factory, factory.project(project_id), replier, None, credential_owner=ALICE
                    )
                    tickets.update_ticket(
                        factory,
                        caller,
                        ticket["id"],
                        # A worker can't close its ticket's ask; the Lead clears it.
                        remove_labels=[] if reply_as_worker else ["needs-human"],
                        comment=reply,
                    )
                await _settled(workers)
            elif reply is not None and reply_from is not None:
                # A person who isn't asked: their comment answers no question.
                for ticket in filed:
                    factory.tickets.append_event(
                        project_id,
                        ticket["id"],
                        kind="comment",
                        payload={"text": reply},
                        actor=EventActor(user_id=reply_from),
                    )
                    await workers.reconcile(project_id, ticket["id"])
                await _settled(workers)
            elif reply is not None:
                for ticket in filed:
                    response = await client.post(
                        f"/v1/projects/{project_id}/tickets/{ticket['id']}/comments",
                        json={"text": reply},
                        headers={"X-Forwarded-Email": ALICE},
                    )
                    assert response.status_code in (200, 201), response.text
                await _settled(workers)
            for _ in range(retries_after):
                for ticket in filed:
                    await workers.reconcile(project_id, ticket["id"])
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


def _repo_asks(events: list[Any]) -> list[Any]:
    return [
        event
        for event in events
        if event.kind == "ask" and event.payload.get("question", "").startswith(NO_REPOSITORY_ASK)
    ]


def _check_asked_once(run: dict[str, Any], ticket: dict[str, Any]) -> None:
    """The ticket asked its requester for a repo once, as a question, with no Stuck flag."""
    labels, events = run["asked"][ticket["id"]]
    [ask] = _repo_asks(events)
    assert ask.payload["reason"] == "question"
    assert ask.payload["responders"] == [ALICE]
    assert {"key": "needs-human", "value": NO_REPOSITORY_ASK} in labels
    assert not any(label["key"] == "stuck" for label in labels), labels
    # A question, not a plain comment.
    assert not any(
        event.kind == "comment" and "Which repo" in event.payload.get("text", "")
        for event in events
    )


def _caller_for(run: dict[str, Any]) -> Any:
    from omnigent.factory.access import FactoryCaller
    from omnigent.server.auth import LEVEL_MANAGE

    return FactoryCaller(ALICE, run["factory"].project(run["project_id"]), LEVEL_MANAGE)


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


#: A repository label the host won't clone, so the task asks before its worker starts.
_UNUSABLE_LABEL = ({"key": "repository", "value": "team/app"},)


def _check_started_in_agent_folder_without_asking(run: dict[str, Any]) -> None:
    """Each worker started in the agent's own folder, with no question and no Stuck flag,
    told how to make or find a repo, and its task says nothing of a missing worktree."""
    factory = run["factory"]
    for ticket, session in zip(run["filed"], run["sessions"], strict=True):
        assert session is not None, ticket
        assert Path(session.workspace).resolve() == run["folder"].resolve()
        labels, events = run["asked"][ticket["id"]]
        assert _repo_asks(events) == []
        assert not any(label["key"] in ("needs-human", "stuck") for label in labels), labels
        events = factory.tickets.list_events(run["project_id"], ticket["id"]).items
        assert not any("no git worktree" in event.payload.get("text", "") for event in events)
        kickoff = run["kickoffs"][session.id]
        assert "No repo was named" in kickoff and "worker_repo" in kickoff
        assert "You have no git worktree" not in kickoff
    assert not run["clones"].exists()


async def test_a_read_only_task_with_no_repo_named_starts_with_no_ask(
    client_for: Any,  # noqa: F811
    db_uri: str,
    tmp_path: Path,
) -> None:
    run = await _workers_for(
        client_for("factory"),
        db_uri,
        tmp_path,
        titles=("Find why p95 latency rose last week",),
        description="Query the KPI tables and report what changed. No code changes.",
        retries=2,
    )

    _check_started_in_agent_folder_without_asking(run)
    # Started again, as the failure watch retries, it's the same worker, still unasked.
    assert all(
        _repo_asks(run["factory"].tickets.list_events(run["project_id"], t["id"]).items) == []
        for t in run["filed"]
    )


async def test_a_task_to_create_a_new_local_repo_starts_with_no_ask_and_can_commit(
    client_for: Any,  # noqa: F811
    db_uri: str,
    tmp_path: Path,
) -> None:
    run = await _workers_for(
        client_for("factory"),
        db_uri,
        tmp_path,
        titles=("Set up a new local git repo with a small CLI and its tests",),
    )

    _check_started_in_agent_folder_without_asking(run)
    [session] = run["sessions"]
    # The worker makes its repo where it started, and commits there.
    made = Path(session.workspace) / "greet-cli"
    made.mkdir()
    _git(made, "init", "-q", "-b", "main")
    (made / "cli.py").write_text("print('hi')\n")
    _git(made, "add", "cli.py")
    _git(made, "-c", "user.email=t@e.com", "-c", "user.name=t", "commit", "-qm", "Add the CLI")
    assert _git(made, "log", "-1", "--format=%s") == "Add the CLI"


async def test_a_reply_with_the_repos_github_page_starts_the_worker(
    client_for: Any,  # noqa: F811
    db_uri: str,
    tmp_path: Path,
) -> None:
    run = await _workers_for(
        client_for("factory"),
        db_uri,
        tmp_path,
        titles=("Fix the login form",),
        labels=_UNUSABLE_LABEL,
        reply=f"It's {_APP_PAGE}",
    )

    _check_worktrees_of_one_clone(run)


async def test_the_leads_answer_naming_a_repo_with_no_scheme_starts_the_worker(
    client_for: Any,  # noqa: F811
    db_uri: str,
    tmp_path: Path,
) -> None:
    run = await _workers_for(
        client_for("factory"),
        db_uri,
        tmp_path,
        titles=("Fix the login form",),
        labels=_UNUSABLE_LABEL,
        reply_as_agent=True,
        reply=f"Work in {_APP_PAGE.removeprefix('https://')}.",
    )

    _check_worktrees_of_one_clone(run)


@pytest.mark.parametrize("where", ["label", "description"])
async def test_a_task_naming_its_repo_with_no_scheme_starts_with_no_ask(
    client_for: Any,  # noqa: F811
    db_uri: str,
    tmp_path: Path,
    where: str,
) -> None:
    bare = _APP_PAGE.removeprefix("https://")
    run = await _workers_for(
        client_for("factory"),
        db_uri,
        tmp_path,
        titles=("Fix the login form",),
        labels=({"key": "repository", "value": bare},) if where == "label" else (),
        description=f"Repo: {bare} on branch main." if where == "description" else "",
    )

    _check_worktrees_of_one_clone(run)
    _labels, events = run["asked"][run["filed"][0]["id"]]
    assert _repo_asks(events) == []


async def test_a_task_waiting_on_its_repo_question_doesnt_ask_twice(
    client_for: Any,  # noqa: F811
    db_uri: str,
    tmp_path: Path,
) -> None:
    run = await _workers_for(
        client_for("factory"),
        db_uri,
        tmp_path,
        titles=("Fix the login form",),
        labels=_UNUSABLE_LABEL,
        retries=3,
    )

    factory = run["factory"]
    [ticket] = run["filed"]
    assert run["sessions"] == [None]
    # Started again and again, as the failure watch retries, it still asked only once.
    events = factory.tickets.list_events(run["project_id"], ticket["id"]).items
    [ask] = _repo_asks(events)
    assert ask.payload["reason"] == "question" and ask.payload["responders"] == [ALICE]
    # The task shows it as its open question, waiting on Alice.
    view = tickets.get_ticket(factory, _caller_for(run), ticket["id"])
    assert view["ask"]["question"].startswith(NO_REPOSITORY_ASK)
    assert ALICE in view["ask"]["responders"]


async def test_an_agent_clearing_the_ask_with_a_folder_in_the_agents_starts_the_worker_there(
    client_for: Any,  # noqa: F811
    db_uri: str,
    tmp_path: Path,
) -> None:
    run = await _workers_for(
        client_for("factory"),
        db_uri,
        tmp_path,
        titles=("Set up the CLI repo", "Add the CLI's tests"),
        labels=_UNUSABLE_LABEL,
        reply_as_agent=True,
        reply=f"Work in {tmp_path / 'agent-folder' / 'greet-cli'}, a new repo.",
    )

    made = (run["folder"] / "greet-cli").resolve()
    assert made.is_dir()
    factory = run["factory"]
    for ticket, session in zip(run["filed"], run["sessions"], strict=True):
        assert session is not None, ticket
        assert Path(session.workspace).resolve() == made
        # It works in the folder it was told, not the agent's own.
        assert "No repo was named" not in run["kickoffs"][session.id]
        labels = factory.tickets.get_ticket(run["project_id"], ticket["id"]).labels
        assert not any(label["key"] in ("needs-human", "stuck") for label in labels), labels
    assert not run["clones"].exists()


async def test_an_agent_clearing_the_ask_with_no_repo_starts_the_worker_in_the_agents_folder(
    client_for: Any,  # noqa: F811
    db_uri: str,
    tmp_path: Path,
) -> None:
    run = await _workers_for(
        client_for("factory"),
        db_uri,
        tmp_path,
        titles=("Set up the CLI repo",),
        labels=_UNUSABLE_LABEL,
        reply_as_agent=True,
        reply="No repo yet: make a new one in the agent's folder.",
    )

    [session] = run["sessions"]
    assert session is not None
    assert Path(session.workspace).resolve() == run["folder"].resolve()


@pytest.mark.parametrize(
    "where",
    ["outside", "dotdot", "symlink"],
)
async def test_an_answer_naming_a_folder_outside_the_agents_follows_up_once(
    client_for: Any,  # noqa: F811
    db_uri: str,
    tmp_path: Path,
    where: str,
) -> None:
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    named = {
        "outside": str(outside),
        "dotdot": "./work/../../elsewhere",
        "symlink": str(tmp_path / "agent-folder" / "escape"),
    }[where]

    def link_out(folder: Path) -> None:
        (folder / "escape").symlink_to(outside)

    run = await _workers_for(
        client_for("factory"),
        db_uri,
        tmp_path,
        titles=("Set up the CLI repo",),
        labels=_UNUSABLE_LABEL,
        reply_as_agent=True,
        reply=f"Use {named}",
        setup=link_out,
        retries=0,
    )

    assert run["sessions"] == [None]
    events = run["factory"].tickets.list_events(run["project_id"], run["filed"][0]["id"]).items
    asks = _repo_asks(events)
    # The first ask, then one follow-up that says why the folder won't do.
    assert len(asks) == 2, [a.payload["question"] for a in asks]
    assert "won't do" in asks[-1].payload["question"]
    assert list(outside.iterdir()) == []


async def test_a_reply_from_a_ticket_worker_doesnt_answer_the_repo_ask(
    client_for: Any,  # noqa: F811
    db_uri: str,
    tmp_path: Path,
) -> None:
    run = await _workers_for(
        client_for("factory"),
        db_uri,
        tmp_path,
        titles=("Fix the login form",),
        labels=_UNUSABLE_LABEL,
        reply_as_worker=True,
        reply=f"Use {_APP_URL}",
    )

    # Only a person or the board's Lead answers the task's ask; it still waits.
    assert run["sessions"] == [None]
    labels = run["factory"].tickets.get_ticket(run["project_id"], run["filed"][0]["id"]).labels
    assert any(label["key"] == "needs-human" for label in labels), labels
    assert not run["clones"].exists()


async def test_another_tickets_worker_taking_the_ask_down_doesnt_start_the_worker(
    client_for: Any,  # noqa: F811
    db_uri: str,
    tmp_path: Path,
) -> None:
    from omnigent.factory.access import agent_caller
    from omnigent.factory.ticket_workers import TICKET_WORKER_LABEL_KEY
    from omnigent.stores.conversation_store import PROJECT_IDENTITY_LABEL_KEY
    from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
    from tests.server.test_omni_agent_scope import _session

    def clear_as_a_worker(factory: Any, project_id: str, filed: list[dict[str, Any]]) -> None:
        [ticket] = filed
        role_id = next(label["value"] for label in ticket["labels"] if label["key"] == "assignee")
        worker = _session(db_uri, project_id, ALICE)[ORCHESTRATION_SOURCE_HEADER]
        SqlAlchemyConversationStore(db_uri).set_labels(
            worker,
            {PROJECT_IDENTITY_LABEL_KEY: role_id, TICKET_WORKER_LABEL_KEY: uuid.uuid4().hex},
        )
        caller = agent_caller(
            factory, factory.project(project_id), worker, None, credential_owner=ALICE
        )
        tickets.update_ticket(factory, caller, ticket["id"], remove_labels=["needs-human"])
        labels = factory.tickets.get_ticket(project_id, ticket["id"]).labels
        assert not any(label["key"] == "needs-human" for label in labels), labels

    run = await _workers_for(
        client_for("factory"),
        db_uri,
        tmp_path,
        titles=("Fix the login form",),
        labels=_UNUSABLE_LABEL,
        meanwhile=clear_as_a_worker,
        retries_after=2,
    )

    # Only a person's or the Lead's clear answers the ask, so no worker starts in the
    # agent's own folder.
    assert run["sessions"] == [None]
    assert run["kickoffs"] == {}


@pytest.mark.parametrize("named_by", ["label", "default"])
async def test_a_repo_named_after_the_ask_starts_the_worker_and_closes_the_ask(
    client_for: Any,  # noqa: F811
    db_uri: str,
    tmp_path: Path,
    named_by: str,
) -> None:
    from omnigent.factory.access import FactoryCaller
    from omnigent.server.auth import LEVEL_MANAGE

    def name_it(factory: Any, project_id: str, filed: list[dict[str, Any]]) -> None:
        if named_by == "label":
            for ticket in filed:
                tickets.update_ticket(
                    factory,
                    FactoryCaller(ALICE, factory.project(project_id), LEVEL_MANAGE),
                    ticket["id"],
                    add_labels=[{"key": "repository", "value": _APP_URL}],
                )
            return
        projects = SqlAlchemyProjectStore(db_uri)
        board = projects.get(project_id, user_id=ALICE)
        assert board is not None
        projects.update(
            project_id, config={**board.config, "repository": {"url": _APP_URL}}, user_id=ALICE
        )

    run = await _workers_for(
        client_for("factory"),
        db_uri,
        tmp_path,
        titles=("Fix the login form",),
        labels=_UNUSABLE_LABEL,
        meanwhile=name_it,
    )

    _check_worktrees_of_one_clone(run)
    labels = run["factory"].tickets.get_ticket(run["project_id"], run["filed"][0]["id"]).labels
    assert not any(label["key"] == "needs-human" for label in labels), labels


async def test_a_folder_that_wont_do_from_someone_not_asked_follows_up_once_and_isnt_retried(
    client_for: Any,  # noqa: F811
    db_uri: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnigent.factory import worker_repos

    outside = tmp_path / "elsewhere"
    outside.mkdir()
    tried: list[str] = []
    resolve = worker_repos.resolve_local_folder

    async def counted(**kwargs: Any) -> str:
        tried.append(kwargs["path"])
        return await resolve(**kwargs)

    monkeypatch.setattr(worker_repos, "resolve_local_folder", counted)
    run = await _workers_for(
        client_for("factory"),
        db_uri,
        tmp_path,
        titles=("Set up the CLI repo",),
        labels=_UNUSABLE_LABEL,
        # Bob isn't asked, so his reply leaves the ask open.
        reply=f"Use {outside}",
        reply_from="bob@example.com",
        retries_after=3,
    )

    assert run["sessions"] == [None]
    # Checked on the host once, however often the start is tried again.
    assert tried == [str(outside)]
    ticket = run["filed"][0]
    asks = _repo_asks(run["factory"].tickets.list_events(run["project_id"], ticket["id"]).items)
    # The first ask, then one follow-up that says why the folder won't do.
    assert len(asks) == 2, [a.payload["question"] for a in asks]
    assert "won't do" in asks[-1].payload["question"]
    labels = run["factory"].tickets.get_ticket(run["project_id"], ticket["id"]).labels
    [waiting] = [label for label in labels if label["key"] == "needs-human"]
    assert "won't do" in waiting["value"]


async def test_a_task_naming_a_repo_that_wont_clone_isnt_cloned_again_on_every_write(
    client_for: Any,  # noqa: F811
    db_uri: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnigent.factory import worker_repos

    tried: list[str] = []
    clone = worker_repos.cached_clone

    async def counted(**kwargs: Any) -> tuple[str, bool]:
        tried.append(kwargs["repo"].url)
        return await clone(**kwargs)

    def write_more(factory: Any, project_id: str, filed: list[dict[str, Any]]) -> None:
        # Edits that answer nothing, each of which reconciles the ticket.
        for title in ("Fix the login form now", "Fix the login form today", "Fix login"):
            factory.tickets.update_ticket(
                project_id, filed[0]["id"], actor=EventActor(user_id=ALICE), title=title
            )

    monkeypatch.setattr(worker_repos, "cached_clone", counted)
    # No remote for it on the host, so its clone fails.
    run = await _workers_for(
        client_for("factory"),
        db_uri,
        tmp_path,
        titles=("Fix the login form",),
        labels=({"key": "repository", "value": _OTHER_URL},),
        retries=3,
        meanwhile=write_more,
    )

    assert run["sessions"] == [None]
    assert tried == [_OTHER_URL]
    _labels, events = run["asked"][run["filed"][0]["id"]]
    assert len(_repo_asks(events)) == 1


async def test_a_new_worker_starts_from_the_repos_latest_commit(
    client_for: Any,  # noqa: F811
    db_uri: str,
    tmp_path: Path,
) -> None:
    def push(remote: Path) -> None:
        _git(
            remote,
            "-c",
            "user.email=t@e.com",
            "-c",
            "user.name=t",
            "commit",
            "-q",
            "--allow-empty",
            "-m",
            "Later",
        )

    run = await _workers_for(
        client_for("factory"), db_uri, tmp_path, board_repository={"url": _APP_URL}, between=push
    )

    first, second = run["sessions"]
    assert _git(Path(first.workspace), "log", "-1", "--format=%s") == "start"
    # The second worker's worktree has what reached the repo after the clone was made.
    assert _git(Path(second.workspace), "log", "-1", "--format=%s") == "Later"
    events = run["factory"].tickets.list_events(run["project_id"], run["filed"][1]["id"]).items
    assert not any("may be stale" in event.payload.get("text", "") for event in events)


async def test_a_clone_that_cant_be_fetched_still_starts_its_worker_and_says_so(
    client_for: Any,  # noqa: F811
    db_uri: str,
    tmp_path: Path,
) -> None:
    def go_offline(remote: Path) -> None:
        remote.rename(remote.with_name("gone"))

    run = await _workers_for(
        client_for("factory"),
        db_uri,
        tmp_path,
        board_repository={"url": _APP_URL},
        between=go_offline,
    )

    _first, second = run["sessions"]
    assert second is not None and Path(second.workspace).is_dir()
    assert _git(Path(second.workspace), "log", "-1", "--format=%s") == "start"
    notes = [
        event.payload["text"]
        for event in run["factory"]
        .tickets.list_events(run["project_id"], run["filed"][1]["id"])
        .items
        if event.kind == "comment" and "may be stale" in event.payload.get("text", "")
    ]
    assert notes == [stale_clone_note(parse_repo_workspace(_APP_URL))]


@pytest.mark.parametrize(
    "named",
    [
        "ext::sh -c touch% /tmp/pwned",
        "file:///tmp/team/app.git",
        "/tmp/team/app.git",
        "-uhttps://git.example.com/team/app.git",
        "git@-oProxyCommand=touch:team/app.git",
        "https://git.example.com/team/app.git\x07",
        "https://git.example.com/team/../app.git",
    ],
)
async def test_a_task_naming_a_repo_the_host_mustnt_clone_asks_instead(
    client_for: Any,  # noqa: F811
    db_uri: str,
    tmp_path: Path,
    named: str,
) -> None:
    run = await _workers_for(
        client_for("factory"),
        db_uri,
        tmp_path,
        titles=("Fix the login form",),
        labels=({"key": "repository", "value": named},),
    )

    assert run["sessions"] == [None]
    assert not run["clones"].exists()
    _labels, events = run["asked"][run["filed"][0]["id"]]
    [ask] = [
        event
        for event in events
        if event.kind == "ask" and event.payload.get("question", "").startswith(NO_REPOSITORY_ASK)
    ]
    assert "repository label" in ask.payload["question"]


async def test_a_reply_starts_the_worker_over_a_repository_label_that_wont_do(
    client_for: Any,  # noqa: F811
    db_uri: str,
    tmp_path: Path,
) -> None:
    run = await _workers_for(
        client_for("factory"),
        db_uri,
        tmp_path,
        titles=("Fix the login form",),
        labels=({"key": "repository", "value": "team/app"},),
        reply=f"Use {_APP_URL}",
        retries=1,
    )

    _check_worktrees_of_one_clone(run)
    ticket_id = run["filed"][0]["id"]
    events = run["factory"].tickets.list_events(run["project_id"], ticket_id).items
    # Asked once, saying why the label won't do; the reply then wins over the label.
    [ask] = _repo_asks(events)
    assert "repository label" in ask.payload["question"]
    labels = run["factory"].tickets.get_ticket(run["project_id"], ticket_id).labels
    assert not any(label["key"] == "needs-human" for label in labels), labels


async def test_an_agents_default_repo_stands_in_for_a_repository_label_that_wont_do(
    client_for: Any,  # noqa: F811
    db_uri: str,
    tmp_path: Path,
) -> None:
    run = await _workers_for(
        client_for("factory"),
        db_uri,
        tmp_path,
        titles=("Fix the login form",),
        labels=({"key": "repository", "value": "team/app"},),
        board_repository={"url": _APP_URL},
    )

    _check_worktrees_of_one_clone(run)
    _labels, events = run["asked"][run["filed"][0]["id"]]
    assert _repo_asks(events) == []


async def test_a_link_from_someone_not_asked_starts_the_worker_and_closes_the_question(
    client_for: Any,  # noqa: F811
    db_uri: str,
    tmp_path: Path,
) -> None:
    run = await _workers_for(
        client_for("factory"),
        db_uri,
        tmp_path,
        titles=("Fix the login form",),
        labels=_UNUSABLE_LABEL,
        reply=f"Try {_APP_URL}",
        reply_from="bob@example.com",
    )

    _check_worktrees_of_one_clone(run)
    labels = run["factory"].tickets.get_ticket(run["project_id"], run["filed"][0]["id"]).labels
    assert not any(label["key"] == "needs-human" for label in labels), labels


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


def _as_runner(db_uri: str, session_id: str) -> dict[str, str]:
    """Headers of *session_id*'s own runner calling the server's tools."""
    from omnigent.runner.identity import RUNNER_TUNNEL_TOKEN_HEADER, token_bound_runner_id
    from omnigent.server.auth import LEVEL_OWNER
    from omnigent.stores.conversation_store.sqlalchemy_store import (
        SqlAlchemyConversationStore,
    )
    from omnigent.stores.permission_store.sqlalchemy_store import SqlAlchemyPermissionStore

    token = f"runner-{uuid.uuid4().hex}"
    # The worker's launch already bound a runner; the test stands in as that runner.
    SqlAlchemyConversationStore(db_uri).replace_runner_id(session_id, token_bound_runner_id(token))
    SqlAlchemyPermissionStore(db_uri).grant(ALICE, session_id, LEVEL_OWNER)
    return {
        "X-Forwarded-Email": ALICE,
        ORCHESTRATION_SOURCE_HEADER: session_id,
        RUNNER_TUNNEL_TOKEN_HEADER: token,
    }


async def test_a_worker_needing_code_finds_the_repo_from_past_work_and_attaches_it(
    client_for: Any,  # noqa: F811
    db_uri: str,
    tmp_path: Path,
) -> None:
    from tests.server.test_factory_tools import _call, _with_tools

    client = client_for("factory")
    _with_tools(client, db_uri)
    remote = _repo(tmp_path / "remote")
    (tmp_path / "home").mkdir()
    folder = tmp_path / "agent-folder"
    folder.mkdir()
    app, project_id, role_id, _turns = await _board(client, db_uri, agent=True)
    factory = app.state.factory
    async with _git_host(app, db_uri, home=tmp_path / "home", remotes={_APP_URL: remote}) as host:
        SqlAlchemyProjectIdentityStore(db_uri).update_identity(
            project_id,
            role_id,
            actor_user_id=ALICE,
            session_overrides={"host_id": host, "workspace": str(folder)},
        )
        workers = TicketWorkers(app, factory)
        workers.start()
        try:
            assigned = [{"key": "assignee", "value": role_id}]
            earlier = tickets.create_ticket(
                factory,
                _caller(app, project_id),
                title="Fix the login form",
                labels=[*assigned, {"key": "repository", "value": _APP_URL}],
            )
            await _settled(workers)
            later = tickets.create_ticket(
                factory, _caller(app, project_id), title="Fix the signup form", labels=assigned
            )
            await _settled(workers)
            project = factory.project(project_id)
            worker = open_ticket_worker(factory, project, later["id"], role_id)
            assert worker is not None
            assert Path(worker.workspace).resolve() == folder.resolve()
            runner = _as_runner(db_uri, worker.id)

            failed, listed = await _call(client, runner, "worker_repo")
            assert not failed, listed
            [candidate] = listed["candidates"]
            assert candidate["repository"] == _APP_URL
            assert candidate["from"] == f"T-{earlier['number']}"
            assert candidate["cloned_on_host"] is True
            # Past work, not this task's: attached only if it matches, and a task that
            # says to ask still gets asked.
            assert "only if it matches this task" in listed["next"]
            assert listed["next"].startswith("If the task says to ask")
            # Picked from past work: nothing was asked.
            events = factory.tickets.list_events(project_id, later["id"]).items
            assert _repo_asks(events) == []

            failed, attached = await _call(client, runner, "worker_repo", repository=_APP_URL)
            assert not failed, attached
            await _settled(workers)
        finally:
            await workers.stop()
    worktree = Path(attached["path"])
    assert attached["branch"].startswith(f"omni/t-{later['number']}-")
    assert _git(worktree, "rev-parse", "--abbrev-ref", "HEAD") == attached["branch"]
    (worktree / "fix.txt").write_text("fixed\n")
    _git(worktree, "add", "fix.txt")
    _git(worktree, "-c", "user.email=t@e.com", "-c", "user.name=t", "commit", "-qm", "Fix")
    # The task now names the repo, so later work finds it too.
    labels = factory.tickets.get_ticket(project_id, later["id"]).labels
    assert {"key": "repository", "value": _APP_URL} in labels
    assert not any(label["key"] == "needs-human" for label in labels)
    # The worker's session records where it now works, so a restart works there too.
    recorded = factory.conversation_store.get_conversation(worker.id)
    assert recorded.git_branch == attached["branch"]
    assert recorded.workspace == attached["path"]


async def test_worker_repo_is_refused_to_a_session_that_isnt_the_tickets_worker(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    from tests.server.test_factory_tools import _call, _with_tools
    from tests.server.test_omni_agent_scope import _session

    client = client_for("factory")
    _with_tools(client, db_uri)
    _app, project_id, _role_id, _turns = await _board(client, db_uri, agent=True)
    other = _session(db_uri, project_id, ALICE, role=True)

    failed, said = await _call(client, other, "worker_repo", repository=_APP_URL)

    assert failed and "own worker" in said


@contextlib.asynccontextmanager
async def _running_worker(
    client: Any,
    db_uri: str,
    tmp_path: Path,
    *,
    labels: tuple[dict[str, str], ...] = (),
    setup: Callable[[Path], None] | None = None,
) -> AsyncIterator[dict[str, Any]]:
    """One task's worker running on an agent's board, and headers to call its tools as it.

    The host clones :data:`_APP_URL` and :data:`_OTHER_URL` from real local repos.
    """
    from tests.server.test_factory_tools import _with_tools

    _with_tools(client, db_uri)
    remotes = {_APP_URL: _repo(tmp_path / "remote"), _OTHER_URL: _repo(tmp_path / "other")}
    (tmp_path / "home").mkdir()
    folder = tmp_path / "agent-folder"
    folder.mkdir()
    if setup is not None:
        setup(folder)
    app, project_id, role_id, _turns = await _board(client, db_uri, agent=True)
    factory = app.state.factory
    async with _git_host(app, db_uri, home=tmp_path / "home", remotes=remotes) as host:
        SqlAlchemyProjectIdentityStore(db_uri).update_identity(
            project_id,
            role_id,
            actor_user_id=ALICE,
            session_overrides={"host_id": host, "workspace": str(folder)},
        )
        workers = TicketWorkers(app, factory)
        workers.start()
        try:
            filed = [
                tickets.create_ticket(
                    factory,
                    _caller(app, project_id),
                    title=title,
                    labels=[{"key": "assignee", "value": role_id}, *labels],
                )
                for title in ("Fix the login form", "Fix the signup form")
            ]
            await _settled(workers)
            project = factory.project(project_id)
            worker = open_ticket_worker(factory, project, filed[0]["id"], role_id)
            assert worker is not None
            yield {
                "client": client,
                "factory": factory,
                "project_id": project_id,
                "role_id": role_id,
                "workers": workers,
                "ticket": filed[0],
                "other_ticket": filed[1],
                "worker": worker,
                "runner": _as_runner(db_uri, worker.id),
                "folder": folder,
                "remotes": remotes,
                "clones": tmp_path / "home" / "omni-agents" / ".repos",
            }
        finally:
            await workers.stop()


async def test_worker_repo_wont_ask_the_person_until_the_worker_says_where_it_searched(
    client_for: Any,  # noqa: F811
    db_uri: str,
    tmp_path: Path,
) -> None:
    from tests.server.test_factory_tools import _call

    async with _running_worker(client_for("factory"), db_uri, tmp_path) as run:
        factory, project_id, ticket = run["factory"], run["project_id"], run["ticket"]
        client, runner = run["client"], run["runner"]

        failed, listed = await _call(client, runner, "worker_repo")
        assert not failed, listed
        assert listed["candidates"] == []
        assert "GitHub account" in listed["next"] and "If the task says to ask" in listed["next"]

        for searched in (None, "   "):
            failed, said = await _call(client, runner, "worker_repo", ask=True, searched=searched)
            assert failed, said
            assert "Not asked yet" in said and "GitHub account" in said
            assert "that the task said to ask" in said
        events = factory.tickets.list_events(project_id, ticket["id"]).items
        assert _repo_asks(events) == []
        labels = factory.tickets.get_ticket(project_id, ticket["id"]).labels
        assert not any(label["key"] == "needs-human" for label in labels)

        searched = "the person's GitHub repos, their recent pull requests and this host's clones"
        failed, asked = await _call(client, runner, "worker_repo", ask=True, searched=searched)
        assert not failed, asked
        assert asked["asked"] is True
        # Asking still works once nothing is found, and says where it looked.
        [ask] = _repo_asks(factory.tickets.list_events(project_id, ticket["id"]).items)
        assert f"(Where I looked: {searched}.)" in ask.payload["question"]
        assert asked["question"] == ask.payload["question"]
        labels = factory.tickets.get_ticket(project_id, ticket["id"]).labels
        assert waits_for_repository(labels)


#: Another repo the host can clone, for a task that names one.
_OTHER_URL = "https://git.example.com/team/other.git"


@pytest.mark.parametrize(
    "named",
    ["http://git.example.com/team/app.git", "file:///tmp/team/app.git", "ssh://git@x/team/app"],
)
async def test_worker_repo_refuses_a_link_it_wont_clone_rather_than_make_a_folder_of_it(
    client_for: Any,  # noqa: F811
    db_uri: str,
    tmp_path: Path,
    named: str,
) -> None:
    from tests.server.test_factory_tools import _call

    async with _running_worker(client_for("factory"), db_uri, tmp_path) as run:
        failed, said = await _call(run["client"], run["runner"], "worker_repo", repository=named)

    assert failed, said
    assert "won't use that repo" in said and "https://host/owner/repo" in said
    # Nothing was made in the agent's folder for it.
    assert list(run["folder"].iterdir()) == []


async def test_worker_repo_on_a_folder_thats_a_git_repo_works_in_a_worktree_of_it(
    client_for: Any,  # noqa: F811
    db_uri: str,
    tmp_path: Path,
) -> None:
    from tests.server.test_factory_tools import _call

    def make_lib(folder: Path) -> None:
        _repo(folder / "mylib")

    async with _running_worker(client_for("factory"), db_uri, tmp_path, setup=make_lib) as run:
        failed, attached = await _call(
            run["client"], run["runner"], "worker_repo", repository="./mylib"
        )
        assert not failed, attached
        recorded = run["factory"].conversation_store.get_conversation(run["worker"].id)

    lib = run["folder"] / "mylib"
    worktree = Path(attached["path"])
    assert worktree.resolve() != lib.resolve()
    assert attached["branch"].startswith(f"omni/t-{run['ticket']['number']}-")
    assert _git(worktree, "rev-parse", "--abbrev-ref", "HEAD") == attached["branch"]
    assert attached["branch"] in {wt.branch for wt in list_worktrees(repo_path=str(lib))}
    # The repo itself stays on its own branch, untouched.
    assert _git(lib, "rev-parse", "--abbrev-ref", "HEAD") == "main"
    assert recorded.git_branch == attached["branch"]


async def test_worker_repo_wont_replace_the_repo_its_task_names(
    client_for: Any,  # noqa: F811
    db_uri: str,
    tmp_path: Path,
) -> None:
    from tests.server.test_factory_tools import _call

    named = ({"key": "repository", "value": _OTHER_URL},)
    async with _running_worker(client_for("factory"), db_uri, tmp_path, labels=named) as run:
        failed, said = await _call(
            run["client"], run["runner"], "worker_repo", repository=_APP_URL
        )
        labels = run["factory"].tickets.get_ticket(run["project_id"], run["ticket"]["id"]).labels

    assert failed and f"already names {_OTHER_URL}" in said, said
    assert {"key": "repository", "value": _OTHER_URL} in labels
    assert {"key": "repository", "value": _APP_URL} not in labels


async def test_worker_repo_from_a_clone_that_cant_be_fetched_says_so_on_the_task(
    client_for: Any,  # noqa: F811
    db_uri: str,
    tmp_path: Path,
) -> None:
    from tests.server.test_factory_tools import _call

    async with _running_worker(client_for("factory"), db_uri, tmp_path) as run:
        failed, first = await _call(
            run["client"], run["runner"], "worker_repo", repository=_APP_URL
        )
        assert not failed, first
        remote = run["remotes"][_APP_URL]
        remote.rename(remote.with_name("gone"))
        failed, second = await _call(
            run["client"], run["runner"], "worker_repo", repository=_APP_URL
        )
        events = run["factory"].tickets.list_events(run["project_id"], run["ticket"]["id"]).items

    assert not failed, second
    note = stale_clone_note(parse_repo_workspace(_APP_URL))
    assert second["note"] == note
    assert [
        e.payload["text"]
        for e in events
        if e.kind == "comment" and "may be stale" in e.payload.get("text", "")
    ] == [note]


async def test_worker_repo_is_refused_to_a_worker_labeled_for_another_ticket(
    client_for: Any,  # noqa: F811
    db_uri: str,
    tmp_path: Path,
) -> None:
    from omnigent.factory.ticket_workers import TICKET_WORKER_LABEL_KEY
    from tests.server.test_factory_tools import _call

    async with _running_worker(client_for("factory"), db_uri, tmp_path) as run:
        # The first ticket's worker, relabeled as the second's, isn't the second's worker.
        run["factory"].conversation_store.set_labels(
            run["worker"].id, {TICKET_WORKER_LABEL_KEY: run["other_ticket"]["id"]}
        )
        failed, said = await _call(
            run["client"], run["runner"], "worker_repo", repository=_APP_URL
        )
        labels = (
            run["factory"].tickets.get_ticket(run["project_id"], run["other_ticket"]["id"]).labels
        )

    assert failed and "own worker" in said, said
    assert not any(label["key"] == "repository" for label in labels)
    assert not run["clones"].exists()
