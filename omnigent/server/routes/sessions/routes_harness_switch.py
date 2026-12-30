"""Switch a session's harness in place, keeping its id and thread.

``POST /v1/sessions/{id}/switch-harness`` rebinds the session to another
built-in agent (for example Claude Code to Codex). The session keeps its id,
items, files, host and workspace, so links to it stay valid. The old harness
process is stopped, and the new one starts on the next turn from a hand-off:
the runner rebuilds the new CLI's transcript from this session's items (the
latest compaction summary plus the turns after it, verbatim), the same rebuild
a cross-harness fork uses. A ``resource_event`` item records the switch so the
thread can show it.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import time
import urllib.parse
import uuid
from typing import Any

import httpx
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from omnigent.codex_approval_modes import codex_permission_preset_from_launch_args
from omnigent.entities import Agent, Conversation
from omnigent.entities.conversation import NewConversationItem, parse_item_data
from omnigent.errors import ErrorCode, OmnigentError
from omnigent.native.native_coding_agents import native_coding_agent_for_agent_name
from omnigent.native.permission_modes import PERMISSION_LAUNCH_ARGS, inherited_permission_mode
from omnigent.runner.identity import RUNNER_TUNNEL_TOKEN_HEADER, token_bound_runner_id
from omnigent.server.auth import LEVEL_MANAGE, LEVEL_OWNER, AuthProvider
from omnigent.server.routes._auth_helpers import get_user_id as _get_user_id
from omnigent.server.routes._auth_helpers import (
    require_access_and_level as _require_access_and_level,
)
from omnigent.server.routes._sessions.common import (
    _CLAUDE_NATIVE_LAUNCH_PERMISSION_MODE_LABEL_KEY,
    _CLAUDE_NATIVE_PERMISSION_MODE_LABEL_KEY,
    _CODEX_NATIVE_APPROVAL_MODE_LABEL_KEY,
    _logger,
)
from omnigent.server.routes._sessions.helpers import (
    _agent_carries_native_fork_history,
    _claude_native_args_pin_mode,
    _get_runner_client_for_resource_access,
    _invalidate_runner_backed_snapshot_state,
    _presentation_labels_for_agent,
    _same_provider_family,
    _session_status_from_cache,
)
from omnigent.stores import AgentStore, ConversationStore
from omnigent.stores.conversation_store import (
    HARNESS_SETTINGS_LABEL_PREFIX,
    SIDE_CHAT_LABEL_KEY,
    ConversationNotFoundError,
    RestoredHarnessSettings,
)
from omnigent.stores.permission_store import PermissionStore

#: ``resource_event`` event type recorded on the thread for a switch.
HARNESS_SWITCHED_EVENT_TYPE = "session.harness.switched"

# Modes a switch back may restore. An approval-skipping mode needs the owner's
# grant, which a switch drops, so the owner has to pick it again.
_RESTORABLE_PERMISSION_MODES: dict[str, frozenset[str]] = {
    "claude-native": frozenset({"default", "auto", "acceptEdits", "plan"}),
    "codex-native": frozenset({"ask-for-approval", "approve-for-me", "read-only"}),
}

# How long the switch waits for a running turn to end before refusing.
_IDLE_WAIT_SECONDS = 60.0
_IDLE_POLL_SECONDS = 0.5


class SessionSwitchHarnessRequest(BaseModel):
    """
    Body of ``POST /v1/sessions/{session_id}/switch-harness``.

    :param agent_id: Built-in agent to run the session on from its next turn,
        e.g. the id of ``codex-native-ui`` (listed by ``GET /v1/agents``).
    """

    agent_id: str = Field(min_length=1, max_length=128)


class SessionSwitchHarnessResponse(BaseModel):
    """
    Result of a harness switch.

    :param session_id: The switched session, unchanged by the switch.
    :param agent_id: The agent the session is now bound to.
    :param agent_name: That agent's name, e.g. ``"codex-native-ui"``.
    :param previous_agent_name: The agent switched away from.
    :param harness_label: Display name of the new harness, e.g. ``"Codex"``.
    :param previous_harness_label: Display name of the old one.
    :param item_id: Id of the recorded switch item, or ``None`` when it
        could not be stored.
    """

    session_id: str
    agent_id: str
    agent_name: str
    previous_agent_name: str | None
    harness_label: str
    previous_harness_label: str | None
    item_id: str | None


_PRODUCT_NAMES = {"claude-native": "Claude Code"}


def harness_display_name(agent_name: str | None) -> str | None:
    """
    Return the user-facing harness name for a built-in agent name.

    :param agent_name: Bound agent name, e.g. ``"claude-native-ui"``.
    :returns: e.g. ``"Claude Code"``; the agent name itself for a non-native
        agent; ``None`` when there is no name.
    """
    native = native_coding_agent_for_agent_name(agent_name)
    if native is not None:
        # The web UI names the product, not the plugin; match what the composer shows.
        return _PRODUCT_NAMES.get(native.harness, native.display_name)
    return agent_name or None


def _agent_harness_display_name(agent: Agent | None) -> str | None:
    """
    Return the product name of the harness *agent* runs, for the switch divider.

    A custom bundle's name (e.g. ``"omni_thread"``) is an id, not a product
    name, so a non-native agent is named by its spec's harness instead.

    :param agent: The bound agent, or ``None``.
    :returns: e.g. ``"Claude Code"`` or ``"Claude SDK"``; the agent name when
        its harness has no known name; ``None`` without an agent.
    """
    if agent is None:
        return None
    if native_coding_agent_for_agent_name(agent.name) is not None:
        return harness_display_name(agent.name)
    from omnigent.harness_aliases import canonicalize_harness
    from omnigent.harness_plugins import harness_labels
    from omnigent.native.native_coding_agents import native_coding_agent_for_harness
    from omnigent.runtime import get_agent_cache

    try:
        spec = (
            get_agent_cache()
            .load(agent.id, agent.bundle_location, expand_env=agent.operator_authored)
            .spec
        )
        harness = canonicalize_harness(spec.executor.harness_kind) or ""
    except Exception:  # an unreadable bundle keeps its name
        _logger.debug("harness switch: no spec for agent=%s", agent.id, exc_info=True)
        return agent.name or None
    native = native_coding_agent_for_harness(harness)
    if native is not None:
        return _PRODUCT_NAMES.get(native.harness, native.display_name)
    labels = harness_labels()
    # Executor types spell ids with underscores (``claude_sdk``); the catalog uses dashes.
    return labels.get(harness) or labels.get(harness.replace("_", "-")) or agent.name or None


def _old_harness_label_keys(conv: Conversation, previous: Agent | None) -> frozenset[str]:
    """Labels that only mean something to the harness being left."""
    from omnigent.mcp_selection import MCP_SELECTION_PREFIX

    keys = {
        _CLAUDE_NATIVE_PERMISSION_MODE_LABEL_KEY,
        _CLAUDE_NATIVE_LAUNCH_PERMISSION_MODE_LABEL_KEY,
    }
    prefixes = [MCP_SELECTION_PREFIX]
    native = native_coding_agent_for_agent_name(previous.name if previous else None)
    if native is not None:
        # e.g. Codex's plan-mode label, Claude Code's permission-mode revision.
        prefixes.append(f"omnigent.{native.harness.replace('-', '_')}.")
    keys.update(key for key in conv.labels if key.startswith(tuple(prefixes)))
    return frozenset(keys)


def _require_agent_manager_for_switch(
    request: Request,
    conversation_store: ConversationStore,
    session_id: str,
    user_id: str | None,
) -> None:
    """Refuse an Editor's switch in a shared agent's thread; only its Managers may.

    The harness decides which of the host's credentials the agent runs with, so
    in an agent's thread it's the Managers' call. A thread outside an agent is
    the owner's alone, as before. A failed read of the agent refuses the switch.

    :raises OmnigentError: ``FORBIDDEN`` for anyone below Manager on the agent.
    """
    from omnigent.omni_agents.automations import agent_level, is_agent_project

    conv = conversation_store.get_conversation(session_id)
    if conv is None or not conv.project_id:
        return
    factory = getattr(request.app.state, "factory", None)
    if factory is None:
        return
    # Not gated on the caller's own Factory opt-in: a shared agent's Editor needn't have it.
    project = factory.project(conv.project_id, refresh_gate=False)
    if not is_agent_project(project):
        return
    level = agent_level(factory, project, user_id)
    if level is None or level < LEVEL_MANAGE:
        raise OmnigentError(
            "Only this agent's Managers can change the harness in its threads.",
            code=ErrorCode.FORBIDDEN,
        )


def _harness_settings_label_key(agent: Agent) -> str:
    return f"{HARNESS_SETTINGS_LABEL_PREFIX}{agent.name or agent.id}"


def _restorable_harness(agent: Agent) -> str | None:
    native = native_coding_agent_for_agent_name(agent.name)
    return native.harness if native and native.harness in _RESTORABLE_PERMISSION_MODES else None


def _current_permission_mode(conv: Conversation, harness: str) -> str | None:
    """The mode the session's next launch on *harness* would run in, if restorable."""
    if harness == "claude-native":
        from omnigent.harnesses.claude_native.bridge import (  # noqa: FlagLocalImports
            claude_effective_permission_mode,
        )

        mode = claude_effective_permission_mode(
            conv.terminal_launch_args,
            conv.labels.get(_CLAUDE_NATIVE_LAUNCH_PERMISSION_MODE_LABEL_KEY),
        )
    else:
        args = list(conv.terminal_launch_args or [])
        mode = next(
            (
                name
                for name, canonical in PERMISSION_LAUNCH_ARGS[harness].items()
                if canonical and canonical == args
            ),
            None,
        )
    return mode if mode in _RESTORABLE_PERMISSION_MODES[harness] else None


def _carried_launch_args(
    conv: Conversation, previous: Agent | None, target: Agent
) -> list[str] | None:
    """
    *target*'s mode of the same kind as the session's current one, when none is remembered.

    Without it a switch launches the new harness in its own default, which asks for
    approval, so a chat that ran automatically would start prompting.
    """
    source = _restorable_harness(previous) if previous is not None else None
    destination = _restorable_harness(target)
    if source is None or destination is None:
        return None
    mode = _current_permission_mode(conv, source)
    carried = inherited_permission_mode(source, mode, destination) if mode else None
    if carried is None or carried not in _RESTORABLE_PERMISSION_MODES[destination]:
        return None
    return list(PERMISSION_LAUNCH_ARGS[destination][carried]) or None


def _settings_left_behind(conv: Conversation, previous: Agent | None) -> dict[str, str]:
    """
    A label remembering the model, effort and mode the session used on *previous*.

    Empty when there's nothing to remember; the caller then drops any older
    memory, so a later switch back doesn't bring back settings since cleared.
    """
    if previous is None:
        return {}
    harness = _restorable_harness(previous)
    remembered = {
        "model_override": conv.model_override,
        "reasoning_effort": conv.reasoning_effort,
        "permission_mode": _current_permission_mode(conv, harness) if harness else None,
    }
    remembered = {key: value for key, value in remembered.items() if value}
    if not remembered:
        return {}
    return {_harness_settings_label_key(previous): json.dumps(remembered, separators=(",", ":"))}


def _stale_settings_memory(previous: Agent | None, left_behind: dict[str, str]) -> frozenset[str]:
    """The older memory to drop when there's nothing new to remember for *previous*."""
    if previous is None or left_behind:
        return frozenset()
    return frozenset({_harness_settings_label_key(previous)})


def _settings_to_restore(
    conv: Conversation, target: Agent, *, keep_model_settings: bool
) -> RestoredHarnessSettings | None:
    """What the session last used on *target*, or ``None`` on a first visit."""
    try:
        remembered = json.loads(conv.labels.get(_harness_settings_label_key(target)) or "{}")
    except ValueError:
        return None
    if not isinstance(remembered, dict):
        return None

    def text(key: str) -> str | None:
        value = remembered.get(key)
        return value if isinstance(value, str) and value else None

    harness = _restorable_harness(target)
    mode = text("permission_mode")
    launch_args = (
        list(PERMISSION_LAUNCH_ARGS[harness][mode])
        if harness and mode is not None and mode in _RESTORABLE_PERMISSION_MODES[harness]
        else None
    )
    restored = RestoredHarnessSettings(
        # A same-provider switch already keeps the current model and effort.
        model_override=None if keep_model_settings else text("model_override"),
        reasoning_effort=None if keep_model_settings else text("reasoning_effort"),
        terminal_launch_args=launch_args or None,
    )
    return restored if restored != RestoredHarnessSettings() else None


def _is_bound_runner_request(request: Request, conv: Conversation) -> bool:
    """Whether the request comes from the runner the session is bound to, by its tunnel token."""
    token = (request.headers.get(RUNNER_TUNNEL_TOKEN_HEADER) or "").strip()
    return bool(token) and token_bound_runner_id(token) == conv.runner_id


def register_harness_switch_routes(
    router: APIRouter,
    *,
    conversation_store: ConversationStore,
    agent_store: AgentStore,
    auth_provider: AuthProvider | None = None,
    permission_store: PermissionStore | None = None,
) -> None:
    """Register the in-place harness switch route on *router*."""
    # One switch per session at a time, so two clicks can't both pass validation.
    switch_locks: dict[str, asyncio.Lock] = {}

    async def _wait_until_idle(session_id: str) -> Conversation:
        """Return the session once no turn is running, or refuse after a while."""
        deadline = time.monotonic() + _IDLE_WAIT_SECONDS
        while True:
            conv = await asyncio.to_thread(conversation_store.get_conversation, session_id)
            if conv is None:
                raise OmnigentError(f"Session not found: {session_id!r}", code=ErrorCode.NOT_FOUND)
            status = _session_status_from_cache(session_id, getattr(conv, "live_status", None))
            if status != "running":
                return conv
            if time.monotonic() >= deadline:
                raise OmnigentError(
                    "The session is still working. Switch the harness after this turn ends.",
                    code=ErrorCode.CONFLICT,
                )
            await asyncio.sleep(_IDLE_POLL_SECONDS)

    async def _reset_runner(session_id: str, conv: Conversation) -> None:
        """Stop the old harness (its terminal and process) on the session's runner."""
        try:
            client = await _get_runner_client_for_resource_access(
                session_id, conversation=conv, for_control=True
            )
            if client is None:
                return
            response = await client.post(
                f"/v1/sessions/{urllib.parse.quote(session_id, safe='')}/reset-state",
                timeout=15.0,
            )
            response.raise_for_status()
        except (httpx.HTTPError, HTTPException, OmnigentError, RuntimeError):
            # The switch is committed: the next launch binds the new agent,
            # and the runner clears its caches when a turn names another agent.
            _logger.warning(
                "harness switch: runner reset failed for session=%s",
                session_id,
                exc_info=True,
                extra={"session_id": session_id},
            )

    def _invalidate_runner_init(request: Request, session_id: str) -> None:
        """Make the next turn re-send session init, so the runner sees the new agent."""
        initializer = getattr(request.app.state, "runner_session_initializer", None)
        if initializer is not None:
            initializer.invalidate_session(session_id)

    async def _record_switch(
        session_id: str,
        *,
        previous: Agent | None,
        target: Agent,
        previous_label: str | None,
        target_label: str,
        carry_history: bool,
    ) -> str | None:
        """Persist and publish the thread item the divider renders."""
        from omnigent.server.routes import sessions as facade

        item_data: dict[str, Any] = {
            "event_type": HARNESS_SWITCHED_EVENT_TYPE,
            "resource_id": target.id,
            "resource_type": "harness",
            "resource": {
                "from_agent_id": previous.id if previous is not None else None,
                "from_agent_name": previous.name if previous is not None else None,
                "from_label": previous_label,
                "to_agent_id": target.id,
                "to_agent_name": target.name,
                "to_label": target_label,
                "carry_history": carry_history,
            },
        }
        response_id = f"harness_switch_{uuid.uuid4().hex}"
        item = NewConversationItem(
            type="resource_event",
            response_id=response_id,
            data=parse_item_data("resource_event", item_data),
        )
        item_id: str | None = None
        try:
            persisted = await asyncio.to_thread(conversation_store.append, session_id, [item])
            item_id = persisted[0].id if persisted else None
        except Exception:  # the switch itself already happened
            _logger.exception(
                "harness switch: could not record the switch for session=%s",
                session_id,
                extra={"session_id": session_id},
            )
        facade.session_stream.publish(
            session_id,
            {
                "type": "response.output_item.done",
                "item": {
                    "id": item_id,
                    "type": "resource_event",
                    "response_id": response_id,
                    "created_at": int(time.time()),
                    **item_data,
                },
            },
        )
        return item_id

    @router.post("/sessions/{session_id}/relaunch-harness")
    async def relaunch_session_harness(request: Request, session_id: str) -> dict[str, Any]:
        """
        Forget the Claude session a running harness resumes, so its next launch starts fresh.

        Only the resume id is cleared and the carry-history label set, so the same
        harness, its overrides and its labels are kept. The next launch rebuilds the
        transcript from the session's items and so reads the newest launch text, which
        a resumed Claude would not. The runner tears down its terminal and launches it
        again.

        The server does not refuse a running turn here. The runner calls this from the
        turn that asked, which is itself running, so a status check would refuse every
        relaunch. The runner only calls it when no turn is still writing a reply.

        :raises OmnigentError: 403 unless the runner bound to the session, or a caller who
            owns it, asks; 404 for an unknown session; 400 unless it runs the Claude Code harness.
        """
        conv = await asyncio.to_thread(conversation_store.get_conversation, session_id)
        if conv is None:
            raise OmnigentError(f"Session not found: {session_id!r}", code=ErrorCode.NOT_FOUND)
        # The runner serving the session calls this as itself, as it does for the events
        # route. Its chat's owner is not the runner's owner, so the owner check would refuse it.
        if not _is_bound_runner_request(request, conv):
            await _require_access_and_level(
                _get_user_id(request, auth_provider),
                session_id,
                LEVEL_OWNER,
                permission_store,
                conversation_store,
            )
        async with switch_locks.setdefault(session_id, asyncio.Lock()):
            conv = await asyncio.to_thread(conversation_store.get_conversation, session_id)
            if conv is None:
                raise OmnigentError(f"Session not found: {session_id!r}", code=ErrorCode.NOT_FOUND)
            agent = (
                await asyncio.to_thread(agent_store.get, conv.agent_id) if conv.agent_id else None
            )
            if agent is None or _restorable_harness(agent) != "claude-native":
                raise OmnigentError(
                    "Only a Claude Code session can be relaunched on new instructions.",
                    code=ErrorCode.INVALID_INPUT,
                )
            await asyncio.to_thread(conversation_store.relaunch_conversation_harness, session_id)
        return {
            "session_id": session_id,
            "object": "session.harness.relaunched",
            "relaunched": True,
        }

    @router.post("/sessions/{session_id}/switch-harness")
    async def switch_session_harness(
        request: Request,
        session_id: str,
        body: SessionSwitchHarnessRequest,
    ) -> SessionSwitchHarnessResponse:
        """
        Switch the session's harness in place; only the session's owner may.

        Waits for a running turn to end (refusing with 409 after a minute),
        rebinds the session to the built-in *body.agent_id*, stops the old
        harness, records the switch on the thread and starts the new harness
        on the next turn with the thread carried over.

        :raises OmnigentError: 403 unless the caller owns the session and, in an
            agent's thread, is one of the agent's Managers; 404 for
            an unknown session or a target that isn't a built-in agent; 400 for
            a sub-agent, side chat, Factory role or provider-configured session,
            or a target it already runs; 409 if the turn doesn't end in time.
        """
        from omnigent.factory.role_launch import role_requires_approval
        from omnigent.server.routes import sessions as facade
        from omnigent.server.schemas import SessionAgentChangedEvent

        user_id = _get_user_id(request, auth_provider)
        await _require_access_and_level(
            user_id, session_id, LEVEL_OWNER, permission_store, conversation_store
        )
        await asyncio.to_thread(
            _require_agent_manager_for_switch, request, conversation_store, session_id, user_id
        )
        # A second switch waits here, then sees the first one's agent and is refused.
        async with switch_locks.setdefault(session_id, asyncio.Lock()):
            conv = await asyncio.to_thread(conversation_store.get_conversation, session_id)
            if conv is None:
                raise OmnigentError(f"Session not found: {session_id!r}", code=ErrorCode.NOT_FOUND)
            if conv.kind == "sub_agent" or conv.labels.get(SIDE_CHAT_LABEL_KEY):
                raise OmnigentError(
                    "Only a top-level session can switch its harness.",
                    code=ErrorCode.INVALID_INPUT,
                )
            if role_requires_approval(conv.labels):
                raise OmnigentError(
                    "A Factory role's session keeps the harness its role sets.",
                    code=ErrorCode.INVALID_INPUT,
                )
            if conv.inference_snapshot is not None:
                raise OmnigentError(
                    "This session has a saved harness and provider configuration. "
                    "Start a new session to use another harness.",
                    code=ErrorCode.INVALID_INPUT,
                )
            target = await asyncio.to_thread(agent_store.get, body.agent_id)
            if target is None or target.session_id is not None or target.kind != "server":
                raise OmnigentError(
                    f"Agent not found or not a built-in harness: {body.agent_id!r}",
                    code=ErrorCode.NOT_FOUND,
                )
            if target.id == conv.agent_id:
                raise OmnigentError(
                    "The session already runs this harness.", code=ErrorCode.INVALID_INPUT
                )
            previous = (
                await asyncio.to_thread(agent_store.get, conv.agent_id) if conv.agent_id else None
            )
            if previous is not None and previous.bundle_location == target.bundle_location:
                raise OmnigentError(
                    "The session already runs this harness.", code=ErrorCode.INVALID_INPUT
                )

            bound_agent_id = conv.agent_id
            conv = await _wait_until_idle(session_id)
            if conv.agent_id != bound_agent_id:
                raise OmnigentError(
                    "The session's harness changed while waiting. Pick the harness again.",
                    code=ErrorCode.CONFLICT,
                )
            copy_model_settings = previous is not None and await asyncio.to_thread(
                _same_provider_family, previous, target
            )
            carry_history = await asyncio.to_thread(_agent_carries_native_fork_history, target)
            presentation_labels = await asyncio.to_thread(_presentation_labels_for_agent, target)
            left_behind = _settings_left_behind(conv, previous)
            presentation_labels = {**presentation_labels, **left_behind}
            stale_settings_memory = _stale_settings_memory(previous, left_behind)
            restored_settings = _settings_to_restore(
                conv, target, keep_model_settings=copy_model_settings
            )
            if restored_settings is None or restored_settings.terminal_launch_args is None:
                carried = _carried_launch_args(conv, previous, target)
                if carried is not None:
                    restored_settings = dataclasses.replace(
                        restored_settings or RestoredHarnessSettings(),
                        terminal_launch_args=carried,
                    )
            restored_claude_mode = (
                _claude_native_args_pin_mode(restored_settings.terminal_launch_args)
                if restored_settings is not None and _restorable_harness(target) == "claude-native"
                else None
            )
            if restored_claude_mode:
                # Shown until the pane's startup report confirms or corrects it.
                presentation_labels[_CLAUDE_NATIVE_PERMISSION_MODE_LABEL_KEY] = (
                    restored_claude_mode
                )
            restored_codex_mode = (
                codex_permission_preset_from_launch_args(restored_settings.terminal_launch_args)
                if restored_settings is not None and _restorable_harness(target) == "codex-native"
                else None
            )
            if restored_codex_mode:
                # Codex reports its preset only once it emits thread settings.
                presentation_labels[_CODEX_NATIVE_APPROVAL_MODE_LABEL_KEY] = restored_codex_mode
            try:
                await asyncio.to_thread(
                    conversation_store.switch_conversation_harness,
                    session_id,
                    target_agent_id=target.id,
                    copy_model_settings=copy_model_settings,
                    carry_history_into_native=carry_history,
                    presentation_labels=presentation_labels,
                    dropped_label_keys=_old_harness_label_keys(conv, previous)
                    | stale_settings_memory,
                    restored_settings=restored_settings,
                )
            except ConversationNotFoundError as exc:
                raise OmnigentError(
                    f"Session not found: {session_id!r}", code=ErrorCode.NOT_FOUND
                ) from exc

            if not copy_model_settings:
                from omnigent.server.routes._sessions.helpers import (
                    apply_agent_defaults_after_harness_switch,
                )

                await apply_agent_defaults_after_harness_switch(
                    session_id,
                    conversation_store,
                    getattr(request.app.state, "host_registry", None),
                )
            _invalidate_runner_backed_snapshot_state(
                session_id, cancel_inflight=True, drop_model_options=True
            )
            _invalidate_runner_init(request, session_id)
            await _reset_runner(session_id, conv)

            previous_label = await asyncio.to_thread(_agent_harness_display_name, previous)
            target_label = (
                await asyncio.to_thread(_agent_harness_display_name, target) or target.name
            )
            facade.session_stream.publish(
                session_id,
                SessionAgentChangedEvent(
                    type="session.agent_changed",
                    conversation_id=session_id,
                    agent_id=target.id,
                    agent_name=target.name,
                ).model_dump(),
            )
            item_id = await _record_switch(
                session_id,
                previous=previous,
                target=target,
                previous_label=previous_label,
                target_label=target_label,
                carry_history=carry_history,
            )
            _logger.info(
                "Session harness switched",
                extra={
                    "session_id": session_id,
                    "from_agent": previous.name if previous else None,
                    "to_agent": target.name,
                    "carry_history": carry_history,
                },
            )
            return SessionSwitchHarnessResponse(
                session_id=session_id,
                agent_id=target.id,
                agent_name=target.name,
                previous_agent_name=previous.name if previous else None,
                harness_label=target_label,
                previous_harness_label=previous_label,
                item_id=item_id,
            )
