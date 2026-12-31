"""The repo a ticket's worker on an agent's board works in, cloned once per host.

An agent's own folder is a plain folder, so a worker started there can't commit. A
worker instead gets a fresh worktree of a repo: the one its task names, else the
agent's default repo (the project's saved ``repository``). The host keeps one clone of
each repo, made the first time a worker needs it, and every later worker branches
from that clone. With no repo named anywhere, the worker asks on its task for one.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
from collections.abc import Iterable, Mapping, Sequence
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from omnigent.entities import Project
    from omnigent.factory.runtime import FactoryRuntime
    from omnigent.factory.ticket_store import Ticket, TicketEvent
    from omnigent.onboarding.sandboxes.types import RepoWorkspace

_logger = logging.getLogger(__name__)

#: The task label naming the repo its worker works in, e.g.
#: ``"https://github.com/team/app.git"`` or ``"git@github.com:team/app.git#release"``.
REPOSITORY_LABEL = "repository"
#: Where a host keeps its clones of workers' repos, beside the agents' own folders.
REPO_CACHE_ROOT = "~/omni-agents/.repos"
#: The question a new worker with no repo to work in asks its task's requester, then waits.
NO_REPOSITORY_ASK = "Which repo should I work in? Reply with its link and I'll start."

_TRAILING = ".,;:!?)]}>'\"`"
_HTTPS_REPO_PATH = re.compile(r"^https://[^/\s]+/[^/\s]+/[^/\s]+/?$")
_SAFE_HTTPS_HOST = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?(?::[0-9]{1,5})?$")
_SAFE_SSH_HOST = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?$")
_SAFE_PATH = re.compile(r"^[A-Za-z0-9._~/-]+$")


def unsafe_url_reason(url: str) -> str | None:
    """Why the host mustn't clone *url*, or ``None`` when it may.

    Anyone who can edit a task can name its repo, so only plain ``https://host/path``
    and ``git@host:path`` links pass: no other transport (``ext::``, ``file://``, a
    local path), nothing that reads as a git option, and no spaces or control
    characters. Never echoes *url*, which may carry a credential.
    """
    if not url or any(ch.isspace() or not ch.isprintable() for ch in url):
        return "it has spaces or control characters"
    if url.startswith("https://"):
        host, _, path = url.removeprefix("https://").partition("/")
        safe_host = _SAFE_HTTPS_HOST.match(host)
    elif url.startswith("git@"):
        host, _, path = url.removeprefix("git@").partition(":")
        safe_host = _SAFE_SSH_HOST.match(host)
    else:
        return "it isn't an https:// or git@ link"
    if not safe_host:
        return "its host isn't a plain host name"
    parts = path.strip("/").split("/")
    if not _SAFE_PATH.match(path) or any(
        part in ("", ".", "..") or part.startswith("-") for part in parts
    ):
        return "its path isn't a plain repo path"
    return None


def waits_for_repository(labels: Iterable[Mapping[str, Any]]) -> bool:
    """Whether a task's open ask is the one for a repo, so its worker waits on the reply."""
    from omnigent.factory.signoffs import NEEDS_HUMAN_LABEL, label_values

    return (label_values(labels).get(NEEDS_HUMAN_LABEL) or "").startswith(NO_REPOSITORY_ASK)


def _clone_url_candidates(text: str) -> list[str]:
    """The words of *text* shaped like a repo link: ``git@host:path``, a ``.git`` URL, or
    ``https://host/owner/repo``. A link deeper into a repo, such as a pull request, isn't."""
    found = []
    for word in text.split():
        word = word.strip(_TRAILING).lstrip("(<[`'\"")
        url = word.partition("#")[0]
        if url.startswith("git@") or (
            url.startswith("https://")
            and (url.removesuffix("/").endswith(".git") or _HTTPS_REPO_PATH.match(url))
        ):
            found.append(word)
    return found


def _parse(spec: str) -> tuple[RepoWorkspace | None, str | None]:
    """*spec* (``url[#branch]``) as a repo the host may clone, else why it can't be."""
    from omnigent.server.managed_hosts import parse_repo_workspace

    url, sep, branch = spec.partition("#")
    url = url.removesuffix("/")
    if (reason := unsafe_url_reason(url)) is not None:
        return None, reason
    try:
        return parse_repo_workspace(f"{url}{sep}{branch}"), None
    except ValueError:
        return None, "it isn't a repo link"


def _label(labels: Iterable[Mapping[str, Any]]) -> str | None:
    for label in labels:
        if label.get("key") == REPOSITORY_LABEL:
            return str(label.get("value") or "").strip() or None
    return None


def _from_person(event: TicketEvent) -> bool:
    actor = event.actor
    return (
        actor.user_id is not None
        and actor.session_id is None
        and actor.agent_id is None
        and not event.payload.get("system_actor")
    )


def repository_asked_at(asks: Sequence[TicketEvent]) -> int | None:
    """Where the newest of *asks* (a task's ``ask`` events) that asked for a repo sits in
    its activity, or ``None`` when none did."""
    from omnigent.factory.system_actors import WORKER_REPO_AGENT_ID

    positions = [
        event.position
        for event in asks
        if event.actor.agent_id == WORKER_REPO_AGENT_ID
        and str(event.payload.get("question") or "").startswith(NO_REPOSITORY_ASK)
    ]
    return max(positions) if positions else None


def replied_since(comments: Sequence[TicketEvent], asked_at: int | None) -> bool:
    """Whether a person commented on the task after the ask at *asked_at*, or it was never
    asked, so asking (again) is due."""
    return asked_at is None or any(
        _from_person(event) and event.position > asked_at for event in comments
    )


def task_repository(
    ticket: Ticket, comments: Sequence[TicketEvent], asked_at: int | None = None
) -> tuple[RepoWorkspace | None, str | None]:
    """The repo *ticket* names, and why a named one can't be used.

    Its ``repository`` label first; else a repo link in a person's reply to the ask at
    *asked_at*, newest first; else the one repo link its description names.
    *comments* are newest first.
    """
    if (labeled := _label(ticket.labels)) is not None:
        repo, reason = _parse(labeled)
        return (repo, None) if repo is not None else (None, f"its repository label: {reason}")
    if asked_at is not None:
        for event in comments:
            if event.position <= asked_at or not _from_person(event):
                continue
            for word in _clone_url_candidates(str(event.payload.get("text") or "")):
                if (repo := _parse(word)[0]) is not None:
                    return repo, None
    named = {
        repo.url: repo
        for word in _clone_url_candidates(ticket.description or "")
        if (repo := _parse(word)[0]) is not None
    }
    # Two repos in the description name neither one.
    return (next(iter(named.values())), None) if len(named) == 1 else (None, None)


def agent_repository(project: Project) -> RepoWorkspace | None:
    """The agent's default repo, the project's saved ``repository``, or ``None``."""
    from omnigent.server.managed_hosts import parse_project_repository

    saved = (project.config or {}).get("repository")
    if saved is None:
        return None
    try:
        repo = parse_project_repository(saved)
    except ValueError:
        _logger.info("Project %s saves a repository that isn't one", project.id)
        return None
    if (reason := unsafe_url_reason(repo.url)) is not None:
        _logger.info("Project %s saves a repository the host won't clone: %s", project.id, reason)
        return None
    return repo


def cache_folder(repo: RepoWorkspace) -> str:
    """The host folder holding *repo*'s clone, e.g. ``~/omni-agents/.repos/app-1a2b3c4d5e``.

    One per URL: branches are worktrees of the same clone.
    """
    digest = hashlib.sha256(repo.url.encode()).hexdigest()[:10]
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", repo.repo_name).strip(".-")[:40] or "repo"
    return f"{REPO_CACHE_ROOT}/{name}-{digest}"


#: One clone at a time per host folder, so two workers starting together share one.
_clone_locks: dict[tuple[str, str], asyncio.Lock] = {}


async def cached_clone(
    *, host_registry: Any, host_conn: Any, repo: RepoWorkspace
) -> tuple[str, bool]:
    """The absolute path of *repo*'s clone on the host, and whether it's up to date.

    A missing clone is cloned; an existing one is fetched first, so a new worktree
    starts from the repo as it is now. A fetch that fails leaves the clone as it was,
    reported as not up to date, rather than stop the worker.

    :raises ValueError: When the host can't clone it, with why in plain words.
    """
    from fastapi import HTTPException

    from omnigent.host.frames import CAP_CLONE_REPOSITORY, CAP_REFRESH_CLONE
    from omnigent.server.routes._workspace_validation import (
        WorkspaceValidationError,
        _ask_host_stat,
    )
    from omnigent.server.routes.hosts import _proxy_clone_repository, _proxy_create_dir

    if (reason := unsafe_url_reason(repo.url)) is not None:
        raise ValueError(f"won't clone that repo: {reason}")
    folder = cache_folder(repo)
    lock = _clone_locks.setdefault((host_conn.host_id, folder), asyncio.Lock())
    async with lock:
        try:
            stat = await _ask_host_stat(
                host_registry=host_registry, host_conn=host_conn, path=folder
            )
        except WorkspaceValidationError as exc:
            raise ValueError(f"couldn't check for its clone of {repo.url}: {exc}") from exc
        current = True
        if stat.get("exists"):
            current = CAP_REFRESH_CLONE in host_conn.hello.capabilities and await _refreshed(
                host_registry, host_conn, repo, folder
            )
        else:
            if CAP_CLONE_REPOSITORY not in host_conn.hello.capabilities:
                raise ValueError("the host is too old to clone repos; update it")
            try:
                await _proxy_create_dir(
                    host_registry=host_registry, host_conn=host_conn, path=REPO_CACHE_ROOT
                )
                cloned = await _proxy_clone_repository(
                    host_registry=host_registry,
                    host_conn=host_conn,
                    url=repo.url,
                    branch=None,
                    path=folder,
                )
            except HTTPException as exc:
                raise ValueError(f"couldn't clone {repo.url}: {exc.detail}") from exc
            if cloned.get("status") != "ok":
                raise ValueError(
                    f"couldn't clone {repo.url}: {cloned.get('error') or 'unknown error'}"
                )
            try:
                stat = await _ask_host_stat(
                    host_registry=host_registry, host_conn=host_conn, path=folder
                )
            except WorkspaceValidationError as exc:
                raise ValueError(f"couldn't check its new clone of {repo.url}: {exc}") from exc
    canonical = stat.get("canonical_path")
    if stat.get("type") != "directory" or not isinstance(canonical, str):
        raise ValueError(f"its clone of {repo.url} at {folder} isn't a folder")
    return canonical, current


async def _refreshed(host_registry: Any, host_conn: Any, repo: RepoWorkspace, folder: str) -> bool:
    """Fetch the host's clone of *repo* at *folder*; whether that worked."""
    from fastapi import HTTPException

    from omnigent.server.routes.hosts import _proxy_clone_repository

    try:
        fetched = await _proxy_clone_repository(
            host_registry=host_registry,
            host_conn=host_conn,
            url=repo.url,
            branch=None,
            path=folder,
            refresh=True,
        )
    except HTTPException as exc:
        _logger.info("Couldn't fetch the clone at %s: %s", folder, exc.detail)
        return False
    if fetched.get("status") != "ok":
        _logger.info("Couldn't fetch the clone at %s: %s", folder, fetched.get("error"))
        return False
    return True


def stale_clone_note(repo: RepoWorkspace) -> str:
    """What a task says when its worker starts from a clone that couldn't be fetched."""
    return (
        f"Couldn't fetch the latest {repo.url} on this host, so the work starts from its "
        "last copy there, which may be stale."
    )


def note_on_task(factory: FactoryRuntime, project: Project, ticket_id: str, text: str) -> None:
    """Comment *text* on the task, as the server's own note to its people."""
    from omnigent.factory.system_actors import WORKER_REPO_AGENT_ID
    from omnigent.factory.ticket_store import EventActor, TicketChange

    try:
        written = factory.tickets.edit_ticket(
            project.id,
            ticket_id,
            actor=EventActor(agent_id=WORKER_REPO_AGENT_ID),
            edit=lambda _project, _locked, _latest: TicketChange(
                comment={"text": text, "audience": "human"}
            ),
        )
    except Exception:
        _logger.warning("Couldn't note on ticket %s", ticket_id, exc_info=True)
        return
    if written is not None and written[1]:
        factory.ticket_events_written(written[0], written[1])


def ask_for_repository(
    factory: FactoryRuntime, project: Project, ticket: Ticket, cause: str | None = None
) -> bool:
    """Ask *ticket*'s requester which repo its new worker should work in.

    It's the task's usual question: ``needs-human`` with an ``ask`` event, so the task
    waits on them under Needs you until they reply. A task with an open ask already
    isn't asked again. Returns whether this raised it.
    """
    from omnigent.factory.asks import ASK_QUESTION_MAX_CHARS, ASK_RESPONDERS_MAX, QUESTION
    from omnigent.factory.signoffs import NEEDS_HUMAN_LABEL
    from omnigent.factory.system_actors import WORKER_REPO_AGENT_ID
    from omnigent.factory.ticket_store import EventActor, TicketChange

    question = NO_REPOSITORY_ASK + (f" (The one named won't do: {cause}.)" if cause else "")
    question = question[:ASK_QUESTION_MAX_CHARS]
    raised = False

    def edit(_project: Any, locked: Ticket, _latest: Any) -> TicketChange:
        nonlocal raised
        if any(label.get("key") == NEEDS_HUMAN_LABEL for label in locked.labels):
            return TicketChange()
        raised = True
        responders = [
            user for user in dict.fromkeys([locked.requested_by, project.user_id]) if user
        ]
        return TicketChange(
            labels=[*locked.labels, {"key": NEEDS_HUMAN_LABEL, "value": question[:200]}],
            events=[
                (
                    "ask",
                    {
                        "reason": QUESTION,
                        "responders": responders[:ASK_RESPONDERS_MAX],
                        "question": question,
                    },
                )
            ],
        )

    try:
        written = factory.tickets.edit_ticket(
            project.id, ticket.id, actor=EventActor(agent_id=WORKER_REPO_AGENT_ID), edit=edit
        )
    except Exception:
        _logger.warning("Couldn't ask on ticket %s for a repo", ticket.id, exc_info=True)
        return False
    if written is not None and written[1]:
        factory.ticket_events_written(written[0], written[1])
    return raised and written is not None and bool(written[1])
