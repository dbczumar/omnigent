"""The repo a ticket's worker on an agent's board works in, cloned once per host.

A worker gets a fresh worktree of a repo when one is named: the one its task names, else
the agent's default repo (the project's saved ``repository``). The host keeps one clone
of each repo, made the first time a worker needs it, and every later worker branches
from that clone. With no repo named anywhere, the worker starts in the agent's own
folder with no question: much work needs no repo, and a new one is made there. A worker
that finds it needs an existing repo's code picks one with :func:`repository_candidates`
and attaches it with :func:`attach_repository`, asking only when it still can't tell.

A task only asks before its worker starts when the repo it names won't do. Any answer
to that ask starts the worker: a repo link, a folder inside the agent's own folder, or
none, from a person or the board's Lead alike, never from a worker.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
from collections.abc import Collection, Iterable, Mapping, Sequence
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
#: The repo link forms a task may name, as the ask's "won't do" cause says them.
_ACCEPTED_FORMS = "an https://host/owner/repo or git@host:owner/repo link"


def unsafe_url_reason(url: str) -> str | None:
    """Why the host mustn't clone *url*, or ``None`` when it may.

    Anyone who can edit a task can name its repo, so only two forms pass: a plain
    ``https://host/owner/repo`` link (a GitHub page link or a ``.git`` clone URL) and
    ``git@host:owner/repo``. No other transport (``ssh://``, ``ext::``, ``file://``, a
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
        return f"it isn't {_ACCEPTED_FORMS}"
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


def _with_scheme(word: str) -> str:
    """*word* as an ``https://`` link when it's a bare ``host/owner/repo[.git]``, as people
    write repos, e.g. ``github.com/team/app``; else *word* as it is.

    The host must be a dotted host name and the path exactly owner and repo, so a pull
    request link or a plain ``owner/repo`` isn't one.
    """
    url, sep, branch = word.partition("#")
    host, slash, path = url.removesuffix("/").partition("/")
    parts = path.split("/")
    if (
        "://" in url
        or not slash
        or "." not in host
        or not _SAFE_HTTPS_HOST.match(host)
        or len(parts) != 2
        or not all(parts)
    ):
        return word
    return f"https://{url}{sep}{branch}"


def _clone_url_candidates(text: str) -> list[str]:
    """The words of *text* shaped like a repo link: ``git@host:path``, a ``.git`` URL,
    ``https://host/owner/repo``, or that with no scheme, normalized to ``https://``. A link
    deeper into a repo, such as a pull request, isn't. ``on branch X`` or ``branch: X``
    right after a link with no ``#branch`` names its branch.
    """
    found = []
    words = text.split()
    for index, raw in enumerate(words):
        word = _with_scheme(raw.strip(_TRAILING).lstrip("(<[`'\""))
        url = word.partition("#")[0]
        if url.startswith("git@") or (
            url.startswith("https://")
            and (url.removesuffix("/").endswith(".git") or _HTTPS_REPO_PATH.match(url))
        ):
            found.append(word + _branch_after(words[index + 1 : index + 4], word))
    return found


def _branch_after(following: Sequence[str], link: str) -> str:
    """``#X`` when *following*, the words after *link*, start ``on branch X`` or
    ``branch: X``, and *link* names no branch; else nothing."""
    if "#" in link:
        return ""
    lowered = [word.lower() for word in following]
    if lowered[:2] == ["on", "branch"] and len(following) > 2:
        name = following[2]
    elif lowered[:1] in (["branch"], ["branch:"]) and len(following) > 1:
        name = following[1]
    else:
        return ""
    name = name.strip(_TRAILING).lstrip("(<[`'\"")
    return f"#{name}" if name and _SAFE_PATH.match(name) and not name.startswith("-") else ""


#: Code hosts a repo link may be on whether or not a git provider claims them.
_FORGE_HOSTS = frozenset({"github.com", "gitlab.com", "bitbucket.org"})

#: First path segments on those hosts that are site pages, not owners, as in
#: ``github.com/settings/tokens``.
_FORGE_SITE_PAGES = frozenset(
    {
        "about",
        "enterprise",
        "explore",
        "features",
        "help",
        "login",
        "marketplace",
        "notifications",
        "orgs",
        "pricing",
        "settings",
        "sponsors",
        "topics",
        "users",
    }
)


def _repo_identity(url: str) -> str:
    """*url* as one key per repo, however it's written: ``github.com/team/app``,
    ``https://GitHub.com/team/app.git`` and ``git@github.com:team/app`` are the same."""
    if url.startswith("git@"):
        host, _, path = url.removeprefix("git@").partition(":")
    else:
        host, _, path = url.partition("://")[2].partition("/")
    path = path.removesuffix("/").removesuffix(".git")
    return f"{host.lower()}/{path.lower()}"


def _on_forge_host(url: str) -> bool:
    """Whether *url* is a repo on a code host: a well-known one or one a git provider
    claims. A site page on a well-known host, such as its settings, isn't."""
    from urllib.parse import urlsplit

    from omnigent.git_providers import EnvInstances, _claims, host_of, providers

    host = host_of(url)
    if host is None:
        return False
    if host in _FORGE_HOSTS:
        owner = _repo_identity(url).partition("/")[2].partition("/")[0]
        return owner not in _FORGE_SITE_PAGES
    try:
        port = urlsplit(url).port if url.startswith("https://") else None
    except ValueError:
        port = None
    # A provider configured for ``host:port`` claims that authority, not the bare host.
    authority = f"{host}:{port}" if port else host
    instances = EnvInstances()
    return any(_claims(provider, authority, instances) for provider in providers())


def _parse(spec: str) -> tuple[RepoWorkspace | None, str | None]:
    """*spec* (``url[#branch]``) as a repo the host may clone, else why it can't be."""
    from omnigent.server.managed_hosts import parse_repo_workspace

    url, sep, branch = _with_scheme(spec).partition("#")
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


def _answers(event: TicketEvent, orchestrators: Collection[str] = ()) -> bool:
    """Whether *event*, a comment, can answer the repo ask: a person's, or one from a
    session in *orchestrators*, the board's Lead or another orchestration role, which
    clears an ask as a person does. Never a worker's, nor the server's own.
    """
    if event.actor.agent_id is not None or event.payload.get("system_actor"):
        return False
    return event.actor.session_id is None or event.actor.session_id in orchestrators


def answering_sessions(
    factory: FactoryRuntime, project: Project, comments: Sequence[TicketEvent]
) -> frozenset[str]:
    """The sessions among *comments*' authors whose reply answers the repo ask: the
    board's Lead, back office or router, never a ticket's worker."""
    from omnigent.factory.identity_store import (
        BACK_OFFICE_IDENTITY_UUID,
        LEAD_IDENTITY_UUID,
        ROUTER_SETTING,
        identity_key,
    )
    from omnigent.factory.project_settings import factory_settings
    from omnigent.factory.ticket_store import parse_id
    from omnigent.factory.ticket_workers import TICKET_WORKER_LABEL_KEY
    from omnigent.stores.conversation_store import PROJECT_IDENTITY_LABEL_KEY

    roles = {LEAD_IDENTITY_UUID, BACK_OFFICE_IDENTITY_UUID}
    router = factory_settings(project.config).get(ROUTER_SETTING)
    if isinstance(router, str) and (router_key := identity_key(router)) is not None:
        roles.add(router_key)
    found = set()
    for session_id in {event.actor.session_id for event in comments if event.actor.session_id}:
        try:
            session = factory.session_conversation(session_id)
        except Exception:
            _logger.warning("Couldn't read session %s", session_id, exc_info=True)
            continue
        if session is None or parse_id(session.project_id or "") != parse_id(project.id):
            continue
        labels = session.labels or {}
        if TICKET_WORKER_LABEL_KEY in labels:
            continue
        if identity_key(labels.get(PROJECT_IDENTITY_LABEL_KEY)) in roles:
            found.add(session_id)
    return frozenset(found)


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


def replied_since(
    comments: Sequence[TicketEvent], asked_at: int | None, orchestrators: Collection[str] = ()
) -> bool:
    """Whether someone answered on the task after the ask at *asked_at*, or it was never
    asked, so asking (again) is due. *orchestrators* are the sessions whose replies count,
    as :func:`answering_sessions` finds them."""
    return asked_at is None or any(
        _answers(event, orchestrators) and event.position > asked_at for event in comments
    )


def answered_at(
    comments: Sequence[TicketEvent], asked_at: int | None, orchestrators: Collection[str] = ()
) -> int | None:
    """Where the newest answer to the repo ask at *asked_at* sits, or ``None``."""
    if asked_at is None:
        return None
    positions = [
        event.position
        for event in comments
        if event.position > asked_at and _answers(event, orchestrators)
    ]
    return max(positions) if positions else None


def repository_ask_answered(
    labels: Iterable[Mapping[str, Any]],
    comments: Sequence[TicketEvent],
    asked_at: int | None,
    orchestrators: Collection[str] = (),
    updates: Sequence[TicketEvent] = (),
) -> bool:
    """Whether the repo ask at *asked_at* was answered: by a reply after it, or by being
    cleared, as a Lead clears an ask with a note. Never, when it wasn't asked.

    *updates* are the task's ``updated`` events, newest first, back to the ask. A clear
    counts only when the edit that cleared it is a person's or an orchestrator's, as a
    reply is, so a worker taking the label down doesn't start another worker in the
    agent's folder.
    """
    if asked_at is None:
        return False
    if replied_since(comments, asked_at, orchestrators):
        return True
    if waits_for_repository(labels):
        return False
    # The edit that took the label down, not a later edit that only kept it down, such
    # as the server flagging the task stuck, judges the clear.
    waiting, clearer = True, None
    for event in reversed(updates):
        if event.position <= asked_at:
            continue
        changed = (event.payload.get("changes") or {}).get("labels")
        if not isinstance(changed, list):
            continue
        now_waiting = waits_for_repository(changed)
        if waiting and not now_waiting:
            clearer = event
        waiting = now_waiting
    return clearer is not None and _answers(clearer, orchestrators)


def _local_path_candidates(text: str) -> list[str]:
    """The words of *text* shaped like a local folder: ``/abs``, ``~/home``, ``./rel``."""
    found = []
    for word in text.split():
        word = word.strip(_TRAILING).lstrip("(<[`'\"")
        if word.startswith(("/", "~/", "./", "../")) and not word.startswith("//"):
            found.append(word)
    return found


def replied_folder(
    comments: Sequence[TicketEvent], asked_at: int | None, orchestrators: Collection[str] = ()
) -> str | None:
    """The local folder the newest answer to the repo ask at *asked_at* names, if any.

    Checked against the agent's own folder only on the host, by
    :func:`resolve_local_folder`.
    """
    if asked_at is None:
        return None
    for event in comments:
        if event.position <= asked_at or not _answers(event, orchestrators):
            continue
        for word in _local_path_candidates(str(event.payload.get("text") or "")):
            return word
    return None


def task_repository(
    ticket: Ticket,
    comments: Sequence[TicketEvent],
    asked_at: int | None = None,
    orchestrators: Collection[str] = (),
) -> tuple[RepoWorkspace | None, str | None]:
    """The repo *ticket* names, and why a named one can't be used.

    Its ``repository`` label first; else a repo link in a reply to the ask at *asked_at*,
    newest first; else the one repo link its description names.
    *comments* are newest first. A label that can't be used gives way to the others, so
    a reply to the ask it raised is what's used; why it can't is returned only when
    nothing else names one.
    """
    unusable = None
    if (labeled := _label(ticket.labels)) is not None:
        repo, reason = _parse(labeled)
        if repo is not None:
            return repo, None
        unusable = f"its repository label: {reason}"
    if asked_at is not None:
        for event in comments:
            if event.position <= asked_at or not _answers(event, orchestrators):
                continue
            for word in _clone_url_candidates(str(event.payload.get("text") or "")):
                if (repo := _parse(word)[0]) is not None:
                    return repo, None
    description = ticket.description or ""
    # A link written in full outweighs bare ``host/owner/repo`` words, which are as often a
    # docs path as a repo.
    full_urls = {
        repo.url
        for word in _clone_url_candidates(
            " ".join(word for word in description.split() if "://" in word or "git@" in word)
        )
        if (repo := _parse(word)[0]) is not None
    }
    named: dict[str, RepoWorkspace] = {}
    for word in _clone_url_candidates(description):
        if (repo := _parse(word)[0]) is not None:
            key = _repo_identity(repo.url)
            # The same repo written twice is one repo; keep its full spelling.
            if key not in named or repo.url in full_urls:
                named[key] = repo
    full_keys = {_repo_identity(url) for url in full_urls}
    if len(named) > 1:
        # A description names docs pages and other sites as often as repos, so a repo on a
        # code host is the one meant; with none, a link written in full. Two of those leave
        # it to the ask.
        on_forge = {key: repo for key, repo in named.items() if _on_forge_host(repo.url)}
        in_full = {key: repo for key, repo in named.items() if key in full_keys}
        named = on_forge or in_full or named
    # Two repos in the description name neither one.
    return (next(iter(named.values())), None) if len(named) == 1 else (None, unusable)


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

    The host fetches its clone, or clones it beside the folder and moves it in once done,
    so a new worktree starts from the repo as it is now. A fetch that fails leaves the
    clone as it was, reported as not up to date, rather than stop the worker. A host
    too old to refresh clones only once, and its clone is never fetched.

    :raises ValueError: When the host can't clone it, with why in plain words.
    """
    from omnigent.host.frames import CAP_CLONE_REPOSITORY, CAP_REFRESH_CLONE

    if (reason := unsafe_url_reason(repo.url)) is not None:
        raise ValueError(f"won't clone that repo: {reason}")
    folder = cache_folder(repo)
    capabilities = host_conn.hello.capabilities
    # Spares a second clone from this server; the host's move-into-place guards the rest.
    lock = _clone_locks.setdefault((host_conn.host_id, folder), asyncio.Lock())
    async with lock:
        if CAP_REFRESH_CLONE in capabilities:
            current = await _kept_current(host_registry, host_conn, repo, folder)
        elif (await _host_stat(host_registry, host_conn, repo, folder)).get("exists"):
            current = False
        elif CAP_CLONE_REPOSITORY not in capabilities:
            raise ValueError("the host is too old to clone repos; update it")
        else:
            await _clone(host_registry, host_conn, repo, folder, refresh=False)
            current = True
        stat = await _host_stat(host_registry, host_conn, repo, folder)
    canonical = stat.get("canonical_path")
    if stat.get("type") != "directory" or not isinstance(canonical, str):
        raise ValueError(f"its clone of {repo.url} at {folder} isn't a folder")
    return canonical, current


async def _host_stat(
    host_registry: Any, host_conn: Any, repo: RepoWorkspace, folder: str
) -> dict[str, Any]:
    from omnigent.server.routes._workspace_validation import (
        WorkspaceValidationError,
        _ask_host_stat,
    )

    try:
        return await _ask_host_stat(host_registry=host_registry, host_conn=host_conn, path=folder)
    except WorkspaceValidationError as exc:
        raise ValueError(f"couldn't check its clone of {repo.url}: {exc}") from exc


#: Refresh failures that leave a whole clone in place, so a worker can start from it.
_STALE_CLONE_CODES = frozenset({"fetch_failed", "fetch_timeout"})


async def _clone(
    host_registry: Any, host_conn: Any, repo: RepoWorkspace, folder: str, *, refresh: bool
) -> dict[str, Any]:
    """Ask the host to clone *repo* into *folder*, or with *refresh* to keep it current."""
    from fastapi import HTTPException

    from omnigent.server.routes.hosts import _proxy_clone_repository, _proxy_create_dir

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
            refresh=refresh,
        )
    except HTTPException as exc:
        raise ValueError(f"couldn't clone {repo.url}: {exc.detail}") from exc
    if cloned.get("status") != "ok" and cloned.get("error_code") not in _STALE_CLONE_CODES:
        raise ValueError(f"couldn't clone {repo.url}: {cloned.get('error') or 'unknown error'}")
    return cloned


async def _kept_current(
    host_registry: Any, host_conn: Any, repo: RepoWorkspace, folder: str
) -> bool:
    """Have the host fetch or clone *repo* at *folder*; whether it's up to date.

    The host clones beside the folder and moves the clone in once it's done, so a
    stopped clone never leaves a folder that passes for it, even with another server
    cloning on the same host.

    :raises ValueError: When there's no whole clone there afterwards.
    """
    refreshed = await _clone(host_registry, host_conn, repo, folder, refresh=True)
    if refreshed.get("status") != "ok":
        _logger.info("Couldn't fetch the clone at %s: %s", folder, refreshed.get("error"))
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
    factory: FactoryRuntime,
    project: Project,
    ticket: Ticket,
    cause: str | None = None,
    *,
    follow_up: bool = False,
) -> bool:
    """Ask *ticket*'s requester which repo its new worker should work in.

    It's the task's usual question: ``needs-human`` with an ``ask`` event, so the task
    waits on them under Needs you until they reply. A task with an open ask already
    isn't asked again, unless with *follow_up* it's the repo ask an answer that won't do
    left open: that one is asked again with why, so the answer it had is used up.
    Returns whether this raised it.
    """
    from omnigent.factory.asks import (
        ASK_QUESTION_MAX_CHARS,
        ASK_RESPONDERS_MAX,
        QUESTION,
        without_needs_human,
    )
    from omnigent.factory.signoffs import NEEDS_HUMAN_LABEL
    from omnigent.factory.system_actors import WORKER_REPO_AGENT_ID
    from omnigent.factory.ticket_store import EventActor, TicketChange

    question = NO_REPOSITORY_ASK + (f" (The one named won't do: {cause}.)" if cause else "")
    question = question[:ASK_QUESTION_MAX_CHARS]
    raised = False

    def edit(_project: Any, locked: Ticket, _latest: Any) -> TicketChange:
        nonlocal raised
        kept = locked.labels
        if any(label.get("key") == NEEDS_HUMAN_LABEL for label in locked.labels):
            if not (follow_up and waits_for_repository(locked.labels)):
                return TicketChange()
            kept = without_needs_human(locked.labels)
        raised = True
        responders = [
            user for user in dict.fromkeys([locked.requested_by, project.user_id]) if user
        ]
        return TicketChange(
            labels=[*kept, {"key": NEEDS_HUMAN_LABEL, "value": question[:200]}],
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


def clear_repository_ask(factory: FactoryRuntime, project: Project, ticket_id: str) -> None:
    """Take down *ticket_id*'s open repo question once its worker has started.

    Any person's reply with a link starts the worker, but only a responder's or the
    owner's closes an ask, so it's closed here rather than left waiting on a reply
    that has been given.
    """
    from omnigent.factory.asks import without_needs_human
    from omnigent.factory.system_actors import WORKER_REPO_AGENT_ID
    from omnigent.factory.ticket_store import EventActor, TicketChange

    def edit(_project: Any, locked: Ticket, _latest: Any) -> TicketChange:
        if not waits_for_repository(locked.labels):
            return TicketChange()
        return TicketChange(labels=without_needs_human(locked.labels))

    try:
        written = factory.tickets.edit_ticket(
            project.id, ticket_id, actor=EventActor(agent_id=WORKER_REPO_AGENT_ID), edit=edit
        )
    except Exception:
        _logger.warning("Couldn't close ticket %s's repo question", ticket_id, exc_info=True)
        return
    if written is not None and written[1]:
        factory.ticket_events_written(written[0], written[1])


def _inside(path: str, root: str) -> bool:
    root = root.rstrip("/") or "/"
    return path == root or path.startswith(root if root == "/" else f"{root}/")


async def resolve_local_folder(*, host_registry: Any, host_conn: Any, root: str, path: str) -> str:
    """The absolute path on the host of *path*, a folder inside *root*, the agent's own
    folder, made there when it's missing.

    *path* is relative to *root*, or absolute, or under ``~``. It must stay inside *root*
    as the host resolves it, so no ``..`` and no symlink out of it.

    :raises ValueError: When it won't do, with why in plain words.
    """
    import posixpath

    from fastapi import HTTPException

    from omnigent.server.routes.hosts import _proxy_create_dir

    if not path or any(ch.isspace() or not ch.isprintable() for ch in path):
        raise ValueError("it has spaces or control characters")
    if ".." in path.split("/"):
        raise ValueError("it uses .., which may leave the agent's folder")
    if path.startswith("~") and not (path == "~" or path.startswith("~/")):
        raise ValueError("it names another account's home")
    if path.startswith(("/", "~")):
        target = path
    else:
        target = posixpath.join(root, path.removeprefix("./"))
    target = target.rstrip("/") or "/"
    root_stat = await _local_stat(host_registry, host_conn, root)
    home = root_stat.get("canonical_path")
    if root_stat.get("type") != "directory" or not isinstance(home, str):
        raise ValueError(f"the agent's folder {root} isn't a folder on the host")
    probe, missing = target, []
    while True:
        stat = await _local_stat(host_registry, host_conn, probe)
        if stat.get("exists"):
            break
        parent = posixpath.dirname(probe)
        if parent in (probe, ""):
            raise ValueError("none of it exists on the host")
        missing.insert(0, posixpath.basename(probe))
        probe = parent
    canonical = stat.get("canonical_path")
    if stat.get("type") != "directory" or not isinstance(canonical, str):
        raise ValueError("it isn't a folder")
    if not _inside(canonical, home):
        raise ValueError("it isn't inside the agent's own folder")
    if not missing:
        return canonical
    made = posixpath.join(canonical, *missing)
    try:
        await _proxy_create_dir(host_registry=host_registry, host_conn=host_conn, path=made)
    except HTTPException as exc:
        raise ValueError(f"couldn't make it: {exc.detail}") from exc
    stat = await _local_stat(host_registry, host_conn, made)
    canonical = stat.get("canonical_path")
    if stat.get("type") != "directory" or not isinstance(canonical, str):
        raise ValueError("couldn't make it")
    if not _inside(canonical, home):
        raise ValueError("it isn't inside the agent's own folder")
    return canonical


async def _local_stat(host_registry: Any, host_conn: Any, path: str) -> dict[str, Any]:
    from omnigent.server.routes._workspace_validation import (
        WorkspaceValidationError,
        _ask_host_stat,
    )

    try:
        return await _ask_host_stat(host_registry=host_registry, host_conn=host_conn, path=path)
    except WorkspaceValidationError as exc:
        raise ValueError(f"couldn't check it on the host: {exc}") from exc


#: Most recent tickets read for the repos earlier work used.
_PAST_TICKETS_READ = 100
#: Most repos offered to a worker picking one.
_CANDIDATES_MAX = 10


def _spec(repo: RepoWorkspace) -> str:
    return f"{repo.url}#{repo.branch}" if repo.branch else repo.url


def repository_candidates(
    factory: FactoryRuntime, project: Project, ticket: Ticket
) -> list[dict[str, Any]]:
    """The repos a worker on *ticket* may mean, most likely first: the task's own, the
    agent's default, links in the agent's instructions, then earlier tasks' repos."""
    from omnigent.planes.project_records import factory_settings

    found: dict[str, dict[str, Any]] = {}

    def add(repo: RepoWorkspace | None, source: str) -> None:
        if repo is not None and repo.url not in found and len(found) < _CANDIDATES_MAX:
            found[repo.url] = {"repository": _spec(repo), "from": source}

    add(task_repository(ticket, [])[0], "this task")
    add(agent_repository(project), "the agent's default repo")
    mandate = factory_settings(project.config).get("mandate")
    for word in _clone_url_candidates(mandate if isinstance(mandate, str) else ""):
        add(_parse(word)[0], "the agent's instructions")
    try:
        earlier = factory.tickets.list_tickets(project.id, limit=_PAST_TICKETS_READ).items
    except Exception:
        _logger.warning("Couldn't read %s's earlier tickets", project.id, exc_info=True)
        earlier = []
    for past in earlier:
        if past.id != ticket.id and (labeled := _label(past.labels)) is not None:
            add(_parse(labeled)[0], f"T-{past.number}")
    return list(found.values())


async def cloned_on_host(host_registry: Any, host_conn: Any, spec: str) -> bool | None:
    """Whether the host already keeps a clone of the repo *spec* names; ``None`` when
    that can't be told."""
    repo = _parse(spec)[0]
    if repo is None:
        return None
    try:
        stat = await _local_stat(host_registry, host_conn, cache_folder(repo))
    except ValueError:
        return None
    return bool(stat.get("exists"))


def _repo_shaped(spec: str) -> bool:
    """Whether *spec* reads as a repo link of any transport, never a local folder."""
    return (
        "://" in spec
        or spec.startswith(("git@", "http:", "https:", "file:"))
        or _with_scheme(spec) != spec
    )


async def _is_git_repo(host_registry: Any, host_conn: Any, folder: str) -> bool:
    import posixpath

    return bool(
        (await _local_stat(host_registry, host_conn, posixpath.join(folder, ".git"))).get("exists")
    )


async def _worktree_of(
    host_registry: Any, host_conn: Any, repo_path: str, ticket: Ticket, base_branch: str | None
) -> Any:
    """A fresh worktree of the host repo at *repo_path* on a branch of *ticket*'s own."""
    from omnigent.factory.ticket_workers import ticket_branch_name
    from omnigent.server.routes._host_worktree import (
        WorktreeHostUnavailableError,
        WorktreeProxyError,
        create_worktree_on_host,
    )

    try:
        return await create_worktree_on_host(
            host_registry=host_registry,
            host_conn=host_conn,
            repo_path=repo_path,
            branch_name=ticket_branch_name(ticket.number),
            base_branch=base_branch,
        )
    except (WorktreeHostUnavailableError, WorktreeProxyError) as exc:
        raise ValueError(f"couldn't make a worktree of it: {exc}") from exc


def _record_worktree(
    factory: FactoryRuntime, session_id: str | None, host_id: str, path: str, branch: str
) -> None:
    """Note the attached worktree and branch on the worker's session, so a restart of it
    works there again rather than in the folder it started in."""
    sessions = factory.conversation_store
    if session_id is None or sessions is None:
        return
    try:
        sessions.set_host_id(
            session_id, host_id, workspace=path, git_branch=branch, expected_host_id=host_id
        )
    except Exception:
        _logger.warning("Couldn't record session %s's new branch", session_id, exc_info=True)


async def attach_repository(
    *,
    host_registry: Any,
    host_conn: Any,
    factory: FactoryRuntime,
    project: Project,
    ticket: Ticket,
    spec: str,
    root: str,
    session_id: str | None = None,
) -> dict[str, Any]:
    """Give *ticket*'s running worker, session *session_id*, the repo *spec* names, mid-task.

    A repo link gets a fresh worktree of the host's clone on a branch of its own, and
    becomes the task's ``repository`` when it names none, so later work finds it; a task
    that names another repo keeps it, and the attach is refused. A folder inside *root*,
    the worker's own folder, is made if it's missing, for a new repo, with no clone; one
    that's already a git repo gets a worktree of its own instead, never used in place. The
    worktree and branch are recorded on the session, so a restart works there too.

    :raises ValueError: When *spec* won't do, with why in plain words.
    """
    spec = spec.strip()
    if not _repo_shaped(spec):
        folder = await resolve_local_folder(
            host_registry=host_registry, host_conn=host_conn, root=root, path=spec
        )
        attached: dict[str, Any] = {"path": folder, "branch": None, "repository": None}
        if await _is_git_repo(host_registry, host_conn, folder):
            made = await _worktree_of(host_registry, host_conn, folder, ticket, None)
            _record_worktree(
                factory, session_id, host_conn.host_id, made.worktree_path, made.branch
            )
            attached |= {"path": made.worktree_path, "branch": made.branch}
        clear_repository_ask(factory, project, ticket.id)
        return attached
    repo, reason = _parse(spec)
    if repo is None:
        raise ValueError(f"won't use that repo: {reason}")
    labeled = _label(ticket.labels)
    named = _parse(labeled)[0] if labeled is not None else None
    if named is not None and _spec(named) != _spec(repo):
        raise ValueError(
            f"the task already names {_spec(named)}; work in that one, or ask its person "
            "to change the task's repository"
        )
    clone, current = await cached_clone(
        host_registry=host_registry, host_conn=host_conn, repo=repo
    )
    made = await _worktree_of(
        host_registry,
        host_conn,
        clone,
        ticket,
        f"origin/{repo.branch}" if repo.branch else "origin/HEAD",
    )
    _record_worktree(factory, session_id, host_conn.host_id, made.worktree_path, made.branch)
    if labeled is None:
        _label_repository(factory, project, ticket.id, _spec(repo))
    if not current:
        note_on_task(factory, project, ticket.id, stale_clone_note(repo))
    clear_repository_ask(factory, project, ticket.id)
    return {
        "path": made.worktree_path,
        "branch": made.branch,
        "repository": _spec(repo),
        **({"note": stale_clone_note(repo)} if not current else {}),
    }


def _label_repository(
    factory: FactoryRuntime, project: Project, ticket_id: str, spec: str
) -> None:
    """Label *ticket_id*'s ``repository`` as *spec*, as the server's own write, when it
    has none."""
    from omnigent.factory.system_actors import WORKER_REPO_AGENT_ID
    from omnigent.factory.ticket_store import EventActor, TicketChange

    def edit(_project: Any, locked: Ticket, _latest: Any) -> TicketChange:
        # One a person set meanwhile stays.
        if any(label.get("key") == REPOSITORY_LABEL for label in locked.labels):
            return TicketChange()
        return TicketChange(labels=[*locked.labels, {"key": REPOSITORY_LABEL, "value": spec}])

    try:
        written = factory.tickets.edit_ticket(
            project.id, ticket_id, actor=EventActor(agent_id=WORKER_REPO_AGENT_ID), edit=edit
        )
    except Exception:
        _logger.warning("Couldn't label ticket %s's repo", ticket_id, exc_info=True)
        return
    if written is not None and written[1]:
        factory.ticket_events_written(written[0], written[1])
