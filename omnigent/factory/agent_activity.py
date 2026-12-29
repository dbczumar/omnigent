"""An agent's recent activity, from its board: PRs merged and tickets done this month.

- **PRs merged** counts the board's merged-PR snapshot
  (:mod:`omnigent.factory.beta.pr_metrics`), the one the board's KPIs read: each PR
  its tickets or sessions linked that merged, dated by its merge. An Editor's
  refresh builds it, and so does :func:`refresh_if_stale`, so it can lag; with no
  finished snapshot the count is ``None``.
- **Tasks done** counts the board's tickets that entered an end stage this UTC month
  (:func:`omnigent.factory.tickets.list_tickets` with ``completed_since``).

Both are read for the board's owner, after the caller's own access to the agent was
checked, and kept for :data:`ACTIVITY_TTL_SECONDS` so listing agents stays cheap.
The beta package is imported inside each function, as in :mod:`agent_spend`.
"""

from __future__ import annotations

import contextvars
import datetime
import logging
import threading
import time
from typing import TYPE_CHECKING, Any

from cachetools import TTLCache

from omnigent.db.db_models import current_workspace_id

if TYPE_CHECKING:
    from omnigent.entities import Project
    from omnigent.factory.runtime import FactoryRuntime

_logger = logging.getLogger(__name__)

#: How long one board's activity is reused before it's read again.
ACTIVITY_TTL_SECONDS = 60
#: A merged-PR snapshot older than this is rebuilt in the background when it's read.
MERGED_PRS_STALE_SECONDS = 15 * 60
#: Most refresh steps one background rebuild runs.
REFRESH_STEPS_MAX = 200
#: Most merged-PR records one read counts; past it the count reads as "at least".
MERGED_PRS_READ_MAX = 2_000
#: Most finished-ticket pages one read takes.
DONE_PAGES_MAX = 5
#: Most background rebuilds one server runs at once; the rest wait for a later read.
REFRESHES_MAX = 4
_DONE_PAGE = 100
_CACHE_MAX = 1_024

# Keys carry the workspace: the same project id can exist in two workspaces.
_cache: TTLCache[tuple[int, str, int], dict[str, Any]] = TTLCache(
    maxsize=_CACHE_MAX, ttl=ACTIVITY_TTL_SECONDS
)
_cache_lock = threading.Lock()
_refreshing: set[tuple[int, str]] = set()
_refreshing_lock = threading.Lock()


def month_start(now: float) -> int:
    """Epoch seconds at the start of the current UTC month."""
    today = datetime.datetime.fromtimestamp(now, tz=datetime.UTC)
    return int(today.replace(day=1, hour=0, minute=0, second=0, microsecond=0).timestamp())


def _counted(count: int, more: bool, noun: str) -> str:
    return f"{count}{'+' if more else ''} {noun}{'' if count == 1 else 's'}"


def activity_summary(activity: dict[str, Any]) -> str:
    """One line for an agent entry, e.g. "7 PRs merged · 12 tasks done this month"."""
    parts = []
    if merged := activity.get("merged_prs"):
        parts.append(_counted(merged, bool(activity.get("merged_prs_more")), "PR") + " merged")
    if done := activity.get("tasks_done"):
        parts.append(_counted(done, bool(activity.get("tasks_done_more")), "task") + " done")
    return " · ".join(parts) + " this month" if parts else "No activity this month"


def _merged_prs(factory: FactoryRuntime, project_id: str, since: int) -> tuple[int | None, bool]:
    """PRs in the served merged-PR snapshot that merged at or after *since*, and
    whether more were left unread; ``None`` with no finished snapshot."""
    from omnigent.factory.beta import pr_metrics
    from omnigent.factory.beta.store import PAGE_MAX

    head = pr_metrics._refresh_status(
        factory.beta.get_doc(project_id, "merged_prs_refresh", "refresh")
    )
    if head is None or head.get("complete") is not True or not head.get("generation"):
        return None, False
    count, read, after = 0, 0, None
    while read < MERGED_PRS_READ_MAX:
        page = factory.beta.list_docs(
            project_id,
            "merged_prs",
            prefix=head["generation"] + ":",
            after=after,
            limit=PAGE_MAX,
        )
        read += len(page.items)
        for doc in page.items:
            item = pr_metrics._merged_pr(doc)
            if item is not None and (item["merged_at"] or 0) >= since:
                count += 1
        if page.next_cursor is None:
            return count, False
        after = page.next_cursor
    return count, True


def _tasks_done(factory: FactoryRuntime, project: Project, since: int) -> tuple[int, bool]:
    """Tickets on *project*'s board that finished at or after *since*, and whether
    more were left unread."""
    from omnigent.factory.access import FactoryCaller
    from omnigent.factory.tickets import list_tickets
    from omnigent.server.auth import LEVEL_MANAGE

    caller = FactoryCaller(user_id=project.user_id, project=project, level=LEVEL_MANAGE)
    count, after = 0, None
    for _ in range(DONE_PAGES_MAX):
        page = list_tickets(factory, caller, completed_since=since, after=after, limit=_DONE_PAGE)
        count += len(page["data"])
        after = page.get("next_cursor")
        if after is None:
            return count, False
    return count, True


def _refresh_merged_prs(factory: FactoryRuntime, project_id: str) -> None:
    from omnigent.factory.beta import pr_metrics

    project = factory.project(project_id, refresh_gate=False)
    if project is None:
        return
    for _ in range(REFRESH_STEPS_MAX):
        if pr_metrics.refresh(factory, project).get("building") is not True:
            return


def refresh_if_stale(factory: FactoryRuntime, project_id: str, *, now: float) -> bool:
    """Start rebuilding a missing or stale merged-PR snapshot in the background.

    Returns whether a rebuild started; one runs per project at a time, and Factory's
    lease keeps two servers from building the same one. A build that stopped partway
    (a restart, a rate limit) leaves its head marked building; once that mark is stale
    the next read resumes it from the lease's checkpoint.
    """
    from omnigent.factory.beta import pr_metrics

    if not factory.beta_open(project_id):
        return False
    doc = factory.beta.get_doc(project_id, "merged_prs_refresh", "refresh")
    head = pr_metrics._refresh_status(doc)
    if doc is not None and head is not None:
        if head.get("building") is True and now - doc.updated_at < MERGED_PRS_STALE_SECONDS:
            return False
        if (
            head.get("building") is not True
            and now - (head.get("refreshed_at") or 0) < MERGED_PRS_STALE_SECONDS
        ):
            return False
    key = (current_workspace_id(), project_id)
    with _refreshing_lock:
        if key in _refreshing or len(_refreshing) >= REFRESHES_MAX:
            return False
        _refreshing.add(key)
    context = contextvars.copy_context()

    def run() -> None:
        try:
            context.run(_refresh_merged_prs, factory, project_id)
        except Exception:
            _logger.warning("Couldn't refresh merged PRs for %s", project_id, exc_info=True)
        finally:
            with _refreshing_lock:
                _refreshing.discard(key)

    threading.Thread(target=run, name="omni-agent-merged-prs", daemon=True).start()
    return True


def agent_activity(
    factory: FactoryRuntime | None, project: Project, *, now: float | None = None
) -> dict[str, Any] | None:
    """The board's activity this month, or ``None`` where its board is off.

    ``merged_prs`` is ``None`` until a merged-PR snapshot has finished; a ``*_more``
    flag means the count stopped at its read cap.
    """
    if factory is None:
        return None
    now = time.time() if now is None else now
    since = month_start(now)
    key = (current_workspace_id(), project.id, since)
    with _cache_lock:
        cached = _cache.get(key)
    if cached is not None:
        return cached
    try:
        if not factory.beta_open(project.id):
            return None
        merged, merged_more = _merged_prs(factory, project.id, since)
        done, done_more = _tasks_done(factory, project, since)
    except Exception:
        # Activity decorates an entry; a failed read never hides the agent.
        _logger.warning("Couldn't read activity for %s", project.id, exc_info=True)
        return None
    activity: dict[str, Any] = {
        "merged_prs": merged,
        "merged_prs_more": merged_more,
        "tasks_done": done,
        "tasks_done_more": done_more,
        "since": since,
    }
    activity["summary"] = activity_summary(activity)
    try:
        refresh_if_stale(factory, project.id, now=now)
    except Exception:
        _logger.warning("Couldn't start a merged-PR refresh for %s", project.id, exc_info=True)
    with _cache_lock:
        _cache[key] = activity
    return activity


def clear_cache() -> None:
    """Forget cached activity, for tests and after a board changes under a reader."""
    with _cache_lock:
        _cache.clear()
