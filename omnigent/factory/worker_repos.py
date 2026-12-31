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
    from omnigent.factory.ticket_store import Ticket, TicketEvent
    from omnigent.onboarding.sandboxes.types import RepoWorkspace

_logger = logging.getLogger(__name__)

#: The task label naming the repo its worker works in, e.g.
#: ``"https://github.com/team/app.git"`` or ``"git@github.com:team/app.git#release"``.
REPOSITORY_LABEL = "repository"
#: Where a host keeps its clones of workers' repos, beside the agents' own folders.
REPO_CACHE_ROOT = "~/omni-agents/.repos"
#: What a new worker with no repo to work in says on its task, then waits for a reply.
NO_REPOSITORY_ASK = "Which repo should I work in? Reply with its clone URL and I'll start."
#: The Stuck flag on a task waiting for that reply.
NO_REPOSITORY_STUCK_REASON = "Waiting for a repo to work in"

_TRAILING = ".,;:!?)]}>'\"`"
_HTTPS_REPO_PATH = re.compile(r"^https://[^/\s]+/[^/\s]+/[^/\s]+/?$")


def _clone_url_candidates(text: str) -> list[str]:
    """The words of *text* shaped like a clone URL: ``git@host:path``, a ``.git`` URL, or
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


def _parse(spec: str) -> RepoWorkspace | None:
    from omnigent.server.managed_hosts import parse_repo_workspace

    try:
        return parse_repo_workspace(spec)
    except ValueError:
        return None


def _label(labels: Iterable[Mapping[str, Any]]) -> str | None:
    for label in labels:
        if label.get("key") == REPOSITORY_LABEL:
            return str(label.get("value") or "").strip() or None
    return None


def _is_ask(event: TicketEvent) -> bool:
    return str(event.payload.get("text") or "").startswith(NO_REPOSITORY_ASK)


def _from_person(event: TicketEvent) -> bool:
    actor = event.actor
    return (
        actor.user_id is not None
        and actor.session_id is None
        and actor.agent_id is None
        and not event.payload.get("system_actor")
    )


def last_ask_answered(comments: Sequence[TicketEvent]) -> bool:
    """Whether a person commented after the newest ask, or no ask was made, so a new
    ask is due. *comments* are the task's comments, newest first."""
    for event in comments:
        if _is_ask(event):
            return False
        if _from_person(event):
            return True
    return True


def task_repository(
    ticket: Ticket, comments: Sequence[TicketEvent]
) -> tuple[RepoWorkspace | None, str | None]:
    """The repo *ticket* names, and why a named one can't be used.

    Its ``repository`` label first; else a clone URL in a person's reply to the ask;
    else the one clone URL its description names. *comments* are newest first.
    """
    if (labeled := _label(ticket.labels)) is not None:
        repo = _parse(labeled)
        return (repo, None) if repo is not None else (None, f"{labeled} isn't a clone URL")
    for event in comments:
        if _is_ask(event):
            break
        if _from_person(event):
            for word in _clone_url_candidates(str(event.payload.get("text") or "")):
                if (repo := _parse(word)) is not None:
                    return repo, None
    named = {
        repo.url: repo
        for word in _clone_url_candidates(ticket.description or "")
        if (repo := _parse(word)) is not None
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
        return parse_project_repository(saved)
    except ValueError:
        _logger.info("Project %s saves a repository that isn't one", project.id)
        return None


def cache_folder(repo: RepoWorkspace) -> str:
    """The host folder holding *repo*'s clone, e.g. ``~/omni-agents/.repos/app-1a2b3c4d5e``.

    One per URL: branches are worktrees of the same clone.
    """
    digest = hashlib.sha256(repo.url.encode()).hexdigest()[:10]
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", repo.repo_name).strip(".-")[:40] or "repo"
    return f"{REPO_CACHE_ROOT}/{name}-{digest}"


#: One clone at a time per host folder, so two workers starting together share one.
_clone_locks: dict[tuple[str, str], asyncio.Lock] = {}


async def cached_clone(*, host_registry: Any, host_conn: Any, repo: RepoWorkspace) -> str:
    """The absolute path of *repo*'s clone on the host, cloned there first if it's missing.

    :raises ValueError: When the host can't clone it, with why in plain words.
    """
    from fastapi import HTTPException

    from omnigent.host.frames import CAP_CLONE_REPOSITORY
    from omnigent.server.routes._workspace_validation import (
        WorkspaceValidationError,
        _ask_host_stat,
    )
    from omnigent.server.routes.hosts import _proxy_clone_repository, _proxy_create_dir

    folder = cache_folder(repo)
    lock = _clone_locks.setdefault((host_conn.host_id, folder), asyncio.Lock())
    async with lock:
        try:
            stat = await _ask_host_stat(
                host_registry=host_registry, host_conn=host_conn, path=folder
            )
        except WorkspaceValidationError as exc:
            raise ValueError(f"couldn't check for its clone of {repo.url}: {exc}") from exc
        if not stat.get("exists"):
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
    return canonical
