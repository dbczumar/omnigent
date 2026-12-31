"""Respond to a ready host's request to restore its interrupted sessions."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import Counter
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from omnigent.db.utils import now_epoch
from omnigent.entities import (
    Conversation,
    ConversationItem,
    FunctionCallData,
    FunctionCallOutputData,
)
from omnigent.server.feature_flags import DeploymentGate, deployment_gate_enabled
from omnigent.server.runner_session_init import SESSION_HANDSHAKE_DEADLINE_S
from omnigent.server.schemas import ErrorDetail
from omnigent.session_recovery import (
    MAX_RECOVERY_ATTEMPTS,
    RECOVERY_ATTEMPT_S,
    RECOVERY_MAX_AGE_S,
    RECOVERY_NOTICE,
    RECOVERY_PROMPT,
    RECOVERY_RETRY_S,
    SessionRecovery,
)
from omnigent.stores.conversation_store import (
    RUNNER_LIVENESS_TTL_S,
    STARTUP_LABEL,
    runner_seen_is_fresh,
)
from omnigent.util.session_lifecycle import is_session_closed

if TYPE_CHECKING:
    from omnigent.runner.routing import RunnerRouter
    from omnigent.server.host_registry import HostConnection, HostRegistry
    from omnigent.server.managed_hosts import ManagedSandboxDeployment
    from omnigent.server.runner_session_init import RunnerSessionInitializer
    from omnigent.server.startup_inputs import ManagedStartupInputs
    from omnigent.stores.conversation_store import ConversationStore
    from omnigent.stores.host_store import HostStore

_logger = logging.getLogger(__name__)


@dataclass
class _RecoveryPass:
    """One host request's walk: what it did, for its log line, and the launches it started.

    :param candidates: Sessions whose interrupted turn was listed before the full walk.
    :param launches: Resumes started in this pass, each running until its runner connects.
    :param rechecks: Sessions held only until their cut runner's stamp is old enough, with
        the epoch second it will be.
    """

    started: float = field(default_factory=time.monotonic)
    candidates: set[str] = field(default_factory=set)
    scanned: int = 0
    launched: int = 0
    launches: list[asyncio.Task[str]] = field(default_factory=list)
    rechecks: dict[str, float] = field(default_factory=dict)
    last_launch: float | None = None
    candidate_outcomes: Counter[str] = field(default_factory=Counter)
    launch_outcomes: Counter[str] = field(default_factory=Counter)

    def launch_delay(self) -> float:
        """How long the next launch waits to stay RECOVERY_LAUNCH_STAGGER_S after the last."""
        if self.last_launch is None:
            return 0.0
        return self.last_launch + RECOVERY_LAUNCH_STAGGER_S - time.monotonic()


# Claude Code's question card. A restart that cuts the call drops the card, and Claude
# records the call as interrupted, so only the continuation can bring the question back.
_QUESTION_TOOL = "AskUserQuestion"
_REASK_PROMPT = (
    "You had asked the user a question they had not answered yet, and the interruption "
    "removed it from their screen. Ask it again now with {tool}, with the same options: "
    "{questions}"
)
# How far back to look for the cut call; a parked question is the turn's last call.
_REASK_SCAN_ITEMS = 50
# A turn cut by a host restart isn't new load, so every resume in a pass starts without
# waiting for load headroom. Each resumed pane costs one to two CPUs for about 30 s at
# startup, so the launches are spaced a few seconds apart rather than started at once.
RECOVERY_LAUNCH_STAGGER_S = 3.0
# Host listing page size, shared by the candidate and full walks.
_HOST_PAGE_SIZE = 32
# How late a live runner's next liveness stamp may land after its ping interval: the
# stamp write is queued, and the ping loop sleeps before doing its own work.
_RESTAMP_SLACK_S = 5.0
_asyncio_sleep = asyncio.sleep


def _stamp_release_at(runner_last_seen: int) -> float:
    """When a stamp not refreshed since *runner_last_seen* shows its runner is gone."""
    from omnigent.server.routes.runner_tunnel import PING_INTERVAL_S

    return runner_last_seen + PING_INTERVAL_S + _RESTAMP_SLACK_S


def _stamp_released(status: str | None, runner_last_seen: int | None) -> bool:
    """Whether the host's answer outweighs a cut runner's fresh liveness stamp.

    ``"dead"`` always does. A restarted daemon answers ``"unknown"`` for every runner it
    didn't spawn, including one still alive behind another replica's tunnel. Such a runner
    re-stamps every runner ping, so ``"unknown"`` counts once the stamp has gone a ping plus
    slack without a refresh.
    """
    if status == "dead":
        return True
    if status != "unknown" or runner_last_seen is None:
        return False
    return time.time() >= _stamp_release_at(runner_last_seen)


def unanswered_questions(store: ConversationStore, session_id: str) -> list[str]:
    """
    The questions on the current turn's last question card, if it has no answer.

    :param store: Store holding the session's transcript.
    :param session_id: Session to read, e.g. ``"conv_abc123"``.
    :returns: Each question's text, e.g. ``["Which color?"]``; empty when none is open.
    """
    answered: set[str] = set()
    for item in store.list_items(session_id, limit=_REASK_SCAN_ITEMS, order="desc").data:
        data = item.data
        if item.type == "message" and getattr(data, "role", None) == "user":
            break
        if isinstance(data, FunctionCallOutputData):
            answered.add(data.call_id)
        elif isinstance(data, FunctionCallData) and data.name == _QUESTION_TOOL:
            if data.call_id in answered:
                return []
            try:
                questions = json.loads(data.arguments).get("questions")
            except (ValueError, AttributeError):
                return []
            if not isinstance(questions, list):
                return []
            return [
                str(question["question"])
                for question in questions
                if isinstance(question, dict) and question.get("question")
            ]
    return []


def with_reask(prompt: str, questions: list[str]) -> str:
    """*prompt*, told to ask *questions* again when the cut turn was waiting on them."""
    if not questions:
        return prompt
    listed = " ".join(json.dumps(question, ensure_ascii=False) for question in questions)
    return f"{prompt}\n{_REASK_PROMPT.format(tool=_QUESTION_TOOL, questions=listed)}"


def turn_evidence_host_id(conv: Conversation, runner_id: str) -> str | None:
    """
    The host whose recovery keeps *conv*'s turn evidence, if any.

    :returns: ``conv.host_id`` for a top-level host session on *runner_id*, else ``None``.
    """
    if conv.runner_id != runner_id or conv.parent_conversation_id is not None:
        return None
    return conv.host_id or None


def record_turn(
    store: ConversationStore,
    session_id: str,
    runner_id: str | None,
    response_id: str | None,
    *,
    finished: bool,
    conversation: Conversation | None = None,
) -> None:
    """
    Keep turn evidence under the input lock, independently of recovery admission.

    :param conversation: The session's row when the caller has just read it.
    """
    if not store.supports_session_recovery or not runner_id:
        return
    conv = conversation if conversation is not None else store.get_conversation(session_id)
    if conv is None or (host_id := turn_evidence_host_id(conv, runner_id)) is None:
        return
    if finished:
        _stop_recovery(store, conv, only_pending=True, response_id=response_id)
        return
    if not response_id:
        return
    previous = store.get_session_recovery(session_id)
    if previous is None:
        state = SessionRecovery(
            host_id, runner_id, now_epoch(), phase="active", response_id=response_id
        )
    elif previous.phase in {"dispatching", "submitted"}:
        state = replace(previous, phase="submitted", response_id=response_id)
    elif (
        previous.phase == "stopped"
        and previous.host_id == host_id
        and previous.runner_id == runner_id
        and response_id != previous.response_id
    ):
        # A new native start needs its matching input before it can authorize recovery.
        state = replace(previous, next_response_id=response_id, interrupted_at=now_epoch())
    else:
        return
    if state == previous:
        return
    store.replace_session_recovery(session_id, previous, state, expected_conversation=conv)


def _record_interruption(
    store: ConversationStore, conv: Conversation, *, interrupted_at: int | None = None
) -> None:
    """Retain interruption intent even when orphan settlement later clears status."""
    from omnigent.server.child_session_recovery import _restorable

    if (
        not conv.host_id
        or not conv.runner_id
        or conv.parent_conversation_id is not None
        or not _restorable(conv)
        or conv.pending_elicitation_count
        or conv.live_status == "waiting"
        or (
            conv.live_status == "failed"
            and conv.labels.get("omnigent.last_task_error_code")
            not in {"runner_disconnected", "runner_interrupted", "server_restarted"}
        )
    ):
        return
    previous = store.get_session_recovery(conv.id)
    if (
        previous is None
        or previous.host_id != conv.host_id
        or previous.runner_id != conv.runner_id
    ):
        return
    if previous.phase == "active":
        if interrupted_at is None:
            interrupted_at = (
                conv.runner_last_seen
                if conv.live_status != "failed"
                else store.get_session_interruption_time(conv.id)
            )
        # Disconnect cleanup can clear liveness; witnessed turn start bounds its age.
        if interrupted_at is None:
            interrupted_at = previous.interrupted_at
        recovery = replace(previous, phase="pending", interrupted_at=interrupted_at)
    elif previous.phase == "submitted" and previous.runner_id == conv.runner_id:
        recovery = replace(previous, phase="pending", attempt_id=None)
    else:
        return
    store.replace_session_recovery(conv.id, previous, recovery, expected_conversation=conv)


def _stop_recovery(
    store: ConversationStore,
    conv: Conversation,
    *,
    only_pending: bool = False,
    response_id: str | None = None,
) -> None:
    """Fence one episode without superseding newly accepted input."""
    if conv.host_id is None or conv.runner_id is None:
        return
    previous = store.get_session_recovery(conv.id)
    if (previous is None and only_pending) or (
        response_id is not None
        and (
            previous is None or response_id != (previous.next_response_id or previous.response_id)
        )
    ):
        return
    while True:
        stopped = replace(
            previous or SessionRecovery(conv.host_id, conv.runner_id, now_epoch()),
            phase="stopped",
            response_id=(previous.next_response_id or previous.response_id) if previous else None,
            next_response_id=None,
        )
        # Already fenced at this response: rewriting the same row changes nothing.
        if stopped == previous:
            return
        # Accepted input clears the episode atomically; output must not defeat its fence.
        if store.replace_session_recovery(
            conv.id, previous, stopped, expected_conversation=conv if previous is None else None
        ):
            return
        # Stores without this optional contract must keep their normal Stop path.
        current = store.get_session_recovery(conv.id)
        if current is None or current == previous:
            return
        if previous is None:
            latest = store.get_conversation(conv.id)
            if latest is None or latest.next_position != conv.next_position:
                return
        elif (current.next_response_id or current.response_id) != (
            previous.next_response_id or previous.response_id
        ) or current.host_id != previous.host_id:
            return
        previous = current


class HostSessionRecoverer:
    """One bounded pass per host request; never provisions or wakes compute."""

    def __init__(
        self,
        store: ConversationStore,
        hosts: HostRegistry,
        host_store: HostStore,
        runners: RunnerRouter,
        initializer: RunnerSessionInitializer,
        sandbox_config: ManagedSandboxDeployment | None = None,
        *,
        deployment_gate: DeploymentGate = False,
        recovery_prompt: str | None = None,
        startup_inputs: ManagedStartupInputs | None = None,
        app: Any = None,
    ) -> None:
        self.store = store
        self.hosts = hosts
        self.host_store = host_store
        self.runners = runners
        self.initializer = initializer
        self.sandbox_config = sandbox_config
        self.deployment_gate = deployment_gate
        self.recovery_prompt = recovery_prompt
        # Saved-input service and app: queued input is delivered through the send path.
        self.startup_inputs = startup_inputs
        self.app = app
        # host id -> connected_at of the connection whose open episodes were listed. The
        # label scan behind that listing isn't indexed by phase, and only a fresh
        # connection's resumes need the head start, so later passes skip it.
        self._candidates_listed: dict[str, float] = {}
        self._retirement_tasks: set[asyncio.Task[None]] = set()
        self._validate_prompt(recovery_prompt)
        for config in sandbox_config.configs if sandbox_config is not None else ():
            settings = (config.host_config or {}).get("host", {})
            if not isinstance(settings, dict):
                continue
            prompt = settings.get("recovery_prompt")
            self._validate_prompt(prompt)

    @staticmethod
    def _validate_prompt(prompt: object) -> None:
        if prompt is not None and (
            not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 8000
        ):
            raise ValueError("recovery_prompt must contain 1 to 8000 characters")

    def prompt(self, host_id: str | None) -> str:
        """Resolve administrator policy without waking or changing the host."""
        custom = self.recovery_prompt
        host = self.host_store.get_host(host_id) if host_id else None
        if host is not None and host.sandbox_provider and self.sandbox_config is not None:
            config = self.sandbox_config.for_provider(host.sandbox_provider)
            settings = (config.host_config or {}).get("host", {}) if config is not None else {}
            if isinstance(settings, dict):
                custom = settings.get("recovery_prompt", custom)
        return (
            f"{RECOVERY_NOTICE}\n{custom.strip()}" if isinstance(custom, str) else RECOVERY_PROMPT
        )

    def enabled(self, host_id: str | None) -> bool:
        if (
            not self.store.supports_session_recovery
            or not host_id
            or not deployment_gate_enabled(self.deployment_gate, "host_session_recovery")
        ):
            return False
        connection = self.hosts.get(host_id)
        if connection is None or connection.hello.recover_interrupted_sessions is not True:
            return False
        host = self.host_store.get_host(host_id)
        return host is not None and host.deleted_at is None and host.user_id == connection.owner

    def record_interruption(
        self, conv: Conversation, *, interrupted_at: int | None = None
    ) -> None:
        if self.store.supports_session_recovery:
            _record_interruption(self.store, conv, interrupted_at=interrupted_at)

    def record_turn(
        self,
        session_id: str,
        runner_id: str | None,
        response_id: str | None,
        *,
        finished: bool,
        conversation: Conversation | None = None,
    ) -> None:
        record_turn(
            self.store,
            session_id,
            runner_id,
            response_id,
            finished=finished,
            conversation=conversation,
        )

    def stop_recovery(self, conv: Conversation, *, only_pending: bool = False) -> None:
        if self.store.supports_session_recovery:
            _stop_recovery(self.store, conv, only_pending=only_pending)

    def admit_turn(self, session_id: str, recovery_id: str) -> bool:
        """Revalidate durable authorization after runner setup, before starting work."""
        if not deployment_gate_enabled(self.deployment_gate, "host_session_recovery"):
            return False
        recovery = self.store.get_session_recovery(session_id)
        if (
            recovery is None
            or recovery.phase != "dispatching"
            or recovery.attempt_id != recovery_id
            or recovery.launch_runner_id != recovery.runner_id
            or recovery.retry_at <= now_epoch()
            or now_epoch() - recovery.interrupted_at > RECOVERY_MAX_AGE_S
        ):
            return False
        # A callback may reach another replica; the durable dispatch carries
        # admission from the replica holding the authenticated host connection.
        if self.hosts.get(recovery.host_id) is not None and not self.enabled(recovery.host_id):
            return False
        return self.store.admit_session_recovery(session_id, recovery)

    def schedule_retirement(self, connection: HostConnection) -> None:
        """Keep opt-out bookkeeping independent of normal host connection handling."""

        async def retire() -> None:
            try:
                await self.retire_disabled(connection)
            except Exception:
                _logger.exception("Host recovery retirement failed for %s", connection.host_id)

        task = asyncio.create_task(retire(), name=f"host-recovery-retire-{connection.host_id}")
        self._retirement_tasks.add(task)
        task.add_done_callback(self._retirement_tasks.discard)

    async def shutdown(self) -> None:
        """Drain connection bookkeeping when the server stops."""
        tasks = list(self._retirement_tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def retire_disabled(self, connection: HostConnection) -> None:
        """Opting out closes existing episodes without storing a host preference."""
        self._candidates_listed.pop(connection.host_id, None)
        host = await asyncio.to_thread(self.host_store.get_host, connection.host_id)
        if (
            not self.store.supports_session_recovery
            or host is None
            or host.user_id != connection.owner
            or await asyncio.to_thread(self.enabled, connection.host_id)
        ):
            return
        after = None
        while self.hosts.get(connection.host_id) is connection:
            ids = await asyncio.to_thread(
                self.store.list_host_conversation_ids, connection.host_id, after=after
            )
            for session_id in ids:
                if self.hosts.get(connection.host_id) is not connection:
                    return
                previous = await asyncio.to_thread(self.store.get_session_recovery, session_id)
                if previous is not None and previous.phase not in {"stopped", "failed"}:
                    await asyncio.to_thread(
                        self.store.replace_session_recovery,
                        session_id,
                        previous,
                        replace(previous, phase="stopped"),
                    )
            if len(ids) < 32:
                return
            after = ids[-1]

    async def recover(self, connection: HostConnection, live_runners: list[str]) -> None:
        host = await asyncio.to_thread(self.host_store.get_host, connection.host_id)
        if (
            not await asyncio.to_thread(self.enabled, connection.host_id)
            or not connection.hello.recover_interrupted_sessions
            or host is None
            or host.deleted_at is not None
            or host.user_id != connection.owner
        ):
            await self.retire_disabled(connection)
            return
        recovery_pass = _RecoveryPass()
        try:
            await self._walk_host(connection, live_runners, recovery_pass)
        except BaseException:
            # A teardown cancels the pass; its launches would otherwise poll until the
            # connection is deregistered, which happens only after the teardown waits.
            for task in recovery_pass.launches:
                task.cancel()
            raise
        finally:
            # The pass ends with its launches, so the next pass, which starts only once
            # this one is done, never claims a session one of them is still driving.
            for result in await asyncio.gather(*recovery_pass.launches, return_exceptions=True):
                if isinstance(result, str):
                    outcome = result
                elif isinstance(result, asyncio.CancelledError):
                    outcome = "cancelled"
                else:
                    outcome = "error"
                if isinstance(result, Exception):
                    _logger.error(
                        "Host session recovery launch failed host=%s",
                        connection.host_id,
                        exc_info=result,
                    )
                recovery_pass.launch_outcomes[outcome] += 1
                if outcome == "launched":
                    recovery_pass.launched += 1
            _logger.info(
                "Host session recovery pass host=%s candidates=%d scanned=%d launched=%d "
                "rechecked=%d duration_s=%.2f candidate_outcomes=%s launch_outcomes=%s",
                connection.host_id,
                len(recovery_pass.candidates),
                recovery_pass.scanned,
                recovery_pass.launched,
                len(recovery_pass.rechecks),
                time.monotonic() - recovery_pass.started,
                dict(sorted(recovery_pass.candidate_outcomes.items())),
                dict(sorted(recovery_pass.launch_outcomes.items())),
            )

    async def _walk_host(
        self,
        connection: HostConnection,
        live_runners: list[str],
        recovery_pass: _RecoveryPass,
    ) -> None:
        # A restart's open episodes go first, so a host with many older sessions doesn't
        # delay its resumes behind a walk over them. The full walk still follows for the
        # queued inputs and orphaned cards that have no open episode.
        if self._candidates_listed.get(connection.host_id) != connection.connected_at:
            walked = await self._walk_candidates(connection, live_runners, recovery_pass)
            if walked is False:
                return
            if walked:
                self._candidates_listed[connection.host_id] = connection.connected_at
        after = None
        while True:
            ids = await asyncio.to_thread(
                self.store.list_host_conversation_ids,
                connection.host_id,
                after=after,
                limit=_HOST_PAGE_SIZE,
            )
            for session_id in ids:
                if self.hosts.get(connection.host_id) is not connection:
                    return
                if session_id in recovery_pass.candidates:
                    continue
                await self._visit(
                    connection,
                    session_id,
                    live_runners,
                    recovery_pass,
                    first_look=True,
                    candidate=False,
                )
            if len(ids) < _HOST_PAGE_SIZE:
                break
            after = ids[-1]
        # A session held only until its cut runner's stamp is old enough is visited again
        # then, rather than a pass later. A fresh stamp comes of age within one ping plus
        # slack, so the wait is short.
        for session_id, release_at in sorted(recovery_pass.rechecks.items(), key=lambda x: x[1]):
            delay = release_at - time.time()
            if delay > 0:
                await _asyncio_sleep(delay)
            if self.hosts.get(connection.host_id) is not connection:
                return
            await self._visit(
                connection,
                session_id,
                live_runners,
                recovery_pass,
                first_look=False,
                candidate=False,
            )

    async def _walk_candidates(
        self,
        connection: HostConnection,
        live_runners: list[str],
        recovery_pass: _RecoveryPass,
    ) -> bool | None:
        """Visit the host's open episodes first.

        :returns: ``False`` when the connection was replaced meanwhile, ``None`` when the
            listing failed, so the next pass lists again.
        """
        after = None
        while True:
            try:
                ids = await asyncio.to_thread(
                    self.store.list_host_open_recovery_ids,
                    connection.host_id,
                    after=after,
                    limit=_HOST_PAGE_SIZE,
                )
            except Exception:
                # A priority, not a gate: the full walk still reaches every session.
                _logger.warning(
                    "Host session recovery candidate listing failed host=%s",
                    connection.host_id,
                    exc_info=True,
                )
                return None
            for session_id in ids:
                if self.hosts.get(connection.host_id) is not connection:
                    return False
                recovery_pass.candidates.add(session_id)
                await self._visit(
                    connection,
                    session_id,
                    live_runners,
                    recovery_pass,
                    first_look=True,
                    candidate=True,
                )
            if len(ids) < _HOST_PAGE_SIZE:
                return True
            after = ids[-1]

    async def _visit(
        self,
        connection: HostConnection,
        session_id: str,
        live_runners: list[str],
        recovery_pass: _RecoveryPass,
        *,
        first_look: bool,
        candidate: bool,
    ) -> None:
        """Run one session's recovery step and record what it did in the pass."""
        try:
            outcome = await self._recover_session(
                connection,
                session_id,
                live_runners,
                recovery_pass=recovery_pass,
            )
        except Exception:
            _logger.exception("Host session recovery failed for %s", session_id)
            outcome = "error"
        if first_look:
            recovery_pass.scanned += 1
        if outcome == "launched":
            recovery_pass.launched += 1
        if candidate:
            recovery_pass.candidate_outcomes[outcome] += 1

    async def _settle_orphaned_cards(
        self, conv: Conversation, live_runners: list[str]
    ) -> Conversation | None:
        """
        Clear a stored card count and waiting status that nothing can still answer.

        A card left by a dropped runner is cleared by a timer on the server that
        published it, so a server restart loses that clear and the stored count
        outlives the runner, blocking recovery for good. This replica holds the
        host's connection and so its runners, so a card absent from its index has
        no live server to be answered on.

        :param conv: The session as read, bound to this replica's host.
        :param live_runners: Runners the host reported alive when it connected.
        :returns: The session as stored after any settlement.
        """
        from omnigent.runtime import pending_elicitations
        from omnigent.server import session_live_state
        from omnigent.server.routes.sessions import _publish_status

        if (
            conv.runner_id is None
            or conv.runner_id in live_runners
            or self.runners.runner_is_online(conv.runner_id)
            or runner_seen_is_fresh(conv.runner_last_seen, now=now_epoch())
            or pending_elicitations.count_for(conv.id)
        ):
            return conv
        if conv.pending_elicitation_count:
            repair = session_live_state.reconcile_pending_count(
                conv.id, conv.pending_elicitation_count, runner_id=conv.runner_id
            )
            if repair is None:
                return conv
            await asyncio.wrap_future(repair)
        fresh = await asyncio.to_thread(self.store.get_conversation, conv.id)
        if fresh is None or fresh.pending_elicitation_count or fresh.live_status != "waiting":
            return fresh
        if not await asyncio.to_thread(
            self.store.settle_orphaned_live_status,
            conv.id,
            now_epoch() - RUNNER_LIVENESS_TTL_S,
        ):
            return fresh
        # A card published while the settle ran keeps its own status.
        if not pending_elicitations.count_for(conv.id):
            _publish_status(
                conv.id, "idle", persist_live_status=False, settles_scheduled_run=False
            )
        return await asyncio.to_thread(self.store.get_conversation, conv.id)

    async def _cut_runner_status(
        self,
        connection: HostConnection,
        conv: Conversation,
        recovery: SessionRecovery | None,
        live_runners: list[str],
    ) -> str | None:
        """The host's answer about a cut runner whose liveness stamp is still fresh.

        :returns: ``None`` when the question doesn't apply, else the host's answer, e.g.
            ``"dead"``.
        """
        from omnigent.server.routes.sessions import _query_host_runner_status

        if (
            recovery is None
            or recovery.phase not in {"active", "pending", "submitted"}
            or conv.runner_id is None
            or conv.runner_id in live_runners
        ):
            return None
        return await _query_host_runner_status(connection, self.hosts, conv.runner_id)

    async def _recover_session(
        self,
        connection: HostConnection,
        session_id: str,
        live_runners: list[str],
        *,
        recovery_pass: _RecoveryPass | None = None,
        staggered: bool = False,
    ) -> str:
        """Take one session's next recovery step.

        :param recovery_pass: The pass this step is in. A resume then starts in the
            background, spaced from the pass's other launches, and the pass waits for it.
        :param staggered: This step already waited out the launch spacing.
        :returns: What the step did, for the pass's log, e.g. ``"launch_started"`` or
            ``"runner_fresh"``.
        """
        from omnigent.server.child_session_recovery import _restorable
        from omnigent.server.routes.sessions import (
            _query_host_runner_status,
        )

        if self.hosts.get(connection.host_id) is not connection or not await asyncio.to_thread(
            self.enabled, connection.host_id
        ):
            return "connection_gone"
        conv = await asyncio.to_thread(self.store.get_conversation, session_id)
        if conv is None:
            return "missing"
        if (
            conv.host_id != connection.host_id
            or conv.parent_conversation_id is not None
            or not _restorable(conv)
            or is_session_closed(conv.labels, conv.title, conversation_id=conv.id)
        ):
            return "ineligible"
        owner = await asyncio.to_thread(self.store.get_session_owner, session_id, owner_only=True)
        if owner is not None and owner != connection.owner:
            return "other_owner"
        if conv.pending_elicitation_count or conv.live_status == "waiting":
            settled = await self._settle_orphaned_cards(conv, live_runners)
            if (
                settled is None
                or settled.pending_elicitation_count
                or settled.live_status == "waiting"
            ):
                return "waiting_card"
            conv = settled
        queued = await asyncio.to_thread(self.store.list_pending_inputs, session_id)
        if queued:
            await self._deliver_queued_input(conv, queued, live_runners)
            return "queued_input"
        recovery = await asyncio.to_thread(self.store.get_session_recovery, session_id)
        if recovery is not None:
            if recovery.response_id is None:
                return "no_turn"
            if recovery.host_id != connection.host_id:
                return "other_host"
            if recovery.runner_id != conv.runner_id:
                if (
                    recovery.phase != "launching"
                    or conv.runner_id is None
                    or conv.runner_id != recovery.launch_runner_id
                ):
                    return "rebind_mismatch"
                # Binding and intent commit separately in split-DB stores.
                # Finish a launch interrupted between those two writes.
                rebound = replace(recovery, runner_id=conv.runner_id)
                if not await asyncio.to_thread(
                    self.store.replace_session_recovery, session_id, recovery, rebound
                ):
                    return "rebind_raced"
                recovery = rebound
            if recovery.phase == "dispatching":
                if recovery.retry_at <= now_epoch():
                    await self._fail(
                        conv, recovery, "Continuation delivery could not be confirmed."
                    )
                return "dispatching"
        online = bool(conv.runner_id and self.runners.runner_is_online(conv.runner_id))
        if recovery is not None and recovery.phase == "launching" and online:
            await self._continue(connection, conv, recovery)
            return "continued"
        if online:
            return "runner_online"
        # A cut runner's stamp outlives it by up to the liveness TTL. Ask the host, which
        # restarted with no memory of the runner, so a fresh stamp doesn't hold the resume.
        status: str | None = None
        if runner_seen_is_fresh(conv.runner_last_seen):
            status = await self._cut_runner_status(connection, conv, recovery, live_runners)
            if not _stamp_released(status, conv.runner_last_seen):
                if (
                    status == "unknown"
                    and recovery_pass is not None
                    and conv.runner_last_seen is not None
                    and session_id not in recovery_pass.rechecks
                ):
                    recovery_pass.rechecks[session_id] = _stamp_release_at(conv.runner_last_seen)
                return "runner_fresh"
        if (
            recovery is not None
            and recovery.phase in {"pending", "launching", "submitted"}
            and (
                now_epoch() - recovery.interrupted_at > RECOVERY_MAX_AGE_S
                or (
                    recovery.attempts >= MAX_RECOVERY_ATTEMPTS and recovery.retry_at <= now_epoch()
                )
            )
        ):
            await self._fail(
                conv, recovery, "Automatic session recovery exhausted its retry budget."
            )
            return "exhausted"
        if conv.runner_id in live_runners:
            return "runner_live"
        if recovery is None or recovery.phase == "active":
            await asyncio.to_thread(self.record_interruption, conv)
            recovery = await asyncio.to_thread(self.store.get_session_recovery, session_id)
        if (
            recovery is None
            or recovery.host_id != connection.host_id
            or recovery.runner_id != conv.runner_id
        ):
            return "no_episode"
        if recovery.phase in {"active", "failed", "stopped"} or recovery.response_id is None:
            return "no_turn"
        if conv.runner_id:
            if status is None:
                status = await _query_host_runner_status(connection, self.hosts, conv.runner_id)
            if status not in {"dead", "unknown"}:
                return "runner_alive"
        if recovery.phase == "submitted":
            await asyncio.to_thread(self.record_interruption, conv)
            recovery = await asyncio.to_thread(self.store.get_session_recovery, session_id)
            if recovery is None or recovery.phase != "pending":
                return "not_pending"
        now = now_epoch()
        if recovery.retry_at > now:
            return "retry_later"
        if (
            recovery.attempts >= MAX_RECOVERY_ATTEMPTS
            or now - recovery.interrupted_at > RECOVERY_MAX_AGE_S
        ):
            await self._fail(
                conv, recovery, "Automatic session recovery exhausted its retry budget."
            )
            return "exhausted"
        if recovery_pass is not None and not staggered:
            delay = recovery_pass.launch_delay()
            if delay > 0:
                await _asyncio_sleep(delay)
                # Everything above was read before the wait, and a runner may have
                # re-stamped or input arrived since, so the step starts over.
                return await self._recover_session(
                    connection,
                    session_id,
                    live_runners,
                    recovery_pass=recovery_pass,
                    staggered=True,
                )
        attempt = replace(
            recovery,
            phase="launching",
            attempts=recovery.attempts + 1,
            attempt_id=uuid4().hex,
            retry_at=now + RECOVERY_ATTEMPT_S,
            launch_runner_id=None,
        )
        if not await asyncio.to_thread(
            self.store.replace_session_recovery, session_id, recovery, attempt
        ):
            return "raced"
        if recovery_pass is not None:
            recovery_pass.last_launch = time.monotonic()
            recovery_pass.launches.append(
                asyncio.create_task(
                    self._drive_launch(connection, conv, attempt),
                    name=f"host-recovery-launch:{session_id}",
                )
            )
            return "launch_started"
        return await self._drive_launch(connection, conv, attempt)

    async def _drive_launch(
        self, connection: HostConnection, conv: Conversation, attempt: SessionRecovery
    ) -> str:
        """Launch the claimed resume, wait for its runner, and continue the cut turn.

        :returns: What the launch did, e.g. ``"launched"`` or ``"launch_failed"``.
        """
        from omnigent.server.child_session_recovery import _restorable
        from omnigent.server.routes.sessions import _launch_runner_on_host

        session_id = conv.id
        try:
            async with asyncio.timeout(RECOVERY_ATTEMPT_S):
                # Reuse admission and binding tokens; do not call ensure_runner_connected,
                # whose lazy wake path is allowed to mutate provider compute.
                launch = await _launch_runner_on_host(
                    conv,
                    self.store,
                    self.hosts,
                    connection,
                    recovery=attempt,
                    recovery_allowed=lambda: (
                        self.hosts.get(connection.host_id) is connection
                        and self.enabled(connection.host_id)
                    ),
                )
                current = await asyncio.to_thread(self.store.get_session_recovery, session_id)
                if current is None or current.attempt_id != attempt.attempt_id:
                    return "superseded"
                if current.phase != "launching":
                    return "superseded"
                attempt = current
                if launch.error or launch.error_code:
                    raise RuntimeError(launch.error or launch.error_code)
                if launch.runner_id != attempt.launch_runner_id:
                    return "superseded"
                while not self.runners.runner_is_online(launch.runner_id):
                    if self.hosts.get(connection.host_id) is not connection:
                        return "connection_gone"
                    if (
                        await asyncio.to_thread(self.store.get_session_recovery, session_id)
                        != attempt
                    ):
                        return "superseded"
                    await asyncio.sleep(0.25)
                fresh = await asyncio.to_thread(self.store.get_conversation, session_id)
                if (
                    fresh is None
                    or fresh.host_id != connection.host_id
                    or fresh.runner_id != launch.runner_id
                    or not _restorable(fresh)
                    or fresh.pending_elicitation_count
                ):
                    return "superseded"
                await self._continue(connection, fresh, attempt)
                return "launched"
        except (TimeoutError, RuntimeError, ConnectionError) as exc:
            if not await asyncio.to_thread(self.enabled, connection.host_id):
                return "connection_gone"
            retry = replace(
                attempt,
                phase="pending",
                retry_at=now_epoch() + RECOVERY_RETRY_S * 2 ** (attempt.attempts - 1),
            )
            await asyncio.to_thread(
                self.store.replace_session_recovery, session_id, attempt, retry
            )
            if attempt.attempts >= MAX_RECOVERY_ATTEMPTS:
                await self._fail(conv, retry, f"Automatic session recovery stopped: {exc}")
            return "launch_failed"

    async def _deliver_queued_input(
        self, conv: Conversation, queued: list[ConversationItem], live_runners: list[str]
    ) -> None:
        """Deliver saved input through the send path once its host is back.

        A refused launch fails the input there, so later passes skip it. A submitted head
        waits for its receipt and is never sent again.
        """
        startup = self.startup_inputs
        if startup is None or self.app is None or conv.labels.get(STARTUP_LABEL) == "cancelled":
            return
        head = next((item for item in queued if item.status != "failed"), None)
        if head is None:
            return
        if conv.runner_id and self.runners.runner_is_online(conv.runner_id):
            await startup.deliver_pending(self.app, conv.id, conv)
            return
        if head.status != "in_progress":
            return
        if conv.runner_id in live_runners or runner_seen_is_fresh(conv.runner_last_seen):
            return
        await startup._deliver(self.app, conv.id, head)

    async def _continue(
        self, connection: HostConnection, conv: Conversation, attempt: SessionRecovery
    ) -> None:
        import httpx

        assert conv.runner_id is not None
        prompt = await asyncio.to_thread(self.prompt, connection.host_id)
        if (
            self.hosts.get(connection.host_id) is not connection
            or not connection.hello.recover_interrupted_sessions
            or not await asyncio.to_thread(self.enabled, connection.host_id)
            or attempt.runner_id != conv.runner_id
            or attempt.launch_runner_id != conv.runner_id
        ):
            return
        if now_epoch() - attempt.interrupted_at > RECOVERY_MAX_AGE_S:
            await self._fail(conv, attempt, "Automatic session recovery exceeded its deadline.")
            return
        routed = await asyncio.to_thread(self.runners.client_for_existing_conversation, conv.id)
        if routed is None or routed.runner_id != conv.runner_id:
            raise ConnectionError("runner disconnected before continuation")
        from omnigent.server.child_session_recovery import _restorable

        fresh = await asyncio.to_thread(self.store.get_conversation, conv.id)
        if (
            fresh is None
            or not await asyncio.to_thread(self.enabled, connection.host_id)
            or self.hosts.get(connection.host_id) is not connection
            or fresh.host_id != conv.host_id
            or fresh.runner_id != conv.runner_id
            or not _restorable(fresh)
            or fresh.pending_elicitation_count
            or fresh.live_status == "waiting"
        ):
            return
        prompt = with_reask(
            prompt, await asyncio.to_thread(unanswered_questions, self.store, conv.id)
        )
        dispatch = replace(attempt, phase="dispatching", runner_id=conv.runner_id)
        if not await asyncio.to_thread(
            self.store.replace_session_recovery,
            conv.id,
            attempt,
            dispatch,
            expected_conversation=fresh,
        ):
            return
        if (
            not await asyncio.to_thread(self.enabled, connection.host_id)
            or self.hosts.get(connection.host_id) is not connection
            or await asyncio.to_thread(self.store.get_session_recovery, conv.id) != dispatch
        ):
            await asyncio.to_thread(
                self.store.replace_session_recovery,
                conv.id,
                dispatch,
                replace(dispatch, phase="stopped"),
            )
            return
        try:
            response = await self.initializer.initialize(
                conv,
                routed.client,
                timeout=SESSION_HANDSHAKE_DEADLINE_S,
                resume_interrupted_turn=True,
                recovery_id=attempt.attempt_id,
                recovery_prompt=prompt,
                trigger="host_recovery",
            )
            response.raise_for_status()
        except (httpx.HTTPError, ConnectionError):
            await self._fail(conv, dispatch, "Continuation delivery could not be confirmed.")
            return
        submitted = response.json().get("recovery_turn") == "recovery_prompt"
        await asyncio.to_thread(
            self.store.replace_session_recovery,
            conv.id,
            dispatch,
            replace(dispatch, phase="submitted" if submitted else "stopped"),
        )

    async def _fail(self, conv: Conversation, recovery: SessionRecovery, reason: str) -> None:
        from omnigent.server.routes.sessions import (
            _persist_session_status_error_labels,
            _publish_status,
        )

        if not await asyncio.to_thread(self.enabled, conv.host_id):
            return
        if not await asyncio.to_thread(
            self.store.replace_session_recovery,
            conv.id,
            recovery,
            replace(recovery, phase="failed"),
        ):
            return
        error = ErrorDetail(
            code="session_recovery_failed",
            message="Automatic resume failed. Please send a new message to continue.",
        )
        _logger.warning("Automatic resume failed for session=%s: %s", conv.id, reason)
        _publish_status(conv.id, "failed", error, failure_origin="host_session_recovery")
        await _persist_session_status_error_labels(conv.id, error, self.store)
