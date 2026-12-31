"""The work sources an Omni Agent checks for its owner: pull requests, chat, calendar and mail.

Each source reads through what the server already has: the owner's GitHub connection
and the MCP services the operator listed that the owner has connected, GitHub's among
them. Nothing here adds a credential. A source with no way in says so, with how to
connect it, so the agent can name it instead of quietly skipping it.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

import httpx

from omnigent.server import provider_reads
from omnigent.server.auth import RESERVED_USER_LOCAL
from omnigent.server.github_pr_status import ACCEPT, API_BASE, viewer_credential

_logger = logging.getLogger(__name__)

#: Pull requests read per check; the summary lists the newest first.
PULL_REQUESTS_MAX = 20
#: The search that finds open pull requests waiting on the viewer's review.
REVIEW_QUERY = "is:open is:pr review-requested:@me archived:false"


@dataclass(frozen=True)
class _ChatSource:
    """A source read through an MCP service whose id or title names it."""

    id: str
    name: str
    looks_for: str
    keywords: tuple[str, ...]


_GITHUB_ID = "github"
_GITHUB_NAME = "GitHub"
_GITHUB_LOOKS_FOR = "open pull requests waiting on your review"
_MCP_SOURCES = (
    _ChatSource("slack", "Slack", "messages that ask something of you", ("slack",)),
    _ChatSource(
        "calendar",
        "Calendar",
        "invites waiting on your reply and meetings that need prep",
        ("calendar",),
    ),
    # Review requests on code hosts the GitHub connection can't read arrive as mail.
    _ChatSource(
        "gmail",
        "Gmail",
        "review requests from any code host and mail that asks something of you",
        ("gmail", "google mail", "google-mail"),
    ),
)
#: Said in the summary, as the GitHub connection reads only github.com.
_GITHUB_HOST_NOTE = (
    "This server's GitHub connection reads only github.com: review requests on other code "
    "hosts arrive as mail, so look for them in Gmail."
)
#: Where the person connects each kind of account, as the Settings nav names it.
_GITHUB_SETTINGS = "Settings › Sandbox Integrations"
_MCP_SETTINGS = "Settings › MCP"


def _source(
    source_id: str,
    name: str,
    looks_for: str,
    *,
    connected: bool,
    via: str | None = None,
    how_to_connect: str | None = None,
) -> dict[str, Any]:
    return {
        "id": source_id,
        "name": name,
        "looks_for": looks_for,
        "connected": connected,
        "via": via,
        "how_to_connect": how_to_connect,
    }


async def _github(
    app_state: Any, owner: str, *, read_items: bool, transport: httpx.AsyncBaseTransport | None
) -> dict[str, Any]:
    # A scheduled run reads a catalog service only when its automation lists the id, so
    # the id goes in `via`.
    try:
        service = await asyncio.to_thread(_connected_service, app_state, owner, (_GITHUB_ID,))
    except Exception:  # A broken MCP token store leaves the GitHub connection.
        _logger.exception("Omni couldn't check the GitHub MCP service")
        service = None
    through = f"the {service.title} MCP service ({service.id})" if service else None
    if getattr(app_state, "github_store", None) is None:
        if through is not None:
            return _source(
                _GITHUB_ID, _GITHUB_NAME, _GITHUB_LOOKS_FOR, connected=True, via=through
            )
        return _source(
            _GITHUB_ID,
            _GITHUB_NAME,
            _GITHUB_LOOKS_FOR,
            connected=False,
            how_to_connect=(
                "This server has no GitHub connection set up. A GitHub CLI signed in on "
                "Omni's host works instead (`gh auth login`)."
            ),
        )
    try:
        scope, token = await viewer_credential(app_state, owner)
    except Exception:
        if through is None:
            raise
        # A broken GitHub connection still leaves the MCP service to read through.
        _logger.exception("Omni couldn't check the GitHub connection")
        return _source(_GITHUB_ID, _GITHUB_NAME, _GITHUB_LOOKS_FOR, connected=True, via=through)
    if token is None:
        if through is not None:
            return _source(
                _GITHUB_ID, _GITHUB_NAME, _GITHUB_LOOKS_FOR, connected=True, via=through
            )
        return _source(
            _GITHUB_ID,
            _GITHUB_NAME,
            _GITHUB_LOOKS_FOR,
            connected=False,
            how_to_connect=f"Connect GitHub in {_GITHUB_SETTINGS}.",
        )
    via = "your GitHub connection" + (f" and {through}" if through else "")
    source = _source(_GITHUB_ID, _GITHUB_NAME, _GITHUB_LOOKS_FOR, connected=True, via=via)
    if read_items:
        source["items"], source["error"] = await _review_requests(scope, token, transport)
    return source


async def _review_requests(
    scope: str, token: str, transport: httpx.AsyncBaseTransport | None
) -> tuple[list[dict[str, Any]], str | None]:
    """The open pull requests waiting on the token's account, or why they couldn't be read."""
    query = urlencode(
        {"q": REVIEW_QUERY, "sort": "updated", "order": "desc", "per_page": PULL_REQUESTS_MAX}
    )
    headers = {"Accept": ACCEPT, "Authorization": f"Bearer {token}"}
    try:
        async with asyncio.timeout(provider_reads.READ_DEADLINE_S):
            async with provider_reads.client(API_BASE, transport=transport) as http:
                # Search has its own, smaller rate limit; a pause on it mustn't stop
                # the account's other GitHub reads.
                answer = await provider_reads.send(
                    http, f"search/issues?{query}", headers=headers, scope=f"{scope}:search"
                )
    except (provider_reads.ProviderReadError, TimeoutError) as exc:
        reason = getattr(exc, "reason", "timeout")
        return [], f"GitHub didn't answer ({reason})"
    if answer is None or answer.outcome != "ok" or not isinstance(answer.body, dict):
        status = answer.status if answer is not None else "no answer"
        _logger.info("Omni source read for GitHub failed: %s", status)
        return [], f"GitHub refused the read ({status})"
    items = []
    for issue in answer.body.get("items") or []:
        if not isinstance(issue, dict) or not issue.get("html_url"):
            continue
        repository = str(issue.get("repository_url") or "").removeprefix(f"{API_BASE}repos/")
        items.append(
            {
                "title": issue.get("title") or "",
                "url": issue["html_url"],
                "repository": repository,
                "author": (issue.get("user") or {}).get("login"),
                "updated_at": issue.get("updated_at"),
            }
        )
    return items, None


def _matching_services(app_state: Any, owner: str, keywords: tuple[str, ...]) -> list[Any]:
    """The catalog MCP services *owner* may use whose id or title names one of *keywords*."""
    registry = getattr(app_state, "mcp_registry", None)
    services = getattr(registry, "services", None) or {}
    matches = [
        entry
        for entry in services.values()
        if entry.permits(owner)
        and any(word in f"{entry.id} {entry.title}".casefold() for word in keywords)
    ]
    # A service whose id is the keyword itself, such as `github`, comes before one that only
    # contains it, such as `github-actions`.
    return sorted(matches, key=lambda entry: entry.id.casefold() not in keywords)


def _connected_service(app_state: Any, owner: str, keywords: tuple[str, ...]) -> Any | None:
    """The first matching catalog MCP service *owner* has connected, if any."""
    registry = getattr(app_state, "mcp_registry", None)
    for entry in _matching_services(app_state, owner, keywords):
        if registry is not None and registry.connected(entry, owner, app_state):
            return entry
    return None


def _mcp(app_state: Any, owner: str, source: _ChatSource) -> dict[str, Any]:
    entry = _connected_service(app_state, owner, source.keywords)
    if entry is not None:
        return _source(
            source.id,
            source.name,
            source.looks_for,
            connected=True,
            via=f"the {entry.title} MCP service ({entry.id})",
        )
    matches = _matching_services(app_state, owner, source.keywords)
    if matches:
        return _source(
            source.id,
            source.name,
            source.looks_for,
            connected=False,
            how_to_connect=f"Connect {matches[0].title} in {_MCP_SETTINGS}.",
        )
    return _source(
        source.id,
        source.name,
        source.looks_for,
        connected=False,
        how_to_connect=(
            f"This server has no {source.name} connector yet. An MCP server for it on "
            "Omni's host works instead."
        ),
    )


async def owner_sources(
    app_state: Any,
    owner: str | None,
    *,
    read_items: bool = False,
    transport: httpx.AsyncBaseTransport | None = None,
) -> list[dict[str, Any]]:
    """Each source and whether *owner* has it connected on this server.

    :param read_items: Also read what each connected source has waiting, for the
        agent's summary. Only GitHub reads here; chat, calendar and mail sources are read by
        the agent through their MCP tools.
    :param transport: For tests, the transport GitHub reads go through.
    """
    user = owner if owner is not None else RESERVED_USER_LOCAL
    try:
        github = await _github(app_state, user, read_items=read_items, transport=transport)
    except Exception:  # A store or decrypt failure leaves the other sources.
        _logger.exception("Omni couldn't check the GitHub source")
        github = _unreadable(_GITHUB_ID, _GITHUB_NAME, _GITHUB_LOOKS_FOR)
    others = await asyncio.to_thread(
        lambda: [_mcp_or_unreadable(app_state, user, source) for source in _MCP_SOURCES]
    )
    return [github, *others]


def _mcp_or_unreadable(app_state: Any, owner: str, source: _ChatSource) -> dict[str, Any]:
    try:
        return _mcp(app_state, owner, source)
    except Exception:  # A store failure leaves the other sources.
        _logger.exception("Omni couldn't check the %s source", source.name)
        return _unreadable(source.id, source.name, source.looks_for)


def _unreadable(source_id: str, name: str, looks_for: str) -> dict[str, Any]:
    """A source whose connection couldn't be read; one source failing leaves the rest."""
    unreadable = _source(source_id, name, looks_for, connected=False, how_to_connect=None)
    unreadable["error"] = f"Couldn't check the {name} connection on this server"
    return unreadable


def sources_summary(sources: list[dict[str, Any]]) -> str:
    """One line naming the connected sources, those that aren't, and what GitHub can't read.

    Only the server's own connections are known here; the agent's own tools, such as an MCP
    server on its host, may still read a source this server hasn't connected.
    """
    connected = [source["name"] for source in sources if source["connected"]]
    missing = [source["name"] for source in sources if not source["connected"]]
    parts = []
    if connected:
        parts.append(f"Connected: {', '.join(connected)}.")
    if missing:
        parts.append(
            f"Not connected on this server: {', '.join(missing)}; "
            "read them with your own tools if they can."
        )
    parts.append(_GITHUB_HOST_NOTE)
    return " ".join(parts)
