"""In-process registries of pending harness-side elicitations.

The sessions route uses these to bridge a client-issued elicitation
verdict (PATCH on the session) to the in-flight Future an upstream
caller is awaiting. Keyed by ``elicitation_id`` — but harness-supplied
ids are deterministic (derived from the session and request), and
imported sessions share a ``conversation_id`` across workspaces, so the
key is namespaced by workspace to keep one tenant's verdict from
resolving another's parked Future.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any, Literal

from cachetools import FIFOCache

from omnigent.db.workspace_cache import WorkspaceScopedCache
from omnigent.server.schemas import ElicitationResult

_MAX_RUNNER_PROMPT_OWNERS = 4096

_harness_elicitation_registry: WorkspaceScopedCache[str, asyncio.Future[ElicitationResult]] = (
    WorkspaceScopedCache()
)

# Whose turn raised each runner-owned prompt, keyed by ``elicitation_id`` and valued as
# ``(session_id, user_id)``; the relay-path ASK is parked by the runner, not here.
# Bounded oldest-first so abandoned prompts cannot grow the registry without limit.
_runner_prompt_owners: WorkspaceScopedCache[str, tuple[str, str]] = WorkspaceScopedCache(
    lambda: FIFOCache(maxsize=_MAX_RUNNER_PROMPT_OWNERS)
)

# Maps ``elicitation_id`` to the conversation id that issued it, so
# the PATCH handler can verify the caller owns the elicitation
# before resolving the Future.
_harness_elicitation_owners: WorkspaceScopedCache[str, str] = WorkspaceScopedCache()


@dataclass
class _HarnessElicitationEffects:
    """
    How a parking request handled its verdict, for hook retries joined to it.

    :param done: Set once the request stops handling the verdict.
    :param applied: ``True`` once the verdict's side effects all landed, e.g.
        an approval's label writes or a decline's interrupt.
    :param error: What stopped them, e.g. a failed label write, or ``None``.
    """

    done: asyncio.Event = field(default_factory=asyncio.Event)
    applied: bool = False
    error: Exception | None = None


@dataclass
class _ParkedHarnessElicitation:
    """
    Per-elicitation state used to resolve a prompt that was answered in
    the native terminal rather than the web UI.

    Lives alongside the legacy ``_harness_elicitation_registry`` /
    ``_harness_elicitation_owners`` entries (same ``elicitation_id``);
    those keep backing the web-verdict path and the ownership check
    untouched, while this carries the extra state the terminal-resolved
    fast path needs.

    :param session_id: Conversation id that issued the prompt, e.g.
        ``"conv_abc123"`` (mirrors the ``_harness_elicitation_owners``
        entry; kept here so the correlation helper is self-contained).
    :param tool_name: Gated tool name from the harness hook, e.g.
        ``"Bash"``. ``None`` when the harness supplied none (e.g. a
        Codex elicitation), which disables tool-correlated resolution.
    :param tool_input: Gated tool input the prompt was raised for, e.g.
        ``{"command": "rm -rf x"}``. ``None`` when not supplied.
    :param resolved_elsewhere: Set when a mirrored tool result for the
        SAME gated tool proves the prompt was already answered in the
        native terminal, so the parked hook long-poll returns promptly
        instead of blocking until its timeout. This positive,
        application-level signal is needed because
        ``request.is_disconnected()`` does not fire promptly behind the
        Databricks Apps proxy's idle-connection heartbeats.
    :param request_fingerprint: Digest of the elicitation's request
        params, e.g. a sha256 hex string. Copied onto a verdict
        tombstone written while this waiter may be a zombie, so a
        re-park only adopts the verdict for the SAME logical question
        (harness ids can be reused across distinct requests). ``None``
        when the caller supplied no params to fingerprint.
    :param joined_retries: Hook retries with this id waiting on this prompt,
        e.g. ``1``. The wait outlives its own request while one is attached.
    :param retry_left: Set each time a joined retry stops waiting.
    :param ended: Set when the wait ends, after ``verdict`` is recorded.
    :param verdict: The web verdict the wait settled on, e.g.
        ``ElicitationResult(action="accept")``, or ``None`` when it ended
        without one.
    :param effects: How the parking caller handled the verdict; joined retries
        answer only once it's done. ``None`` lets them answer as soon as the
        wait ends.
    :param terminal_outcome: The verdict action the terminal's resolution
        settled this prompt with, e.g. ``"accept"`` or ``"decline"``. Written
        before ``resolved_elsewhere`` is set and read once by the parked wait.
    :param prompt_owner_user_id: The user whose turn raised the prompt, e.g.
        ``"bob@example.com"``. ``None`` when the caller supplied no user, in which
        case the session owner answers for it.
    """

    session_id: str
    tool_name: str | None
    tool_input: dict[str, Any] | None
    resolved_elsewhere: asyncio.Event
    request_fingerprint: str | None = None
    joined_retries: int = 0
    retry_left: asyncio.Event = field(default_factory=asyncio.Event)
    ended: asyncio.Event = field(default_factory=asyncio.Event)
    verdict: ElicitationResult | None = None
    effects: _HarnessElicitationEffects | None = None
    terminal_outcome: Literal["accept", "decline"] | None = None
    prompt_owner_user_id: str | None = None


@dataclass(frozen=True)
class _PreResolvedHarnessElicitation:
    """
    Tombstone for a harness elicitation resolved before hook registration.

    ``result`` distinguishes the two producers: a web verdict that
    arrived while no wait was parked (a re-park returns it), vs ``None``
    from ``external_elicitation_resolved`` — the terminal already
    answered, so a re-park fail-asks.

    :param session_id: Omnigent session id that issued the resolution, e.g.
        ``"conv_abc123"``.
    :param created_at: Wall-clock timestamp from ``time.time()``, e.g.
        ``1710000000.0``.
    :param result: Web verdict to hand a re-parking hook, e.g.
        ``ElicitationResult(action="accept")``, or ``None`` for a
        terminal-side resolution.
    :param request_fingerprint: Digest of the request params the verdict
        answered, copied from the parked waiter when the resolve found
        one still registered (or digested from the pending prompt on the
        nothing-parked gap path). A re-park adopts a verdict-carrying
        tombstone only when its own params produce the same digest, so a
        LATER, different question that reuses the same harness id
        (harness request ids recur) can never inherit a stale approval.
        ``None`` when the producer had no params to fingerprint; a
        verdict-carrying tombstone without a fingerprint fails closed at
        consume time (dropped, prompt re-published) rather than falling
        back to adopt-by-id, except for a per-prompt Claude hook id
        re-parked within a short window.
    :param expired_on_runner_crash: Reject late user verdicts for an MCP
        prompt cancelled when its runner crashed.
    :param question_claim: Parent reservation that wrote an undelivered verdict.
    """

    session_id: str
    created_at: float
    result: ElicitationResult | None = None
    request_fingerprint: str | None = None
    expired_on_runner_crash: bool = False
    question_claim: str | None = None


# Maps ``elicitation_id`` to its parked-elicitation state. Populated
# while a harness hook long-poll is parked; popped when it returns.
_harness_parked_elicitations: WorkspaceScopedCache[str, _ParkedHarnessElicitation] = (
    WorkspaceScopedCache()
)

# Maps deterministic ``elicitation_id`` values to the session that
# resolved them before the harness hook registered its parked wait. The
# hook consumes the tombstone at registration time, which closes the
# race between a native client answering instantly and the Omnigent hook
# request reaching this process.
_harness_pre_resolved_elicitations: WorkspaceScopedCache[str, _PreResolvedHarnessElicitation] = (
    WorkspaceScopedCache()
)


def _discard_pre_resolved_harness_elicitation(
    session_id: str, elicitation_id: str, entry: _PreResolvedHarnessElicitation
) -> None:
    """Remove only the caller's cached verdict, preserving any replacement."""
    if (
        entry.session_id == session_id
        and _harness_pre_resolved_elicitations.get(elicitation_id) is entry
    ):
        _harness_pre_resolved_elicitations.pop(elicitation_id, None)


def remember_runner_prompt_owner(
    session_id: str, elicitation_id: str, user_id: str | None
) -> None:
    """Record whose turn raised a runner-owned prompt, so its answerer is checked against them.

    :param session_id: Session the prompt belongs to, e.g. ``"conv_abc123"``.
    :param elicitation_id: Correlation id of the prompt, e.g. ``"elicit_abc123"``.
    :param user_id: The user whose turn raised it, e.g. ``"bob@example.com"``, or ``None``
        when the caller knows none, in which case nothing is recorded.
    """
    if user_id:
        _runner_prompt_owners[elicitation_id] = (session_id, user_id)


def pop_runner_prompt_owner(elicitation_id: str) -> None:
    """Remove any recorded runner-owned prompt raiser once the prompt is resolved or dropped.

    :param elicitation_id: Correlation id of the prompt, e.g. ``"elicit_abc123"``.
    """
    _runner_prompt_owners.pop(elicitation_id, None)


def parked_prompt_owner(session_id: str, elicitation_id: str) -> str | None:
    """Return the user a prompt was raised for, or ``None`` when unknown.

    Covers both harness-parked prompts and runner-owned prompts recorded with
    :func:`remember_runner_prompt_owner`.

    :param session_id: Session the prompt belongs to, e.g. ``"conv_abc123"``.
    :param elicitation_id: Correlation id of the prompt, e.g. ``"elicit_abc123"``.
    :returns: The recorded prompt owner, or ``None`` when the prompt is not on
        this session or its raiser is unknown.
    """
    parked = _harness_parked_elicitations.get(elicitation_id)
    if parked is not None and parked.session_id == session_id:
        return parked.prompt_owner_user_id
    runner = _runner_prompt_owners.get(elicitation_id)
    if runner is not None and runner[0] == session_id:
        return runner[1]
    return None


def reset_for_tests() -> None:
    """
    Clear every elicitation registry. For test isolation only.

    The registries are module-global and keyed by ``elicitation_id``, so
    entries left behind by one test (a severed long-poll, an unresolved
    prompt, a pre-resolved tombstone, or a runner prompt owner) are visible
    to every later test in the same worker process. Mirrors
    :func:`omnigent.runtime.pending_elicitations.reset_for_tests`.
    Not for production callers.
    """
    _harness_elicitation_registry.clear()
    _harness_elicitation_owners.clear()
    _harness_parked_elicitations.clear()
    _harness_pre_resolved_elicitations.clear()
    _runner_prompt_owners.clear()


__all__ = [
    "_HarnessElicitationEffects",
    "_ParkedHarnessElicitation",
    "_PreResolvedHarnessElicitation",
    "_harness_elicitation_owners",
    "_harness_elicitation_registry",
    "_harness_parked_elicitations",
    "_harness_pre_resolved_elicitations",
    "parked_prompt_owner",
    "pop_runner_prompt_owner",
    "remember_runner_prompt_owner",
]
