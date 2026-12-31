"""Live state and CI of GitHub pull requests, read-only and briefly cached.

Feeds the status pills on a Factory ticket's pull request links. Reads use the
viewer's own connected GitHub account when they have one, then GitHub's public API
without credentials, and each account's results are cached apart, so nobody sees
a status read with someone else's credentials. Unreadable PRs carry an unavailable
marker rather than disappearing from a partial answer.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Awaitable, Callable, Sequence
from typing import Any
from urllib.parse import quote
from weakref import WeakValueDictionary

import httpx
from cachetools import LRUCache

from omnigent.connections import usable_token
from omnigent.db.workspace_cache import WorkspaceScopedCache
from omnigent.server import provider_reads
from omnigent.server.auth import RESERVED_USER_LOCAL
from omnigent.server.provider_reads import (
    READ_DEADLINE_S,
    Answer,
    ProviderReadError,
    rate_limit_pause_s,
)

#: How long an account's read is reused: a glance, not a feed.
CACHE_TTL_S = 60.0
#: Reads without credentials share the server's small hourly allowance, so they last longer.
PUBLIC_CACHE_TTL_S = 300.0
#: Cache scope of reads made without credentials, which every viewer may share.
PUBLIC_SCOPE = "public"
_CONCURRENT_READS = 4
_logger = logging.getLogger(__name__)
API_BASE = "https://api.github.com/"
#: The media type GitHub's REST API answers in.
ACCEPT = "application/vnd.github+json"
# GitHub's owner and repository names; a dot-only name would leave the repository's path.
_PR_URL = re.compile(
    r"^https://github\.com/(?P<owner>[A-Za-z0-9][A-Za-z0-9-]*)/(?P<repo>(?!\.+/)[A-Za-z0-9_.-]+)"
    r"/pull/(?P<number>[1-9][0-9]*)$"
)
_SHA = re.compile(r"^[0-9a-f]{40}(?:[0-9a-f]{24})?$")
# Any other conclusion of a completed run, including ones GitHub adds later, is a failure.
_PASSING_CONCLUSIONS = frozenset({"success", "neutral", "skipped"})
_FAILED_STATES = frozenset({"failure", "error"})
_NO_CHECKS = {"failing": 0, "pending": 0, "total": 0, "partial": False}
# Reads a token may not see are retried without one; errors and rate limits aren't.
_INACCESSIBLE = frozenset({"denied", "not_found"})

_cache: WorkspaceScopedCache[tuple[str, str], tuple[float, dict[str, Any] | None]] = (
    WorkspaceScopedCache(lambda: LRUCache(maxsize=4096))
)
_status_locks: WorkspaceScopedCache[tuple[asyncio.AbstractEventLoop, str, str], asyncio.Lock] = (
    WorkspaceScopedCache(WeakValueDictionary)
)
#: How long an account's merge-check reads stop after GitHub refuses its token.
ACCOUNT_PAUSE_S = 900.0
#: Settled PRs remembered so merge checks never read them again; about 100 bytes each.
SETTLED_MAX = 4096
# Until when each account's merge-check reads are paused, on the caller's clock.
_account_paused_until: WorkspaceScopedCache[str, float] = WorkspaceScopedCache(
    lambda: LRUCache(maxsize=4096)
)
# PRs closed unmerged or merged long ago, whose state a merge check no longer needs.
_settled: WorkspaceScopedCache[str, bool] = WorkspaceScopedCache(
    lambda: LRUCache(maxsize=SETTLED_MAX)
)
# Until when GitHub has refused the server's reads without credentials, in epoch seconds.
# The allowance is the server's own, whichever workspace spent it.
_public_paused_until = 0.0

#: Most changed files a PR's file list shows; GitHub lists them 100 to a page.
PR_FILES_MAX = 300
_FILES_PAGE = 100
# GitHub's other file statuses (copied, changed, unchanged) read as modified.
_FILE_STATUSES = {"added": "added", "removed": "removed", "renamed": "renamed"}
_files_cache: WorkspaceScopedCache[tuple[str, str], tuple[float, dict[str, Any]]] = (
    WorkspaceScopedCache(lambda: LRUCache(maxsize=512))
)

#: Reads one GitHub REST path, raising :class:`ProviderReadError` when it can't.
Fetch = Callable[[str], Awaitable[Any]]


def is_github_pull_request(url: str) -> bool:
    """Whether *url* is a GitHub pull request this module can read."""
    return _PR_URL.match(url) is not None


# A pull request's page or one of its tabs, as an item may link it.
_PR_PAGE_URL = re.compile(
    r"^(?P<url>https://github\.com/[A-Za-z0-9][A-Za-z0-9-]*/(?!\.+/)[A-Za-z0-9_.-]+"
    r"/pull/[1-9][0-9]*)(?:[/?#].*)?$"
)


def canonical_pull_request_url(url: str) -> str | None:
    """The ``https://github.com/<owner>/<repo>/pull/<n>`` URL of the pull request whose page,
    or one of whose tabs, *url* is; ``None`` for any other link."""
    match = _PR_PAGE_URL.match(url)
    return match["url"] if match and is_github_pull_request(match["url"]) else None


def pull_request_parts(url: str) -> tuple[str, str, int] | None:
    """*url*'s ``(owner, repo, number)``, or ``None`` when it isn't a GitHub pull request."""
    match = _PR_URL.match(url)
    return (match["owner"], match["repo"], int(match["number"])) if match else None


async def viewer_credential(app_state: Any, user_id: str | None) -> tuple[str, str | None]:
    """The cache scope and token for reads as *user_id*'s connected GitHub account.

    The stored token is used as it is and never refreshed here. Without the server's
    GitHub integration, a connection or an unexpired token, reads go without
    credentials under :data:`PUBLIC_SCOPE`.

    :returns: ``(scope, token)``; *token* is ``None`` for unauthenticated reads.
    """
    if getattr(app_state, "github_store", None) is None:
        return PUBLIC_SCOPE, None
    return await asyncio.to_thread(viewer_credential_blocking, app_state, user_id)


def viewer_credential_blocking(app_state: Any, user_id: str | None) -> tuple[str, str | None]:
    """:func:`viewer_credential`, reading the stored connection on the calling thread."""
    store = getattr(app_state, "github_store", None)
    if store is None:
        return PUBLIC_SCOPE, None
    user = user_id if user_id is not None else RESERVED_USER_LOCAL
    connection = store.get(user, with_tokens=True)
    if connection is None:
        return PUBLIC_SCOPE, None
    usable = usable_token(
        connection, user_id=user, provider="github", account_id=connection.github_user_id
    )
    return usable if isinstance(usable, tuple) else (PUBLIC_SCOPE, None)


def _pause_public(headers: httpx.Headers) -> None:
    global _public_paused_until
    now = time.time()
    pause = rate_limit_pause_s(headers, epoch_now=now, fallback_s=PUBLIC_CACHE_TTL_S)
    _public_paused_until = max(_public_paused_until, now + pause)


def account_paused(scope: str, now: float) -> bool:
    """Whether merge checks for *scope*'s account are paused at *now*."""
    return now < _account_paused_until.get(scope, float("-inf"))


def _pause_account(scope: str, headers: httpx.Headers, now: float) -> None:
    pause = rate_limit_pause_s(headers, epoch_now=time.time(), fallback_s=ACCOUNT_PAUSE_S)
    pause = max(pause, ACCOUNT_PAUSE_S)  # The headers may lengthen the pause, never shorten it.
    _account_paused_until[scope] = max(_account_paused_until.get(scope, now), now + pause)


def is_settled(url: str) -> bool:
    """Whether *url* last read as closed unmerged or merged long ago."""
    return _settled.get(url, False)


def mark_settled(url: str) -> None:
    """Remember that a merge check never needs to read *url* again."""
    _settled[url] = True


def _client_fetch(
    client: httpx.AsyncClient,
    token: str | None,
    *,
    scope: str,
    public_fallback: bool = True,
    paused_scope: str | None = None,
    now: Callable[[], float] = time.monotonic,
) -> Fetch:
    """Read paths as *token*'s account, then without credentials when it can't see them.

    Rate limits pause authenticated reads under *scope* across batches.
    With *public_fallback* off, it never reads without credentials. With *paused_scope*,
    a 403 or 429 on the token pauses that account's reads for :data:`ACCOUNT_PAUSE_S`,
    or longer when the answer's rate-limit headers ask for it.
    """
    accept = {"Accept": ACCEPT}
    reads = asyncio.Semaphore(_CONCURRENT_READS)

    async def get(path: str, headers: dict[str, str], *, public: bool) -> Answer | None:
        async with reads:
            # Checked as each read starts, so reads queued behind a refused one don't go out.
            if public and time.time() < _public_paused_until:
                raise ProviderReadError(path, reason="rate_limited")
            if not public and paused_scope is not None and account_paused(paused_scope, now()):
                raise ProviderReadError(path, reason="rate_limited")
            answer = await provider_reads.send(
                client, path, headers=headers, scope=None if public else scope, now=now
            )
        if answer is None:
            return None
        if public and answer.outcome == "rate_limited":
            _pause_public(answer.headers)
        if not public and paused_scope is not None and answer.status in (403, 429):
            _pause_account(paused_scope, answer.headers, now())
        return answer

    async def fetch(path: str) -> Any:
        if token:
            authorized = {**accept, "Authorization": f"Bearer {token}"}
            answer = await get(path, authorized, public=False)
            # Not seeing it, unlike a rate limit or error, is worth a read without credentials.
            if answer is None or answer.outcome not in _INACCESSIBLE or not public_fallback:
                return _json(answer, path)
        elif not public_fallback:
            raise ProviderReadError(path, reason="inaccessible")
        return _json(await get(path, accept, public=True), path)

    return fetch


def _json(answer: Answer | None, path: str) -> Any:
    if answer is None or answer.outcome != "ok":
        reason = "provider_error"
        if answer is not None and answer.outcome == "rate_limited":
            reason = "rate_limited"
        elif answer is not None and answer.outcome in _INACCESSIBLE:
            reason = "inaccessible"
        not_found = answer is not None and answer.outcome == "not_found"
        raise ProviderReadError(path, reason=reason, not_found=not_found)
    return answer.body


async def _checks(owner: str, repo: str, sha: str, fetch: Fetch) -> tuple[dict[str, Any], bool]:
    """Bucket the head commit's check runs and commit statuses into failing / pending / total."""
    runs, combined = await asyncio.gather(
        fetch(f"repos/{owner}/{repo}/commits/{sha}/check-runs?per_page=100"),
        fetch(f"repos/{owner}/{repo}/commits/{sha}/status?per_page=100"),
        return_exceptions=True,
    )
    failing = pending = total = 0
    partial = False
    read_any = False
    try:
        if isinstance(runs, BaseException):
            raise runs
        listed = runs.get("check_runs") or []
        read_any = True
        partial = int(runs.get("total_count") or 0) > len(listed)
        for run in listed:
            total += 1
            if run.get("status") != "completed":
                pending += 1
            elif run.get("conclusion") not in _PASSING_CONCLUSIONS:
                failing += 1
    except (ProviderReadError, AttributeError, TypeError, ValueError):
        partial = True
    try:
        if isinstance(combined, BaseException):
            raise combined
        statuses = combined.get("statuses") or []
        read_any = True
        status_failing = status_pending = 0
        for status in statuses:
            total += 1
            if status.get("state") == "pending":
                status_pending += 1
            elif status.get("state") in _FAILED_STATES:
                status_failing += 1
        failing += status_failing
        pending += status_pending
        listed_total = int(combined.get("total_count") or 0)
        # A page short of the total, or an overall state its entries don't explain, hides
        # a status: GitHub reports "pending" for none at all, so only returned entries count.
        overall = combined.get("state")
        partial = partial or listed_total > len(statuses)
        if statuses and (
            (overall in _FAILED_STATES and not status_failing)
            or (overall == "pending" and not status_pending)
        ):
            partial = True
    except (ProviderReadError, AttributeError, TypeError, ValueError):
        partial = True
    checks = {"failing": failing, "pending": pending, "total": total, "partial": partial}
    return checks, read_any


def _merge_state(pr: dict[str, Any]) -> str | None:
    # A draft reports ``mergeable_state`` "draft" even with conflicts; ``mergeable`` still says so.
    if pr.get("mergeable") is False:
        return "DIRTY"
    mergeable = pr.get("mergeable_state")
    return mergeable.upper() if isinstance(mergeable, str) else None


async def _read_status(url: str, fetch: Fetch, *, checks: bool = True) -> dict[str, Any] | None:
    match = _PR_URL.match(url)
    if match is None:
        return None
    owner, repo, number = match["owner"], match["repo"], match["number"]
    try:
        pr = await fetch(f"repos/{owner}/{repo}/pulls/{number}")
    except ProviderReadError as exc:
        return {"url": url, "availability": "unavailable", "reason": exc.reason}
    if not isinstance(pr, dict) or pr.get("state") not in ("open", "closed"):
        return {"url": url, "availability": "unavailable", "reason": "provider_error"}
    state = "MERGED" if pr.get("merged_at") else "OPEN" if pr["state"] == "open" else "CLOSED"
    head = pr.get("head")
    sha = head.get("sha") if isinstance(head, dict) else None
    if checks and state == "OPEN" and isinstance(sha, str) and _SHA.match(sha):
        found, supported = await _checks(owner, repo, sha, fetch)
    else:
        found, supported = dict(_NO_CHECKS), state != "OPEN"
    status = {
        "url": url,
        "state": state,
        "is_draft": pr.get("draft") is True,
        "merge_state_status": _merge_state(pr),
        "checks_supported": supported,
        "checks": found,
    }
    if not checks:
        merged_at = pr.get("merged_at")
        status["merged_at"] = merged_at if isinstance(merged_at, str) else None
        # Public only when GitHub says so; a missing field counts as private.
        base = pr.get("base")
        repo = base.get("repo") if isinstance(base, dict) else None
        status["public"] = isinstance(repo, dict) and repo.get("private") is False
        status["head_sha"] = sha if isinstance(sha, str) and _SHA.match(sha) else None
        merge = pr.get("merge_commit_sha") if state == "MERGED" else None
        status["merge_commit_sha"] = (
            merge if isinstance(merge, str) and _SHA.match(merge) else None
        )
    return status


async def _status(
    url: str, scope: str, fetch: Fetch, now: Callable[[], float], slots: asyncio.Semaphore
) -> dict[str, Any] | None:
    cached = _cache.get((scope, url))
    if cached is not None and cached[0] > now():
        return cached[1]
    lock_key = (asyncio.get_running_loop(), scope, url)
    async with _status_locks.setdefault(lock_key, asyncio.Lock()):
        cached = _cache.get((scope, url))
        if cached is not None and cached[0] > now():
            return cached[1]
        # A few PRs at a time, each through its CI, so the first ones finish before the deadline.
        async with slots:
            status = await _read_status(url, fetch)
        current = now()
        # Drop expired entries so the cache holds only PRs viewed in the last few minutes.
        for key, (expires, _) in _cache.items():
            if expires <= current:
                _cache.pop(key, None)
        if status is not None and (
            status.get("availability") != "unavailable" or status.get("reason") == "inaccessible"
        ):
            ttl = PUBLIC_CACHE_TTL_S if scope == PUBLIC_SCOPE else CACHE_TTL_S
            _cache[(scope, url)] = (current + ttl, status)
        return status


async def pull_request_statuses(
    urls: Sequence[str],
    *,
    scope: str,
    token: str | None = None,
    fetch: Fetch | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    now: Callable[[], float] = time.monotonic,
    deadline_s: float = READ_DEADLINE_S,
    checks: bool = True,
    public_fallback: bool = True,
    pause_account: bool = False,
) -> list[dict[str, Any]]:
    """The live status or unavailability of each GitHub PR at *urls*, in order.

    With *checks* off, each PR costs one read, reports no CI, and bypasses the cache
    so the ticket page never sees a status without its checks.

    Successful and inaccessible statuses are cached under *scope*:
    :data:`CACHE_TTL_S` for an account's reads, :data:`PUBLIC_CACHE_TTL_S` for reads
    without credentials. Concurrent misses share a cache fill; transient failures
    remain uncached. Reads still going at *deadline_s* stop uncached and report that
    they timed out.

    :param urls: Canonical ``https://github.com/<owner>/<repo>/pull/<n>`` URLs; others
        have no status.
    :param scope: Whose reads these are: :data:`PUBLIC_SCOPE`, or the account *token* is.
    :param token: The viewer's GitHub token, from :func:`viewer_credential`.
    :param fetch: Reads one REST path; defaults to the GitHub API as *token*, then
        without credentials.
    :param transport: The GitHub API's HTTP transport (tests); ``None`` uses the network.
    :param deadline_s: Longest the whole batch reads, in seconds.
    :param public_fallback: Whether the default fetch may retry without credentials.
    :param pause_account: Whether a 403 or 429 on *token* pauses *scope*'s reads, on
        the *now* clock; see :func:`account_paused`.
    """
    if not urls:
        return []
    if fetch is None:
        async with provider_reads.client(API_BASE, transport=transport) as client:
            return await pull_request_statuses(
                urls,
                scope=scope,
                fetch=_client_fetch(
                    client,
                    token,
                    scope=scope,
                    public_fallback=public_fallback,
                    paused_scope=scope if pause_account else None,
                    now=now,
                ),
                now=now,
                deadline_s=deadline_s,
                checks=checks,
            )
    statuses: list[dict[str, Any] | None] = [
        {"url": url, "availability": "unavailable", "reason": "timeout"}
        if is_github_pull_request(url)
        else None
        for url in urls
    ]
    slots = asyncio.Semaphore(_CONCURRENT_READS)

    async def read(index: int, url: str) -> None:
        if checks:
            statuses[index] = await _status(url, scope, fetch, now, slots)
            return
        async with slots:
            statuses[index] = await _read_status(url, fetch, checks=False)

    deadline = asyncio.timeout(deadline_s)
    try:
        async with deadline, asyncio.TaskGroup() as reads:
            for index, url in enumerate(urls):
                reads.create_task(read(index, url))
    except TimeoutError:
        if not deadline.expired():
            raise
    return [status for status in statuses if status is not None]


async def _read_files(url: str, fetch: Fetch) -> tuple[dict[str, Any], bool]:
    """The PR's files, and whether the answer may be cached."""
    match = _PR_URL.match(url)
    if match is None:
        return {"url": url, "availability": "unavailable", "reason": "unsupported_host"}, False
    path = f"repos/{match['owner']}/{match['repo']}/pulls/{match['number']}/files"
    files: list[dict[str, Any]] = []
    for page in range(1, PR_FILES_MAX // _FILES_PAGE + 1):
        try:
            entries = await fetch(f"{path}?per_page={_FILES_PAGE}&page={page}")
        except ProviderReadError as exc:
            if page > 1:
                # Keep what was read; a later try can read the rest.
                return {"url": url, "files": files, "truncated": True}, False
            failed = {"url": url, "availability": "unavailable", "reason": exc.reason}
            return failed, exc.reason == "inaccessible"
        if not isinstance(entries, list):
            failed = {"url": url, "availability": "unavailable", "reason": "provider_error"}
            return failed, False
        for entry in entries:
            name = entry.get("filename") if isinstance(entry, dict) else None
            if not isinstance(name, str) or not name:
                continue
            previous = entry.get("previous_filename")
            files.append(
                {
                    "path": name,
                    "status": _FILE_STATUSES.get(str(entry.get("status")), "modified"),
                    "additions": _count(entry.get("additions")),
                    "deletions": _count(entry.get("deletions")),
                    "previous_path": previous if isinstance(previous, str) else None,
                }
            )
        if len(entries) < _FILES_PAGE:
            return {"url": url, "files": files, "truncated": False}, True
    # Every page the cap allows was full, so GitHub may list more.
    return {"url": url, "files": files, "truncated": True}, True


def _count(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


async def pull_request_files(
    url: str,
    *,
    scope: str,
    token: str | None = None,
    fetch: Fetch | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    now: Callable[[], float] = time.monotonic,
    deadline_s: float = READ_DEADLINE_S,
) -> dict[str, Any]:
    """The files the GitHub PR at *url* changes, at most :data:`PR_FILES_MAX`, or why not.

    Reads go as *token*'s account, then without credentials, like statuses, and are
    cached under *scope* for as long. ``truncated`` says GitHub may list more files.
    """
    cached = _files_cache.get((scope, url))
    if cached is not None and cached[0] > now():
        return cached[1]
    if fetch is None:
        async with provider_reads.client(API_BASE, transport=transport) as client:
            return await pull_request_files(
                url,
                scope=scope,
                fetch=_client_fetch(client, token, scope=scope, now=now),
                now=now,
                deadline_s=deadline_s,
            )
    try:
        async with asyncio.timeout(deadline_s):
            files, cacheable = await _read_files(url, fetch)
    except TimeoutError:
        return {"url": url, "availability": "unavailable", "reason": "timeout"}
    if cacheable:
        ttl = PUBLIC_CACHE_TTL_S if scope == PUBLIC_SCOPE else CACHE_TTL_S
        _files_cache[(scope, url)] = (now() + ttl, files)
    return files


#: How long a PR's title is reused. Titles name a task once, so they rarely need a fresh read,
#: and reads without credentials share a small hourly allowance.
TITLE_CACHE_TTL_S = 3600.0
#: Longest a task's title waits on GitHub before its item's own words name it instead.
TITLE_DEADLINE_S = 3.0
_titles_cache: WorkspaceScopedCache[tuple[str, str], tuple[float, str]] = WorkspaceScopedCache(
    lambda: LRUCache(maxsize=1024)
)


async def pull_request_title(url: str, fetch: Fetch) -> str | None:
    """The title GitHub has for the PR at *url*, or ``None`` when it can't be read."""
    parts = pull_request_parts(url)
    if parts is None:
        return None
    owner, repo, number = parts
    try:
        pr = await fetch(f"repos/{owner}/{repo}/pulls/{number}")
    except ProviderReadError:
        return None
    title = pr.get("title") if isinstance(pr, dict) else None
    title = " ".join(title.split()) if isinstance(title, str) else ""
    return title or None


async def pull_request_titles(
    urls: Sequence[str],
    *,
    scope: str,
    token: str | None = None,
    fetch: Fetch | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    now: Callable[[], float] = time.monotonic,
    deadline_s: float = TITLE_DEADLINE_S,
) -> dict[str, str]:
    """The titles of the GitHub PRs at *urls* that could be read by *deadline_s*.

    Reads go as *token*'s account, then without credentials, like statuses. Only titles
    read are cached, under *scope*, for :data:`TITLE_CACHE_TTL_S`.
    """
    titles: dict[str, str] = {}
    unread: list[str] = []
    for url in dict.fromkeys(urls):
        cached = _titles_cache.get((scope, url))
        if cached is not None and cached[0] > now():
            titles[url] = cached[1]
        elif is_github_pull_request(url):
            unread.append(url)
    if not unread:
        return titles
    if fetch is None:
        async with provider_reads.client(API_BASE, transport=transport) as client:
            read = await pull_request_titles(
                unread,
                scope=scope,
                fetch=_client_fetch(client, token, scope=scope, now=now),
                now=now,
                deadline_s=deadline_s,
            )
        return titles | read

    async def read_one(url: str) -> None:
        title = await pull_request_title(url, fetch)
        if title is not None:
            titles[url] = title
            _titles_cache[(scope, url)] = (now() + TITLE_CACHE_TTL_S, title)

    deadline = asyncio.timeout(deadline_s)
    try:
        async with deadline, asyncio.TaskGroup() as reads:
            for url in unread:
                reads.create_task(read_one(url))
    except TimeoutError:
        if not deadline.expired():
            raise
    return titles


def read_pull_request_titles(
    app_state: Any,
    urls: Sequence[str],
    user_id: str | None,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    deadline_s: float = TITLE_DEADLINE_S,
) -> dict[str, str]:
    """:func:`pull_request_titles` as *user_id*'s connected GitHub account, else without
    credentials; whatever can't be read by *deadline_s*, or fails, is left out.

    Each link to a pull request's page or one of its tabs is read as that pull request, and
    keyed as given. Blocks its thread for about *deadline_s*, so it's for worker threads:
    called on one running an event loop, it reads nothing rather than stall that loop.
    """
    canonical = {url: found for url in urls if (found := canonical_pull_request_url(url))}
    if not canonical:
        return {}
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        pass
    else:
        return {}
    started = time.monotonic()
    try:
        # Read here rather than on the loop's executor, which a hung read would hold open.
        scope, token = viewer_credential_blocking(app_state, user_id)
        remaining = deadline_s - (time.monotonic() - started)
        if remaining <= 0:
            return {}
        titles = asyncio.run(
            pull_request_titles(
                list(dict.fromkeys(canonical.values())),
                scope=scope,
                token=token,
                transport=transport,
                deadline_s=remaining,
            )
        )
    except Exception:
        _logger.warning("couldn't read pull request titles", exc_info=True)
        return {}
    return {url: titles[found] for url, found in canonical.items() if found in titles}


#: A branch read's outcome: its head commit, "deleted", or ``None`` when it couldn't be read.
BranchHead = str | None
BRANCH_DELETED = "deleted"


async def _read_branch_head(owner: str, repo: str, branch: str, fetch: Fetch) -> BranchHead:
    try:
        found = await fetch(f"repos/{owner}/{repo}/branches/{quote(branch, safe='')}")
    except ProviderReadError as exc:
        if not exc.not_found:
            return None
        # A missing branch on a repository that reads fine was deleted; else it's unknown.
        try:
            await fetch(f"repos/{owner}/{repo}")
        except ProviderReadError:
            return None
        return BRANCH_DELETED
    commit = found.get("commit") if isinstance(found, dict) else None
    sha = commit.get("sha") if isinstance(commit, dict) else None
    return sha.lower() if isinstance(sha, str) and _SHA.match(sha.lower()) else None


async def branch_heads(
    branches: Sequence[tuple[str, str, str]],
    *,
    scope: str,
    token: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    now: Callable[[], float] = time.monotonic,
    deadline_s: float = READ_DEADLINE_S,
) -> dict[tuple[str, str, str], BranchHead]:
    """The head commit of each ``(owner, repo, branch)``, read once each, uncached.

    Reads go as *token*'s account, then without credentials when it can't see the repository.
    A branch that can't be read this time, by a failure, a rate limit or the deadline, maps to
    ``None``; one whose repository reads fine without it maps to :data:`BRANCH_DELETED`.
    """
    heads: dict[tuple[str, str, str], BranchHead] = dict.fromkeys(branches)
    if not heads:
        return heads
    async with provider_reads.client(API_BASE, transport=transport) as client:
        fetch = _client_fetch(client, token, scope=scope, now=now)

        async def read(key: tuple[str, str, str]) -> None:
            heads[key] = await _read_branch_head(*key, fetch)

        deadline = asyncio.timeout(deadline_s)
        try:
            async with deadline, asyncio.TaskGroup() as reads:
                for key in heads:
                    reads.create_task(read(key))
        except TimeoutError:
            if not deadline.expired():
                raise
    return heads


#: GitHub's answers for how a head relates to an earlier commit.
COMPARE_STATUSES = frozenset({"ahead", "behind", "identical", "diverged"})
#: GitHub has no such comparison: it doesn't know the base commit, or the two share no history.
COMPARE_UNKNOWN = "unknown"


async def _read_comparison(
    owner: str, repo: str, base: str, head: str, fetch: Fetch
) -> str | None:
    try:
        # Only a compare's first page lists the changed files, which a long range can push past
        # the response size cap; every page carries the status.
        found = await fetch(
            f"repos/{owner}/{repo}/compare/{quote(base, safe='')}...{quote(head, safe='')}"
            "?per_page=1&page=2"
        )
    except ProviderReadError as exc:
        return COMPARE_UNKNOWN if exc.not_found else None
    status = found.get("status") if isinstance(found, dict) else None
    return status if status in COMPARE_STATUSES else None


async def commit_comparisons(
    pairs: Sequence[tuple[str, str, str, str]],
    *,
    scope: str,
    token: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    now: Callable[[], float] = time.monotonic,
    deadline_s: float = READ_DEADLINE_S,
) -> dict[tuple[str, str, str, str], str | None]:
    """How each ``(owner, repo, base, head)``'s *head* relates to *base*, read once each.

    The value is GitHub's compare status: ``"ahead"`` when *head* descends from *base*, or
    ``COMPARE_UNKNOWN`` when GitHub has no such comparison. A pair that can't be read this
    time maps to ``None``.
    """
    statuses: dict[tuple[str, str, str, str], str | None] = dict.fromkeys(pairs)
    if not statuses:
        return statuses
    async with provider_reads.client(API_BASE, transport=transport) as client:
        fetch = _client_fetch(client, token, scope=scope, now=now)

        async def read(key: tuple[str, str, str, str]) -> None:
            statuses[key] = await _read_comparison(*key, fetch)

        deadline = asyncio.timeout(deadline_s)
        try:
            async with deadline, asyncio.TaskGroup() as reads:
                for key in statuses:
                    reads.create_task(read(key))
        except TimeoutError:
            if not deadline.expired():
                raise
    return statuses


def clear_cache() -> None:
    """Forget cached statuses and any rate-limit pause (tests)."""
    global _public_paused_until
    _cache.clear()
    _files_cache.clear()
    _titles_cache.clear()
    _status_locks.clear()
    _account_paused_until.clear()
    provider_reads.clear_pauses()
    _settled.clear()
    _public_paused_until = 0.0
