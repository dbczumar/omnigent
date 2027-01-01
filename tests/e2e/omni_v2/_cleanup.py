"""Delete the throwaway sessions, projects, agents, and Omni Agents a run created.

Every run names its resources with a unique ``run_prefix``. Teardown deletes what
the run tracked and sweeps anything else that carries the prefix, so a crashed
run leaves nothing behind on a shared server. Omni Agents are purged directly,
which also removes the soft-deleted ones the active listing no longer shows.

Sweep leftovers from any server with::

    python -m tests.e2e.omni_v2._cleanup --base-url URL \
        --prefix e2e-v2-1a2b3c4d --email you@example.com
"""

from __future__ import annotations

import argparse
import json
import secrets
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

import httpx

RUN_PREFIX_ROOT = "e2e-v2"
_DELETE_OK = frozenset({200, 202, 204, 404})
# Sessions, projects, and agents a sweep may page through before giving up and reporting.
_MAX_SWEEP_PAGES = 100
_DELETE_PATHS = {
    "sessions": "/v1/sessions/{}",
    "projects": "/v1/projects/{}",
    "agents": "/v1/agents/{}",
}
# Omni Agents are removed by purge, not by the projects route. Purge accepts active and
# soft-deleted agents alike, and a 404 means the agent is already gone.
_OMNI_AGENT_KIND = "omni_agents"
_OMNI_AGENT_PURGE_OK = frozenset({204, 404})


@dataclass
class CleanupReport:
    """What teardown removed, swept, or failed to remove."""

    deleted: list[str] = field(default_factory=list)
    swept: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.failed


def new_run_prefix() -> str:
    """Return a fresh ``e2e-v2-<8hex>`` prefix that no other run shares."""
    return f"{RUN_PREFIX_ROOT}-{secrets.token_hex(4)}"


@dataclass
class ThrowawayRegistry:
    """Track created resources and delete them on exit, even after a failure.

    Use it as a context manager, or call :meth:`cleanup` directly. Cleanup is
    idempotent: resources that fail to delete stay tracked for a retry.
    """

    base_url: str
    headers: dict[str, str] = field(default_factory=dict)
    run_prefix: str = field(default_factory=new_run_prefix)
    session_ids: list[str] = field(default_factory=list)
    project_ids: list[str] = field(default_factory=list)
    agent_ids: list[str] = field(default_factory=list)
    omni_agent_ids: list[str] = field(default_factory=list)
    transport: httpx.BaseTransport | None = None
    timeout_s: float = 15.0

    def track_session(self, session_id: str) -> None:
        _track(self.session_ids, session_id)

    def track_project(self, project_id: str) -> None:
        _track(self.project_ids, project_id)

    def track_agent(self, agent_id: str) -> None:
        _track(self.agent_ids, agent_id)

    def track_omni_agent(self, agent_id: str) -> None:
        _track(self.omni_agent_ids, agent_id)

    def __enter__(self) -> ThrowawayRegistry:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.cleanup()

    def cleanup(self) -> CleanupReport:
        """Delete tracked and prefix-matched resources; never raises on a single failure."""
        report = CleanupReport()
        with self._client() as client:
            for kind, tracked in (
                ("sessions", self.session_ids),
                ("projects", self.project_ids),
                ("agents", self.agent_ids),
                (_OMNI_AGENT_KIND, self.omni_agent_ids),
            ):
                for item_id in list(tracked):
                    label = f"{kind}:{item_id}"
                    if _remove(client, kind, item_id):
                        report.deleted.append(label)
                        tracked.remove(item_id)
                    else:
                        report.failed.append(label)
            self._sweep(client, report)
        return report

    def _sweep(self, client: httpx.Client, report: CleanupReport) -> None:
        for kind, path, params in (
            (
                "sessions",
                "/v1/sessions",
                {"limit": 1000, "include_archived": "true", "kind": "any"},
            ),
            ("projects", "/v1/projects", {"limit": 200}),
            ("agents", "/v1/agents", {"scope": "user", "limit": 50}),
            (_OMNI_AGENT_KIND, "/v1/omni-agents", {}),
            # Soft-deleted Omni Agents are missing from the active listing, so sweep them too.
            (_OMNI_AGENT_KIND, "/v1/omni-agents/deleted", {}),
        ):
            for item in _list_items(client, path, params, report):
                if not _matches_prefix(item, self.run_prefix):
                    continue
                item_id = str(item["id"])
                label = f"{kind}:{item_id}"
                if _remove(client, kind, item_id):
                    report.swept.append(label)
                else:
                    report.failed.append(label)

    def _client(self) -> httpx.Client:
        return httpx.Client(
            base_url=self.base_url,
            headers=self.headers,
            transport=self.transport,
            timeout=self.timeout_s,
            trust_env=False,
        )


def _track(collection: list[str], item_id: str) -> None:
    if item_id not in collection:
        collection.append(item_id)


def _remove(client: httpx.Client, kind: str, item_id: str) -> bool:
    if kind == _OMNI_AGENT_KIND:
        return _delete_omni_agent(client, item_id)
    return _delete(client, _DELETE_PATHS[kind].format(item_id))


def _delete(client: httpx.Client, path: str) -> bool:
    try:
        return client.delete(path).status_code in _DELETE_OK
    except httpx.HTTPError:
        return False


def _delete_omni_agent(client: httpx.Client, agent_id: str) -> bool:
    """Purge an Omni Agent directly; purge also reaches soft-deleted agents, so no DELETE first."""
    try:
        status = client.post(f"/v1/omni-agents/{agent_id}/purge").status_code
    except httpx.HTTPError:
        return False
    return status in _OMNI_AGENT_PURGE_OK


def _list_items(
    client: httpx.Client, path: str, params: dict[str, Any], report: CleanupReport
) -> list[dict[str, Any]]:
    """Collect every page before the caller deletes anything, so deletes cannot shift a cursor."""
    items: list[dict[str, Any]] = []
    cursor: str | None = None
    for _ in range(_MAX_SWEEP_PAGES):
        query = dict(params, after=cursor) if cursor else params
        try:
            response = client.get(path, params=query)
            response.raise_for_status()
            payload = response.json()
        except (httpx.HTTPError, ValueError):
            report.failed.append(f"list:{path}")
            return items
        if not isinstance(payload, dict):
            report.failed.append(f"list:{path}")
            return items
        data = payload.get("data") or []
        items.extend(item for item in data if isinstance(item, dict) and "id" in item)
        cursor = payload.get("last_id")
        if not payload.get("has_more") or not cursor:
            return items
    report.failed.append(f"list:{path}")
    return items


def _matches_prefix(item: dict[str, Any], prefix: str) -> bool:
    for key in ("title", "name"):
        value = item.get(key)
        if isinstance(value, str) and value.startswith(prefix):
            return True
    return False


def _main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Sweep leaked throwaway E2E resources.")
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--prefix", required=True, help="Run prefix, e.g. e2e-v2-1a2b3c4d")
    parser.add_argument("--email", required=True, help="Owner identity sent as the auth header")
    parser.add_argument("--auth-header", default="X-Forwarded-Email")
    args = parser.parse_args(argv)
    if not args.prefix.startswith(RUN_PREFIX_ROOT):
        parser.error(f"prefix must start with {RUN_PREFIX_ROOT!r}")
    registry = ThrowawayRegistry(
        base_url=args.base_url,
        headers={args.auth_header: args.email},
        run_prefix=args.prefix,
    )
    report = registry.cleanup()
    print(json.dumps({"deleted": report.deleted, "swept": report.swept, "failed": report.failed}))
    return 0 if report.ok else 1


if __name__ == "__main__":
    sys.exit(_main())
