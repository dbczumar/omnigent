"""Host-requested continuation uses durable claims and yields to user intent."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass, replace
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import httpx
import pytest

from omnigent.db.utils import generate_agent_id
from omnigent.entities import (
    ConversationItem,
    FunctionCallData,
    FunctionCallOutputData,
    MessageData,
    NewConversationItem,
)
from omnigent.errors import ErrorCode, OmnigentError
from omnigent.host.frames import (
    HARNESS_NOT_CONFIGURED_ERROR_CODE,
    HostLaunchRunnerFrame,
    decode_host_frame,
)
from omnigent.host.host_load import HostLoad
from omnigent.runner.identity import token_bound_runner_id
from omnigent.runtime import pending_elicitations
from omnigent.server import host_session_recovery, session_live_state
from omnigent.server.host_session_recovery import (
    HostSessionRecoverer,
    record_turn,
    unanswered_questions,
    with_reask,
)
from omnigent.server.managed_hosts import ManagedSandboxConfig, ManagedSandboxDeployment
from omnigent.server.routes._sessions.helpers import _launch_runner_on_host_impl
from omnigent.server.startup_inputs import ManagedStartupInputs
from omnigent.session_recovery import (
    RECOVERY_MAX_AGE_S,
    RECOVERY_NOTICE,
    RECOVERY_PROMPT,
)
from omnigent.stores.agent_store.sqlalchemy_store import SqlAlchemyAgentStore
from omnigent.stores.conversation_store import PENDING_INPUT_RESPONSE_ID, RUNNER_LIVENESS_TTL_S
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.util.session_lifecycle import CLOSED_LABEL_KEY, CLOSED_LABEL_VALUE


@pytest.fixture
def recovery(db_uri: str, monkeypatch: pytest.MonkeyPatch) -> Any:
    store = SqlAlchemyConversationStore(db_uri)
    agent = SqlAlchemyAgentStore(db_uri).create(generate_agent_id(), "recovery", "bundle")
    host_id = "a" * 32
    conv = store.create_conversation(
        agent_id=agent.id, host_id=host_id, workspace="/workspace", runner_id="old"
    )
    store.set_session_live_status(conv.id, "running")
    store.touch_runner_liveness(["old"], 1000)
    conv = store.get_conversation(conv.id)
    connection = SimpleNamespace(
        host_id=host_id,
        owner="owner",
        hello=SimpleNamespace(recover_interrupted_sessions=True),
        registered_with_managed_token=False,
        connected_at=time.time() - 40,
    )
    hosts = Mock(get=lambda _: connection)
    host = SimpleNamespace(
        host_id=host_id,
        sandbox_provider=None,
        deleted_at=None,
        user_id="owner",
    )
    host_store = Mock(get_host=Mock(return_value=host))
    host_config: dict[str, object] = {"host": {"recover_interrupted_sessions": True}}
    sandbox_config = ManagedSandboxDeployment.single(
        ManagedSandboxConfig(
            server_url="https://server.example.test",
            launcher_factory=Mock(),
            token_ttl_s=3600,
            provider="test",
            host_config=host_config,
        )
    )
    online: set[str] = set()
    runners = Mock(
        runner_is_online=lambda runner_id: runner_id in online,
        client_for_existing_conversation=lambda _: SimpleNamespace(runner_id="new", client=Mock()),
    )
    initializer = Mock(
        initialize=AsyncMock(
            return_value=httpx.Response(
                201,
                json={"recovery_turn": "recovery_prompt", "status": "running"},
                request=httpx.Request("POST", "http://runner/v1/sessions"),
            )
        )
    )

    async def launch(launched: Any, *_args: Any, **_kwargs: Any) -> Any:
        session_id = launched.id
        intent = store.get_session_recovery(session_id)
        launching = replace(intent, launch_runner_id="new")
        store.replace_session_recovery(session_id, intent, launching)
        store.replace_runner_id(session_id, "new")
        store.replace_session_recovery(session_id, launching, replace(launching, runner_id="new"))
        online.add("new")
        return SimpleNamespace(runner_id="new", error=None, error_code=None)

    launch_mock = AsyncMock(side_effect=launch)
    monkeypatch.setattr("omnigent.server.routes.sessions._launch_runner_on_host", launch_mock)
    monkeypatch.setattr(
        "omnigent.server.routes.sessions._query_host_runner_status", AsyncMock(return_value="dead")
    )
    publish_status = Mock()
    monkeypatch.setattr("omnigent.server.routes.sessions._publish_status", publish_status)
    monkeypatch.setattr(
        "omnigent.server.routes.sessions._persist_session_status_error_labels", AsyncMock()
    )
    clock = [1000]
    monkeypatch.setattr("omnigent.server.host_session_recovery.now_epoch", lambda: clock[0])
    service = HostSessionRecoverer(
        store,
        hosts,
        host_store,
        runners,
        initializer,
        sandbox_config=sandbox_config,
        deployment_gate=True,
    )
    record_turn(store, conv.id, "old", "turn-1", finished=False)
    return SimpleNamespace(
        service=service,
        store=store,
        conv=conv,
        connection=connection,
        host=host,
        host_config=host_config,
        sandbox_config=sandbox_config,
        initializer=initializer,
        publish_status=publish_status,
        launch=launch_mock,
        online=online,
        clock=clock,
    )


def user_input(
    store: SqlAlchemyConversationStore, session_id: str, text: str = "New work"
) -> None:
    store.append(
        session_id,
        [
            NewConversationItem(
                response_id="user",
                type="message",
                data=MessageData(role="user", content=[{"type": "input_text", "text": text}]),
            )
        ],
    )


@pytest.mark.parametrize(
    "changed",
    [
        None,
        "remote_replica",
        "missing",
        "phase",
        "attempt",
        "deadline",
        "age",
        "deployment",
        "host",
    ],
)
def test_turn_admission_rechecks_durable_attempt_and_policy(
    recovery: Any, changed: str | None
) -> None:
    intent = replace(
        recovery.store.get_session_recovery(recovery.conv.id),
        phase="dispatching",
        attempt_id="attempt",
        launch_runner_id="old",
        retry_at=1100,
    )
    if changed == "phase":
        intent = replace(intent, phase="stopped")
    elif changed == "deadline":
        intent = replace(intent, retry_at=1000)
    elif changed == "age":
        recovery.clock[0] += RECOVERY_MAX_AGE_S + 1
        intent = replace(intent, retry_at=recovery.clock[0] + 100)
    previous = recovery.store.get_session_recovery(recovery.conv.id)
    assert recovery.store.replace_session_recovery(
        recovery.conv.id, previous, None if changed == "missing" else intent
    )
    if changed == "deployment":
        recovery.service.deployment_gate = False
    elif changed == "host":
        recovery.connection.hello.recover_interrupted_sessions = False
    elif changed == "remote_replica":
        recovery.service.hosts.get = Mock(return_value=None)
    assert recovery.service.admit_turn(
        recovery.conv.id, "other-attempt" if changed == "attempt" else "attempt"
    ) is (changed in {None, "remote_replica"})


@pytest.mark.asyncio
@pytest.mark.parametrize("custom_prompt", [None, "Check the task checkpoint before continuing."])
async def test_host_recovery_claim_is_shared_between_replicas(
    recovery: Any, custom_prompt: str | None
) -> None:
    if custom_prompt is not None:
        recovery.host.sandbox_provider = "test"
        recovery.host_config["host"]["recovery_prompt"] = custom_prompt
    service = recovery.service
    other = HostSessionRecoverer(
        recovery.store,
        service.hosts,
        service.host_store,
        service.runners,
        service.initializer,
        sandbox_config=recovery.sandbox_config,
        deployment_gate=True,
    )
    await asyncio.gather(
        service.recover(recovery.connection, []), other.recover(recovery.connection, [])
    )
    recovery.launch.assert_awaited_once()
    recovery.initializer.initialize.assert_awaited_once()
    state = recovery.store.get_session_recovery(recovery.conv.id)
    assert state.phase == "submitted"
    assert state.attempts == 1
    assert recovery.initializer.initialize.call_args.kwargs["recovery_id"] == state.attempt_id
    assert recovery.initializer.initialize.call_args.kwargs["recovery_prompt"] == (
        f"{RECOVERY_NOTICE}\n{custom_prompt}" if custom_prompt is not None else RECOVERY_PROMPT
    )
    await service.recover(recovery.connection, ["new"])
    recovery.initializer.initialize.assert_awaited_once()


def question_call(
    store: SqlAlchemyConversationStore, session_id: str, *, answered: bool = False
) -> None:
    questions = [{"question": "Which color?", "header": "Color", "options": []}]
    items = [
        NewConversationItem(
            response_id="turn-1",
            type="function_call",
            data=FunctionCallData(
                agent="claude",
                name="AskUserQuestion",
                arguments=json.dumps({"questions": questions}),
                call_id="call_q",
            ),
        )
    ]
    if answered:
        items.append(
            NewConversationItem(
                response_id="turn-1",
                type="function_call_output",
                data=FunctionCallOutputData(call_id="call_q", output="Red"),
            )
        )
    store.append(session_id, items)


@pytest.mark.asyncio
async def test_a_turn_cut_on_an_unanswered_question_is_told_to_ask_it_again(
    recovery: Any,
) -> None:
    question_call(recovery.store, recovery.conv.id)
    await recovery.service.recover(recovery.connection, [])
    recovery.initializer.initialize.assert_awaited_once()
    assert recovery.initializer.initialize.call_args.kwargs["recovery_prompt"] == with_reask(
        RECOVERY_PROMPT, ["Which color?"]
    )


@pytest.fixture
def live_state(recovery: Any) -> Any:
    session_live_state.configure(recovery.store)
    yield recovery
    session_live_state.submit("test barrier", lambda: None).result(timeout=10)
    session_live_state.configure(None)
    pending_elicitations.reset_for_tests()


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["waiting", "running"])
async def test_a_card_its_dead_runner_left_behind_does_not_block_recovery(
    live_state: Any, status: str
) -> None:
    # As left by a server that restarted before its deferred card clear ran.
    store, session_id = live_state.store, live_state.conv.id
    question_call(store, session_id)
    store.set_pending_elicitation_count(session_id, 1)
    store.set_session_live_status(session_id, status)
    live_state.clock[0] += RUNNER_LIVENESS_TTL_S + 1
    await live_state.service.recover(live_state.connection, [])
    live_state.initializer.initialize.assert_awaited_once()
    assert live_state.initializer.initialize.call_args.kwargs["recovery_prompt"] == with_reask(
        RECOVERY_PROMPT, ["Which color?"]
    )
    assert not store.get_conversation(session_id).pending_elicitation_count


@pytest.mark.asyncio
@pytest.mark.parametrize("holder", ["this_server", "live_runner", "online_runner", "closed"])
async def test_a_card_that_can_still_be_answered_keeps_the_session_waiting(
    live_state: Any, holder: str
) -> None:
    store, session_id = live_state.store, live_state.conv.id
    store.set_pending_elicitation_count(session_id, 1)
    store.set_session_live_status(session_id, "waiting")
    live_runners = []
    if holder == "this_server":
        pending_elicitations.record_publish(
            session_id, {"type": "response.elicitation_request", "elicitation_id": "card"}
        )
    elif holder == "live_runner":
        live_runners = ["old"]
    elif holder == "online_runner":
        live_state.online.add("old")
    else:
        store.set_labels(session_id, {CLOSED_LABEL_KEY: CLOSED_LABEL_VALUE})
    live_state.clock[0] += RUNNER_LIVENESS_TTL_S + 1
    await live_state.service.recover(live_state.connection, live_runners)
    live_state.initializer.initialize.assert_not_awaited()
    conv = store.get_conversation(session_id)
    assert conv.pending_elicitation_count == 1
    assert conv.live_status == "waiting"


@pytest.mark.parametrize("case", ["answered", "before_last_user_message", "none"])
def test_only_the_current_turns_open_question_is_asked_again(recovery: Any, case: str) -> None:
    store, session_id = recovery.store, recovery.conv.id
    if case == "answered":
        question_call(store, session_id, answered=True)
    elif case == "before_last_user_message":
        question_call(store, session_id)
        user_input(store, session_id, "Never mind, do something else")
    assert unanswered_questions(store, session_id) == []
    assert with_reask(RECOVERY_PROMPT, []) == RECOVERY_PROMPT


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reason",
    [
        "idle",
        "approval",
        "stopped",
        "survived",
        "other_replica",
        "other_owner",
    ],
)
async def test_ineligible_session_is_not_restarted(
    recovery: Any, reason: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    if reason == "idle":
        record_turn(recovery.store, recovery.conv.id, "old", "turn-1", finished=True)
        recovery.store.set_session_live_status(recovery.conv.id, "idle")
    elif reason == "approval":
        recovery.store.set_pending_elicitation_count(recovery.conv.id, 1)
    elif reason == "stopped":
        recovery.service.stop_recovery(recovery.conv)
    elif reason == "survived":
        recovery.online.add("old")
    elif reason == "other_replica":
        # Another replica holds the tunnel and its fresh stamp; a restarted host answers
        # "unknown" for a runner it did not spawn, which must not release the stamp.
        from omnigent.db.utils import now_epoch

        recovery.store.touch_runner_liveness(["old"], now_epoch())
        monkeypatch.setattr(
            "omnigent.server.routes.sessions._query_host_runner_status",
            AsyncMock(return_value="unknown"),
        )

        async def restamped(_seconds: float) -> None:
            recovery.store.touch_runner_liveness(["old"], now_epoch())

        monkeypatch.setattr(host_session_recovery, "_asyncio_sleep", restamped)
    elif reason == "other_owner":
        recovery.store.get_session_owner = Mock(return_value="someone-else")
    await recovery.service.recover(recovery.connection, [])
    recovery.launch.assert_not_awaited()
    recovery.initializer.initialize.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reason",
    [
        "deployment_off",
        "evaluator_failure",
        "host_opt_out",
        "deleted_host",
        "missing_host",
        "unsupported_store",
        "stale_connection",
    ],
)
async def test_host_and_deployment_gate_execution(recovery: Any, reason: str) -> None:
    service = recovery.service
    if reason == "deployment_off":
        service.deployment_gate = False
    elif reason == "evaluator_failure":
        service.deployment_gate = Mock(side_effect=RuntimeError("flag unavailable"))
    elif reason == "host_opt_out":
        recovery.connection.hello.recover_interrupted_sessions = False
    elif reason == "deleted_host":
        recovery.host.deleted_at = 1000
    elif reason == "missing_host":
        service.host_store.get_host.return_value = None
    elif reason == "stale_connection":
        service.hosts.get = Mock(return_value=None)
    else:
        recovery.store.supports_session_recovery = False
    assert not service.enabled(recovery.conv.host_id)
    await service.recover(recovery.connection, [])
    recovery.launch.assert_not_awaited()
    recovery.initializer.initialize.assert_not_awaited()


@pytest.mark.parametrize(
    "prompt",
    [
        pytest.param("", id="empty"),
        pytest.param(" \n ", id="blank"),
        pytest.param(123, id="number"),
        pytest.param(True, id="boolean"),
        pytest.param("x" * 8001, id="too-long"),
    ],
)
def test_invalid_custom_recovery_prompt_is_rejected(recovery: Any, prompt: object) -> None:
    recovery.host_config["host"]["recovery_prompt"] = prompt
    service = recovery.service
    with pytest.raises(ValueError, match="recovery_prompt must contain 1 to 8000 characters"):
        HostSessionRecoverer(
            service.store,
            service.hosts,
            service.host_store,
            service.runners,
            service.initializer,
            sandbox_config=recovery.sandbox_config,
            deployment_gate=True,
        )


def test_custom_recovery_prompt_accepts_the_maximum_length(recovery: Any) -> None:
    recovery.host.sandbox_provider = "test"
    prompt = "x" * 8000
    recovery.host_config["host"]["recovery_prompt"] = prompt
    service = recovery.service
    configured = HostSessionRecoverer(
        service.store,
        service.hosts,
        service.host_store,
        service.runners,
        service.initializer,
        sandbox_config=recovery.sandbox_config,
        deployment_gate=True,
    )
    assert configured.prompt(recovery.conv.host_id) == f"{RECOVERY_NOTICE}\n{prompt}"


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["pending", "stopped"])
async def test_offline_stop_and_opt_out_close_existing_intent(recovery: Any, phase: str) -> None:
    service = recovery.service
    if phase == "stopped":
        service.stop_recovery(recovery.conv)
    else:
        service.record_interruption(recovery.conv)
    previous = recovery.store.get_session_recovery(recovery.conv.id)
    assert previous.phase == phase
    recovery.connection.hello.recover_interrupted_sessions = False
    recovery.store.replace_session_recovery = Mock(wraps=recovery.store.replace_session_recovery)
    service.record_interruption(recovery.conv)
    service.stop_recovery(recovery.conv)
    service.stop_recovery(recovery.conv, only_pending=True)
    await service.recover(recovery.connection, [])
    assert recovery.store.get_session_recovery(recovery.conv.id).phase == "stopped"
    recovery.launch.assert_not_awaited()
    recovery.initializer.initialize.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["message", "stop", "opt_out", "rebind"])
@pytest.mark.parametrize("stage", ["launch", "routing"])
async def test_user_intent_during_launch_prevents_continuation(
    recovery: Any, action: str, stage: str
) -> None:

    def interrupt() -> None:
        if action == "message":
            user_input(recovery.store, recovery.conv.id)
        elif action == "stop":
            recovery.service.stop_recovery(recovery.conv)
        elif action == "rebind":
            recovery.store.replace_runner_id(recovery.conv.id, "explicit")
        else:
            recovery.connection.hello.recover_interrupted_sessions = False

    if stage == "launch":
        launch = recovery.launch.side_effect

        async def interrupted_launch(*args: Any, **kwargs: Any) -> Any:
            result = await launch(*args, **kwargs)
            interrupt()
            return result

        recovery.launch.side_effect = interrupted_launch
    else:
        route = recovery.service.runners.client_for_existing_conversation

        def interrupted_route(session_id: str) -> Any:
            result = route(session_id)
            interrupt()
            return result

        recovery.service.runners.client_for_existing_conversation = interrupted_route

    await recovery.service.recover(recovery.connection, [])
    recovery.initializer.initialize.assert_not_awaited()


@pytest.mark.asyncio
async def test_accepted_input_before_initial_claim_prevents_recovery(recovery: Any) -> None:
    claim = recovery.store.replace_session_recovery

    def accept_input_before_claim(*args: Any, **kwargs: Any) -> bool:
        user_input(recovery.store, recovery.conv.id)
        return claim(*args, **kwargs)

    recovery.store.replace_session_recovery = accept_input_before_claim
    await recovery.service.recover(recovery.connection, [])
    assert recovery.store.get_session_recovery(recovery.conv.id) is None
    recovery.launch.assert_not_awaited()
    recovery.initializer.initialize.assert_not_awaited()


@pytest.mark.asyncio
async def test_retries_stop_after_three_failures_across_service_restarts(recovery: Any) -> None:
    recovery.launch.side_effect = RuntimeError("runner spawn failed")
    service = recovery.service
    for expected in range(1, 4):
        service = HostSessionRecoverer(
            recovery.store,
            service.hosts,
            service.host_store,
            service.runners,
            service.initializer,
            sandbox_config=recovery.sandbox_config,
            deployment_gate=True,
        )
        await service.recover(recovery.connection, [])
        state = recovery.store.get_session_recovery(recovery.conv.id)
        assert state.attempts == expected
        recovery.clock[0] += 300
    assert state.phase == "failed"
    assert recovery.publish_status.call_args.args[2].message == (
        "Automatic resume failed. Please send a new message to continue."
    )
    assert recovery.publish_status.call_args.kwargs["failure_origin"] == "host_session_recovery"
    await service.recover(recovery.connection, [])
    assert recovery.launch.await_count == 3
    recovery.initializer.initialize.assert_not_awaited()


@pytest.mark.asyncio
async def test_unknown_submission_outcome_is_never_blindly_replayed(recovery: Any) -> None:
    recovery.initializer.initialize.side_effect = httpx.ReadTimeout("ack lost")
    await recovery.service.recover(recovery.connection, [])
    state = recovery.store.get_session_recovery(recovery.conv.id)
    assert state.phase == "failed"
    recovery.online.clear()
    recovery.clock[0] += 300
    await recovery.service.recover(recovery.connection, [])
    recovery.initializer.initialize.assert_awaited_once()


@pytest.mark.parametrize("concurrent_output", [False, True])
def test_stop_survives_store_restart_and_fresh_user_input_reenables_recovery(
    recovery: Any, db_uri: str, concurrent_output: bool
) -> None:
    if concurrent_output:
        recovery.store.append(
            recovery.conv.id,
            [
                NewConversationItem(
                    response_id="turn-1",
                    type="message",
                    data=MessageData(
                        role="assistant",
                        agent="recovery",
                        content=[{"type": "output_text", "text": "Partial output"}],
                    ),
                )
            ],
        )
    recovery.service.stop_recovery(recovery.conv)
    restarted = SqlAlchemyConversationStore(db_uri)
    service = recovery.service
    restarted_service = HostSessionRecoverer(
        restarted,
        service.hosts,
        service.host_store,
        service.runners,
        service.initializer,
        sandbox_config=recovery.sandbox_config,
        deployment_gate=True,
    )
    restarted_service.record_interruption(recovery.conv)
    assert restarted.get_session_recovery(recovery.conv.id).phase == "stopped"
    user_input(restarted, recovery.conv.id)
    restarted_service.record_interruption(recovery.conv)
    assert restarted.get_session_recovery(recovery.conv.id) is None
    record_turn(restarted, recovery.conv.id, "old", "turn-2", finished=False)
    restarted_service.record_interruption(restarted.get_conversation(recovery.conv.id))
    assert restarted.get_session_recovery(recovery.conv.id).phase == "pending"


@pytest.mark.asyncio
@pytest.mark.parametrize("claim_binding_committed", [False, True])
@pytest.mark.parametrize("runner_online", [False, True])
@pytest.mark.parametrize("explicit_rebind", [False, True])
async def test_server_restart_finishes_launch_after_runner_binding_rotation(
    recovery: Any, claim_binding_committed: bool, runner_online: bool, explicit_rebind: bool
) -> None:
    recovery.service.record_interruption(recovery.conv)
    intent = recovery.store.get_session_recovery(recovery.conv.id)
    launching = replace(
        intent, phase="launching", attempts=1, attempt_id="durable", launch_runner_id="new"
    )
    assert recovery.store.replace_session_recovery(recovery.conv.id, intent, launching)
    recovery.store.replace_runner_id(recovery.conv.id, "new")
    if claim_binding_committed:
        assert recovery.store.replace_session_recovery(
            recovery.conv.id, launching, replace(launching, runner_id="new")
        )
    if runner_online:
        recovery.online.add("new")
    if explicit_rebind:
        recovery.store.replace_runner_id(recovery.conv.id, "explicit")
        recovery.online.add("explicit")
    await recovery.service.recover(recovery.connection, ["new"] if runner_online else [])
    if explicit_rebind:
        recovery.launch.assert_not_awaited()
        recovery.initializer.initialize.assert_not_awaited()
        assert recovery.store.get_conversation(recovery.conv.id).runner_id == "explicit"
        return
    assert recovery.launch.await_count == (0 if runner_online else 1)
    recovery.initializer.initialize.assert_awaited_once()
    state = recovery.store.get_session_recovery(recovery.conv.id)
    assert state.phase == "submitted"
    assert state.runner_id == "new"
    assert state.attempts == (1 if runner_online else 2)
    if runner_online:
        assert recovery.initializer.initialize.call_args.kwargs["recovery_id"] == "durable"


@pytest.mark.asyncio
@pytest.mark.parametrize("error_code", ["runner_disconnected", "runner_interrupted"])
@pytest.mark.parametrize("age", [60, RECOVERY_MAX_AGE_S + 1])
async def test_failed_session_keeps_its_original_interruption_time(
    recovery: Any, error_code: str, age: int
) -> None:
    interrupted_at = recovery.clock[0] - age
    recovery.store.set_labels(
        recovery.conv.id, {"omnigent.last_task_error_code": error_code}, updated_at=interrupted_at
    )
    recovery.store.set_session_live_status(recovery.conv.id, "failed")
    await recovery.service.recover(recovery.connection, [])
    state = recovery.store.get_session_recovery(recovery.conv.id)
    assert state.interrupted_at == interrupted_at
    if age > RECOVERY_MAX_AGE_S:
        assert state.phase == "failed"
        recovery.launch.assert_not_awaited()
        recovery.initializer.initialize.assert_not_awaited()
    else:
        recovery.initializer.initialize.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("age", [60, RECOVERY_MAX_AGE_S + 1, None])
async def test_persisted_running_session_does_not_receive_a_fresh_deadline(
    recovery: Any, age: int | None
) -> None:
    if age is None:
        recovery.store.clear_runner_liveness("old")
    else:
        recovery.store.touch_runner_liveness(["old"], recovery.clock[0] - age)
    await recovery.service.recover(recovery.connection, [])
    state = recovery.store.get_session_recovery(recovery.conv.id)
    if age is None:
        assert state.interrupted_at == 1000
        assert state.phase == "submitted"
    else:
        assert state.interrupted_at == recovery.clock[0] - age
        assert state.phase == ("failed" if age > RECOVERY_MAX_AGE_S else "submitted")
    assert recovery.initializer.initialize.await_count == (age in {60, None})


@pytest.mark.asyncio
@pytest.mark.parametrize("in_inventory", [False, True])
async def test_unresponsive_recovered_process_cannot_hold_failure_forever(
    recovery: Any, monkeypatch: pytest.MonkeyPatch, in_inventory: bool
) -> None:
    from omnigent.server.routes._sessions.helpers import reconcile_orphaned_running_status

    await recovery.service.recover(recovery.connection, [])
    state = recovery.store.get_session_recovery(recovery.conv.id)
    assert state.phase == "submitted"
    recovery.online.clear()
    recovery.store.clear_runner_liveness("new")
    monkeypatch.setattr(
        "omnigent.server.routes.sessions._query_host_runner_status",
        AsyncMock(return_value="alive"),
    )
    assert reconcile_orphaned_running_status(
        recovery.conv.id,
        recovery.store,
        recovery.clock[0],
        host_session_recoverer=recovery.service,
    )
    assert recovery.store.get_session_recovery(recovery.conv.id).phase == "pending"
    inventory = ["new"] if in_inventory else []
    await recovery.service.recover(recovery.connection, inventory)
    recovery.publish_status.assert_not_called()
    recovery.clock[0] += RECOVERY_MAX_AGE_S + 1
    await recovery.service.recover(recovery.connection, inventory)
    assert recovery.store.get_session_recovery(recovery.conv.id).phase == "failed"
    recovery.launch.assert_awaited_once()
    recovery.initializer.initialize.assert_awaited_once()
    assert recovery.publish_status.call_args.args[1] == "failed"
    assert recovery.publish_status.call_args.args[2].code == "session_recovery_failed"


@pytest.mark.asyncio
@pytest.mark.parametrize("already_online", [False, True])
@pytest.mark.parametrize("expired", [False, True])
async def test_continuation_deadline_also_applies_to_a_successful_final_launch(
    recovery: Any, already_online: bool, expired: bool
) -> None:
    recovery.service.record_interruption(recovery.conv)
    intent = recovery.store.get_session_recovery(recovery.conv.id)
    launching = replace(
        intent,
        phase="launching" if already_online else "pending",
        attempts=3 if already_online else 2,
        attempt_id="final-attempt",
        launch_runner_id="new" if already_online else None,
        runner_id="new" if already_online else "old",
    )
    assert recovery.store.replace_session_recovery(recovery.conv.id, intent, launching)
    recovery.clock[0] += RECOVERY_MAX_AGE_S
    if already_online:
        recovery.store.replace_runner_id(recovery.conv.id, "new")
        recovery.online.add("new")
        recovery.clock[0] += int(expired)
    else:
        launch = recovery.launch.side_effect

        async def delayed_launch(*args: Any, **kwargs: Any) -> Any:
            result = await launch(*args, **kwargs)
            recovery.clock[0] += int(expired)
            return result

        recovery.launch.side_effect = delayed_launch
    await recovery.service.recover(recovery.connection, [])
    state = recovery.store.get_session_recovery(recovery.conv.id)
    assert state.attempts == 3
    assert state.phase == ("failed" if expired else "submitted")
    assert recovery.initializer.initialize.await_count == (0 if expired else 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("binding", ["current", "other_host", "other_runner"])
async def test_server_restart_bounds_unconfirmed_dispatch_to_an_online_runner(
    recovery: Any, binding: str
) -> None:
    recovery.service.record_interruption(recovery.conv)
    intent = recovery.store.get_session_recovery(recovery.conv.id)
    dispatching = replace(
        intent,
        phase="dispatching",
        host_id="b" * 32 if binding == "other_host" else intent.host_id,
        runner_id="new" if binding == "other_runner" else intent.runner_id,
        attempts=1,
        attempt_id="unconfirmed",
        retry_at=recovery.clock[0] + 1,
    )
    assert recovery.store.replace_session_recovery(recovery.conv.id, intent, dispatching)
    recovery.online.add("old")
    await recovery.service.recover(recovery.connection, ["old"])
    assert recovery.store.get_session_recovery(recovery.conv.id) == dispatching
    recovery.clock[0] += 1
    await recovery.service.recover(recovery.connection, ["old"])
    expected = replace(dispatching, phase="failed") if binding == "current" else dispatching
    assert recovery.store.get_session_recovery(recovery.conv.id) == expected
    assert recovery.publish_status.call_count == (1 if binding == "current" else 0)
    recovery.launch.assert_not_awaited()
    recovery.initializer.initialize.assert_not_awaited()


@pytest.mark.asyncio
async def test_archive_then_unarchive_does_not_resume_old_work(recovery: Any) -> None:
    recovery.service.record_interruption(recovery.conv)
    recovery.store.update_conversation(recovery.conv.id, archived=True)
    recovery.store.update_conversation(recovery.conv.id, archived=False)
    await recovery.service.recover(recovery.connection, [])
    recovery.launch.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["active", "pending", "launching", "submitted"])
@pytest.mark.parametrize("terminal", ["completed", "stop", "closed", "archive", "unidentified"])
async def test_terminal_intent_prevents_resurrection_even_offline(
    recovery: Any, phase: str, terminal: str
) -> None:
    store, conv = recovery.store, recovery.conv
    state = store.get_session_recovery(conv.id)
    store.replace_session_recovery(conv.id, state, replace(state, phase=phase))
    recovery.service.hosts.get = Mock(return_value=None)
    if terminal in {"completed", "unidentified"}:
        record_turn(
            store, conv.id, "old", "turn-1" if terminal == "completed" else None, finished=True
        )
    elif terminal == "stop":
        recovery.service.stop_recovery(conv)
    elif terminal == "closed":
        store.set_labels(conv.id, {"omnigent.closed": "true"})
        store.set_labels(conv.id, {"omnigent.closed": "false"})
    else:
        store.update_conversation(conv.id, archived=True)
        store.update_conversation(conv.id, archived=False)
    store.set_labels(conv.id, {"omnigent.last_task_error_code": "runner_interrupted"})
    recovery.service.hosts.get = Mock(return_value=recovery.connection)
    await recovery.service.recover(recovery.connection, [])
    assert store.get_session_recovery(conv.id).phase == "stopped"
    recovery.launch.assert_not_awaited()
    recovery.initializer.initialize.assert_not_awaited()


@pytest.mark.asyncio
async def test_unwitnessed_running_status_and_old_error_are_not_turn_evidence(
    recovery: Any,
) -> None:
    store, conv = recovery.store, recovery.conv
    store.replace_session_recovery(conv.id, store.get_session_recovery(conv.id), None)
    store.set_labels(conv.id, {"omnigent.last_task_error_code": "runner_interrupted"})
    await recovery.service.recover(recovery.connection, [])
    recovery.launch.assert_not_awaited()


@pytest.mark.asyncio
async def test_opt_out_then_reenable_does_not_revive_old_episode(recovery: Any) -> None:
    recovery.service.record_interruption(recovery.conv)
    recovery.connection.hello.recover_interrupted_sessions = False
    await recovery.service.retire_disabled(recovery.connection)
    recovery.connection.hello.recover_interrupted_sessions = True
    await recovery.service.recover(recovery.connection, [])
    recovery.launch.assert_not_awaited()
    assert recovery.store.get_session_recovery(recovery.conv.id).phase == "stopped"


@pytest.mark.parametrize("stopped", [False, True])
# A person's web send mirrored back is still the turn's echo.
@pytest.mark.parametrize("input_kind", ["echo", "person-echo", "new-turn", "authored"])
def test_native_input_echo_preserves_turn_evidence(
    recovery: Any, stopped: bool, input_kind: str
) -> None:
    store, conv = recovery.store, recovery.conv
    if stopped:
        recovery.service.stop_recovery(conv)
    before = store.get_session_recovery(conv.id)
    store.append(
        conv.id,
        [
            NewConversationItem(
                type="message",
                response_id="turn-2" if input_kind == "new-turn" else "turn-1",
                data=MessageData(
                    role="user",
                    content=[{"type": "input_text", "text": "Continue the task"}],
                    user_authored=input_kind == "authored",
                    sent_by_person=input_kind == "person-echo",
                ),
            )
        ],
    )
    kept = input_kind in {"echo", "person-echo"}
    assert store.get_session_recovery(conv.id) == (before if kept else None)


def test_delayed_terminal_cannot_close_a_new_turn(recovery: Any) -> None:
    store, conv = recovery.store, recovery.conv
    user_input(store, conv.id)
    record_turn(store, conv.id, "old", "turn-1", finished=True)
    assert store.get_session_recovery(conv.id) is None
    record_turn(store, conv.id, "old", "turn-2", finished=False)
    record_turn(store, conv.id, "old", "turn-1", finished=True)
    assert store.get_session_recovery(conv.id).response_id == "turn-2"
    assert store.get_session_recovery(conv.id).phase == "active"


@pytest.mark.parametrize("repeat", ["stopped", "submitted"])
def test_an_unchanged_turn_record_writes_nothing(recovery: Any, repeat: str) -> None:
    store, conv = recovery.store, recovery.conv
    if repeat == "stopped":
        # A blocked status (e.g. waiting on an approval) fences the turn first.
        record_turn(store, conv.id, "old", "turn-1", finished=True)
    else:
        active = store.get_session_recovery(conv.id)
        store.replace_session_recovery(conv.id, active, replace(active, phase="submitted"))
    before = store.get_session_recovery(conv.id)
    writes = Mock(wraps=store.replace_session_recovery)
    store.replace_session_recovery = writes
    if repeat == "stopped":
        # The turn's own completion, then an idle status without a response id.
        record_turn(store, conv.id, "old", "turn-1", finished=True)
        record_turn(store, conv.id, "old", None, finished=True)
    else:
        record_turn(store, conv.id, "old", "turn-1", finished=False)
    assert writes.call_count == 0
    assert store.get_session_recovery(conv.id) == before


def test_record_turn_reuses_the_callers_session_read(recovery: Any) -> None:
    store, conv = recovery.store, recovery.conv
    current = store.get_conversation(conv.id)
    reads = Mock(wraps=store.get_conversation)
    store.get_conversation = reads
    record_turn(store, conv.id, "old", "turn-1", finished=True, conversation=current)
    assert reads.call_count == 0
    assert store.get_session_recovery(conv.id).phase == "stopped"


@pytest.mark.asyncio
@pytest.mark.parametrize("terminal", [None, "stop", "completion", "old-completion"])
async def test_native_start_before_input_needs_matching_echo(
    recovery: Any, terminal: str | None
) -> None:
    store, conv, service = recovery.store, recovery.conv, recovery.service
    original_input = NewConversationItem(
        type="message",
        response_id="turn-1",
        stable_id="b" * 32,
        data=MessageData(
            role="user", content=[{"type": "input_text", "text": "Earlier terminal work"}]
        ),
    )
    store.append(conv.id, [original_input])
    record_turn(store, conv.id, "old", "turn-1", finished=True)
    stopped = store.get_session_recovery(conv.id)
    record_turn(store, conv.id, "old", "turn-1", finished=False)
    assert store.get_session_recovery(conv.id) == stopped
    recovery.clock[0] += 10
    record_turn(store, conv.id, "old", "turn-2", finished=False)
    assert store.get_session_recovery(conv.id).phase == "stopped"
    await service.recover(recovery.connection, [])
    recovery.launch.assert_not_awaited()
    if terminal == "stop":
        service.stop_recovery(store.get_conversation(conv.id))
    elif terminal is not None:
        record_turn(
            store,
            conv.id,
            "old",
            "turn-1" if terminal == "old-completion" else "turn-2",
            finished=True,
        )
    store.append(
        conv.id,
        [
            NewConversationItem(
                type="message",
                response_id="turn-2",
                stable_id="c" * 32,
                data=MessageData(
                    role="user", content=[{"type": "input_text", "text": "New terminal work"}]
                ),
            )
        ],
    )
    recoverable = terminal in {None, "old-completion"}
    state = store.get_session_recovery(conv.id)
    assert state.phase == ("active" if recoverable else "stopped")
    assert state.response_id == "turn-2"
    assert state.next_response_id is None
    if recoverable:
        assert state.interrupted_at == recovery.clock[0]
    record_turn(store, conv.id, "old", "turn-1", finished=False)
    store.append(conv.id, [original_input])
    service.record_interruption(store.get_conversation(conv.id))
    assert store.get_session_recovery(conv.id).phase == ("pending" if recoverable else "stopped")
    await service.recover(recovery.connection, [])
    assert recovery.launch.await_count == int(recoverable)


def test_completion_cannot_stop_a_racing_native_start(recovery: Any) -> None:
    store, conv = recovery.store, recovery.conv
    record_turn(store, conv.id, "old", "turn-1", finished=True)
    record_turn(store, conv.id, "old", "turn-2", finished=False)
    replace_recovery = store.replace_session_recovery

    def start_before_completion(*args: Any, **kwargs: Any) -> bool:
        store.replace_session_recovery = replace_recovery
        record_turn(store, conv.id, "old", "turn-3", finished=False)
        return replace_recovery(*args, **kwargs)

    store.replace_session_recovery = start_before_completion
    record_turn(store, conv.id, "old", "turn-2", finished=True)
    assert store.get_session_recovery(conv.id).next_response_id == "turn-3"
    store.append(
        conv.id,
        [
            NewConversationItem(
                type="message",
                response_id="turn-3",
                data=MessageData(
                    role="user", content=[{"type": "input_text", "text": "New terminal work"}]
                ),
            )
        ],
    )
    state = store.get_session_recovery(conv.id)
    assert state.phase == "active" and state.response_id == "turn-3"


@pytest.mark.parametrize("terminal", ["stop", "completion"])
@pytest.mark.parametrize("start_new_turn", [False, True])
def test_new_input_racing_terminal_fence_is_preserved(
    recovery: Any, terminal: str, start_new_turn: bool
) -> None:
    store, conv = recovery.store, recovery.conv
    replace_recovery = store.replace_session_recovery

    def accept_input_before_fence(*args: Any, **kwargs: Any) -> bool:
        store.replace_session_recovery = replace_recovery
        user_input(store, conv.id)
        if start_new_turn:
            record_turn(store, conv.id, "old", "turn-2", finished=False)
        return replace_recovery(*args, **kwargs)

    store.replace_session_recovery = accept_input_before_fence
    if terminal == "stop":
        recovery.service.stop_recovery(conv)
    else:
        record_turn(store, conv.id, "old", "turn-1", finished=True)
    current = store.get_session_recovery(conv.id)
    if start_new_turn:
        assert current.response_id == "turn-2"
        assert current.phase == "active"
    else:
        assert current is None


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["completion-write", "claim", "launch", "routing"])
async def test_completion_racing_recovery_prevents_continuation(recovery: Any, stage: str) -> None:
    store, conv = recovery.store, recovery.conv

    def finish() -> None:
        current = store.get_conversation(conv.id)
        record_turn(store, conv.id, current.runner_id, "turn-1", finished=True)

    if stage == "completion-write":
        replace_recovery = store.replace_session_recovery

        def interrupt_before_completion(*args: Any, **kwargs: Any) -> bool:
            store.replace_session_recovery = replace_recovery
            recovery.service.record_interruption(store.get_conversation(conv.id))
            assert store.get_session_recovery(conv.id).phase == "pending"
            return replace_recovery(*args, **kwargs)

        store.replace_session_recovery = interrupt_before_completion
        finish()
    elif stage == "claim":
        claim = store.replace_session_recovery

        def completed_claim(*args: Any, **kwargs: Any) -> bool:
            store.replace_session_recovery = claim
            finish()
            return claim(*args, **kwargs)

        store.replace_session_recovery = completed_claim
    elif stage == "launch":
        launch = recovery.launch.side_effect

        async def completed_launch(*args: Any, **kwargs: Any) -> Any:
            result = await launch(*args, **kwargs)
            finish()
            return result

        recovery.launch.side_effect = completed_launch
    else:
        route = recovery.service.runners.client_for_existing_conversation

        def completed_route(session_id: str) -> Any:
            result = route(session_id)
            finish()
            return result

        recovery.service.runners.client_for_existing_conversation = completed_route
    await recovery.service.recover(recovery.connection, [])
    recovery.initializer.initialize.assert_not_awaited()
    assert store.get_session_recovery(conv.id).phase == "stopped"


def test_embedded_default_is_off_and_server_prompt_is_generic(recovery: Any) -> None:
    service = recovery.service
    embedded = HostSessionRecoverer(
        service.store,
        service.hosts,
        service.host_store,
        service.runners,
        service.initializer,
        recovery_prompt="Check the checkpoint.",
    )
    assert not embedded.enabled(recovery.conv.host_id)
    assert embedded.prompt(recovery.conv.host_id) == f"{RECOVERY_NOTICE}\nCheck the checkpoint."
    embedded.deployment_gate = lambda: True
    assert embedded.enabled(recovery.conv.host_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("disabled", ["deployment", "host", "connection", "stop", "input"])
async def test_policy_is_rechecked_after_dispatch_claim(recovery: Any, disabled: str) -> None:
    claim = recovery.store.replace_session_recovery

    def disable_after_claim(*args: Any, **kwargs: Any) -> bool:
        result = claim(*args, **kwargs)
        if result and args[2].phase == "dispatching":
            if disabled == "deployment":
                recovery.service.deployment_gate = False
            elif disabled == "host":
                recovery.connection.hello.recover_interrupted_sessions = False
            elif disabled == "stop":
                recovery.service.stop_recovery(recovery.store.get_conversation(recovery.conv.id))
            elif disabled == "input":
                user_input(recovery.store, recovery.conv.id)
            else:
                recovery.service.hosts.get = Mock(return_value=None)
        return result

    recovery.store.replace_session_recovery = disable_after_claim
    await recovery.service.recover(recovery.connection, [])
    recovery.initializer.initialize.assert_not_awaited()
    state = recovery.store.get_session_recovery(recovery.conv.id)
    if disabled == "input":
        assert state is None
    else:
        assert state.phase == "stopped"


QUEUED_TEXT = "Queued while the host was away."
HOST_REFUSAL = (HARNESS_NOT_CONFIGURED_ERROR_CODE, "Harness is not configured on this host.")


def queue_input(store: SqlAlchemyConversationStore, session_id: str) -> ConversationItem:
    """Save one queued input while the session has no runner, as the send path does."""
    [item] = store.append(
        session_id,
        [
            NewConversationItem(
                type="message",
                response_id=PENDING_INPUT_RESPONSE_ID,
                status="in_progress",
                stable_id=uuid4().hex,
                data=MessageData(
                    role="user", content=[{"type": "input_text", "text": QUEUED_TEXT}]
                ),
            )
        ],
    )
    return item


@dataclass
class Restart:
    """A restarted server's recoverer and saved-input service, with the host boundary's record."""

    service: HostSessionRecoverer
    inputs: ManagedStartupInputs
    launches: list[str]
    submitted: list[str]


def restart_after_outage(recovery: Any, refusal: tuple[str, str] | None = None) -> Restart:
    """Restart on the same store, faking only the host's launch frame and the runner's arrival.

    The host answers each launch frame in place: it brings the runner online, or refuses.
    The send route's dispatch is a stand-in: it launches through the real launch helper,
    then claims and submits the input as the send path does.
    """
    connection = recovery.connection
    hosts = recovery.service.hosts
    connection.pending_launches = {}
    launches: list[str] = []
    submitted: list[str] = []

    def answer_launch(_host_connection: Any, text: str) -> None:
        frame = decode_host_frame(text)
        if not isinstance(frame, HostLaunchRunnerFrame):
            return
        launches.append(frame.session_id)
        runner_id = token_bound_runner_id(frame.binding_token)
        if refusal is None:
            recovery.online.add(runner_id)
            result = {"status": "launched", "runner_id": runner_id, "error": None}
        else:
            result = {
                "status": "failed",
                "runner_id": None,
                "error": refusal[1],
                "error_code": refusal[0],
            }
        connection.pending_launches[frame.request_id].set_result(result)

    async def send_path(context: Any, session_id: str, event: Any) -> dict[str, bool | str]:
        conv = await asyncio.to_thread(recovery.store.get_conversation, session_id)
        attempt = await _launch_runner_on_host_impl(conv, recovery.store, hosts, connection)
        if attempt.error_code or attempt.error:
            raise OmnigentError(
                attempt.error or "The host refused to launch the session",
                code=ErrorCode.RUNNER_UNAVAILABLE,
            )
        if await context.claim(recovery.store, session_id):
            submitted.append(event.data["content"][0]["text"])
        return {}

    hosts.send_text = answer_launch
    hosts.admit_launch = AsyncMock()
    hosts.mcp_disabled_servers_active_harnesses = Mock(return_value=[])
    inputs = ManagedStartupInputs(recovery.store, hosts)
    inputs.dispatch = send_path
    app = SimpleNamespace(
        state=SimpleNamespace(
            tunnel_registry=Mock(get=lambda runner_id: runner_id in recovery.online)
        )
    )
    service = HostSessionRecoverer(
        recovery.store,
        hosts,
        recovery.service.host_store,
        recovery.service.runners,
        recovery.service.initializer,
        sandbox_config=recovery.sandbox_config,
        deployment_gate=True,
        startup_inputs=inputs,
        app=app,
    )
    return Restart(service, inputs, launches, submitted)


@pytest.mark.asyncio
async def test_queued_input_is_sent_once_after_host_returns(recovery: Any) -> None:
    # Input sent mid-turn is saved; the server restarts; the host reconnects with no runners.
    session_id = recovery.conv.id
    queue_input(recovery.store, session_id)
    restarted = restart_after_outage(recovery)
    try:
        await restarted.service.recover(recovery.connection, [])
        assert restarted.launches == [session_id]
        assert restarted.submitted == [QUEUED_TEXT]
        assert recovery.store.list_pending_inputs(session_id) == []
        await restarted.service.recover(recovery.connection, [])
        assert restarted.launches == [session_id]
        assert restarted.submitted == [QUEUED_TEXT]
    finally:
        await restarted.inputs.shutdown()


@pytest.mark.asyncio
async def test_submitted_head_awaiting_its_receipt_is_not_resent(recovery: Any) -> None:
    session_id = recovery.conv.id
    item = queue_input(recovery.store, session_id)
    assert recovery.store.transition_pending_input(
        session_id,
        item.id,
        expected="in_progress",
        status="incomplete",
        created_at=item.created_at,
    )
    restarted = restart_after_outage(recovery)
    try:
        await restarted.service.recover(recovery.connection, [])
        assert restarted.launches == []
        assert [saved.status for saved in recovery.store.list_pending_inputs(session_id)] == [
            "incomplete"
        ]
    finally:
        await restarted.inputs.shutdown()


@pytest.mark.asyncio
async def test_closed_session_is_not_sent(recovery: Any) -> None:
    session_id = recovery.conv.id
    queue_input(recovery.store, session_id)
    recovery.store.set_labels(session_id, {CLOSED_LABEL_KEY: CLOSED_LABEL_VALUE})
    restarted = restart_after_outage(recovery)
    try:
        await restarted.service.recover(recovery.connection, [])
        assert restarted.launches == []
    finally:
        await restarted.inputs.shutdown()


@pytest.mark.asyncio
async def test_stopped_session_stays_stopped_until_a_new_message(recovery: Any) -> None:
    # Stop cancels the queue; a message saved after the Stop is new work.
    session_id = recovery.conv.id
    queue_input(recovery.store, session_id)
    recovery.service.stop_recovery(recovery.conv)
    await ManagedStartupInputs(recovery.store, recovery.service.hosts).cancel(session_id)
    restarted = restart_after_outage(recovery)
    try:
        await restarted.service.recover(recovery.connection, [])
        assert restarted.launches == []
        queue_input(recovery.store, session_id)
        await restarted.service.recover(recovery.connection, [])
        assert restarted.launches == [session_id]
        assert restarted.submitted == [QUEUED_TEXT]
    finally:
        await restarted.inputs.shutdown()


@pytest.mark.asyncio
async def test_refused_launch_fails_the_queued_input_and_is_not_retried(recovery: Any) -> None:
    session_id = recovery.conv.id
    queue_input(recovery.store, session_id)
    restarted = restart_after_outage(recovery, refusal=HOST_REFUSAL)
    try:
        await restarted.service.recover(recovery.connection, [])
        assert restarted.launches == [session_id]
        assert restarted.submitted == []
        assert [saved.status for saved in recovery.store.list_pending_inputs(session_id)] == [
            "failed"
        ]
        errors = recovery.store.list_items(session_id, type="error").data
        assert [error.data.message for error in errors] == [
            "The message is saved but could not be delivered. "
            "Harness is not configured on this host."
        ]
        await restarted.service.recover(recovery.connection, [])
        assert restarted.launches == [session_id]
        assert restarted.submitted == []
    finally:
        await restarted.inputs.shutdown()


def _overloaded(connection: Any, load1: float, *, at: float | None = None) -> None:
    import time

    connection.host_load = HostLoad(load1=load1, cpu_count=8)
    connection.host_load_at = time.time() if at is None else at


def _unknown_host(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "omnigent.server.routes.sessions._query_host_runner_status",
        AsyncMock(return_value="unknown"),
    )


def _advancing_clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Make the recovery module's sleeps move its wall clock; returns the sleeps."""
    offset = [0.0]
    pauses: list[float] = []

    async def pause(seconds: float) -> None:
        pauses.append(seconds)
        offset[0] += seconds

    monkeypatch.setattr(host_session_recovery, "_asyncio_sleep", pause)
    monkeypatch.setattr(
        host_session_recovery,
        "time",
        SimpleNamespace(time=lambda: time.time() + offset[0], monotonic=time.monotonic),
    )
    return pauses


def cut_session(recovery: Any) -> str:
    """Another session on the fixture's host, cut by the same daemon as the fixture's."""
    store = recovery.store
    conv = store.create_conversation(
        agent_id=recovery.conv.agent_id,
        host_id=recovery.connection.host_id,
        workspace="/workspace",
        runner_id="old",
    )
    store.set_session_live_status(conv.id, "running")
    record_turn(store, conv.id, "old", f"turn-{conv.id}", finished=False)
    return conv.id


@pytest.mark.asyncio
async def test_a_restart_starts_every_resume_in_one_pass_on_an_overloaded_host(
    recovery: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A turn cut by a restart isn't new load: every resume starts, a stagger apart."""
    for _ in range(5):
        cut_session(recovery)
    _overloaded(recovery.connection, 40.0)
    pauses: list[float] = []

    async def pause(seconds: float) -> None:
        pauses.append(seconds)

    monkeypatch.setattr(host_session_recovery, "_asyncio_sleep", pause)
    await recovery.service.recover(recovery.connection, [])
    assert recovery.launch.await_count == 6
    assert len(pauses) == 5
    assert all(0 < p <= host_session_recovery.RECOVERY_LAUNCH_STAGGER_S for p in pauses)


@pytest.mark.asyncio
async def test_a_pass_does_not_wait_for_one_runner_before_launching_the_next(
    recovery: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each launch finishes only once all have started, so a serial pass would never end."""
    cut_session(recovery)
    cut_session(recovery)
    monkeypatch.setattr(host_session_recovery, "_asyncio_sleep", AsyncMock())
    started: list[str] = []
    all_started = asyncio.Event()
    launch = recovery.launch.side_effect

    async def launch_after_all_started(launched: Any, *args: Any, **kwargs: Any) -> Any:
        started.append(launched.id)
        if len(started) == 3:
            all_started.set()
        await all_started.wait()
        return await launch(launched, *args, **kwargs)

    recovery.launch.side_effect = launch_after_all_started
    await asyncio.wait_for(recovery.service.recover(recovery.connection, []), timeout=10)
    assert len(set(started)) == 3


@pytest.mark.asyncio
async def test_a_restamp_during_the_stagger_holds_that_resume(
    recovery: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The step after the stagger reads the session again, so a live runner's new stamp
    counts even though the host answered "unknown" before the wait.
    """
    from omnigent.db.utils import now_epoch

    cut_session(recovery)
    recovery.store.touch_runner_liveness(["old"], now_epoch() - 60)
    _unknown_host(monkeypatch)

    async def restamped(_seconds: float) -> None:
        recovery.store.touch_runner_liveness(["old"], now_epoch())

    monkeypatch.setattr(host_session_recovery, "_asyncio_sleep", restamped)
    await recovery.service.recover(recovery.connection, [])
    # Both sessions share the cut runner; the first launches, the second sees the restamp.
    assert recovery.launch.await_count == 1


@pytest.mark.asyncio
async def test_a_cancelled_pass_cancels_its_launches(
    recovery: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A host teardown cancels the pass; the launches it started must not outlive it."""
    cut_session(recovery)
    monkeypatch.setattr(host_session_recovery, "_asyncio_sleep", AsyncMock())
    launches_started = asyncio.Event()
    never = asyncio.Event()
    cancelled: list[str] = []
    launched = 0

    async def hang(conv: Any, *_args: Any, **_kwargs: Any) -> Any:
        nonlocal launched
        launched += 1
        if launched == 2:
            launches_started.set()
        try:
            await never.wait()
        except asyncio.CancelledError:
            cancelled.append(conv.id)
            raise

    recovery.launch.side_effect = hang
    walk = recovery.service._walk_host

    async def walk_then_hang(*args: Any) -> None:
        await walk(*args)
        await never.wait()

    monkeypatch.setattr(recovery.service, "_walk_host", walk_then_hang)
    task = asyncio.create_task(recovery.service.recover(recovery.connection, []))
    await asyncio.wait_for(launches_started.wait(), timeout=10)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, timeout=5)
    assert len(cancelled) == 2


@pytest.mark.asyncio
async def test_input_sent_during_the_stagger_wins_over_the_resume(
    recovery: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    cut_ids = [recovery.conv.id, cut_session(recovery), cut_session(recovery)]

    def launched_ids() -> set[str]:
        return {call.args[0].id for call in recovery.launch.await_args_list}

    async def pause(_seconds: float) -> None:
        for session_id in cut_ids:
            if session_id not in launched_ids():
                user_input(recovery.store, session_id)

    monkeypatch.setattr(host_session_recovery, "_asyncio_sleep", pause)
    await recovery.service.recover(recovery.connection, [])
    assert recovery.launch.await_count == 1


@pytest.mark.asyncio
async def test_a_replaced_connection_ends_the_staggered_launches(
    recovery: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    cut_session(recovery)
    cut_session(recovery)
    service = recovery.service

    async def pause(_seconds: float) -> None:
        service.hosts.get = lambda _: object()

    monkeypatch.setattr(host_session_recovery, "_asyncio_sleep", pause)
    await service.recover(recovery.connection, [])
    assert recovery.launch.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("host_answer", ["dead", "unknown"])
async def test_a_fresh_stamp_does_not_hold_a_resume_once_the_host_lost_the_runner(
    recovery: Any, host_answer: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A restarted daemon no longer has the cut runner, so its stamp must not hold the resume.

    The stamp predates this connection, so the runner can't have been reached by a ping from it.
    """
    import time

    recovery.store.touch_runner_liveness(["old"], int(time.time()) - 70)
    monkeypatch.setattr(
        "omnigent.server.routes.sessions._query_host_runner_status",
        AsyncMock(return_value=host_answer),
    )
    await recovery.service.recover(recovery.connection, [])
    recovery.launch.assert_awaited_once()
    recovery.initializer.initialize.assert_awaited_once()
    state = recovery.store.get_session_recovery(recovery.conv.id)
    # The interruption is the runner's last sign of life, not the moment the resume ran.
    assert (
        state.interrupted_at == recovery.store.get_conversation(recovery.conv.id).runner_last_seen
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("stamp_age", [0, 20, 32])
async def test_unknown_holds_a_stamp_its_runner_keeps_refreshing(
    recovery: Any, monkeypatch: pytest.MonkeyPatch, stamp_age: int
) -> None:
    """A daemon that restarted answers "unknown" for a runner still alive behind another
    replica's tunnel; that runner re-stamps every ping, so nothing launches.
    """
    recovery.store.touch_runner_liveness(["old"], int(time.time()) - stamp_age)
    _unknown_host(monkeypatch)
    pauses: list[float] = []

    async def restamped(seconds: float) -> None:
        pauses.append(seconds)
        recovery.store.touch_runner_liveness(["old"], int(time.time()))

    monkeypatch.setattr(host_session_recovery, "_asyncio_sleep", restamped)
    await recovery.service.recover(recovery.connection, [])
    recovery.launch.assert_not_awaited()
    recovery.initializer.initialize.assert_not_awaited()
    assert recovery.store.get_session_recovery(recovery.conv.id).phase == "active"
    # One wait, for the stamp to come of age, inside the same pass.
    assert len(pauses) == 1


@pytest.mark.asyncio
async def test_unknown_resumes_in_the_same_pass_once_the_stamp_goes_a_ping_unrefreshed(
    recovery: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnigent.server.routes.runner_tunnel import PING_INTERVAL_S

    recovery.store.touch_runner_liveness(["old"], int(time.time()))
    _unknown_host(monkeypatch)
    pauses = _advancing_clock(monkeypatch)
    await recovery.service.recover(recovery.connection, [])
    recovery.launch.assert_awaited_once()
    recovery.initializer.initialize.assert_awaited_once()
    assert len(pauses) == 1
    assert PING_INTERVAL_S < pauses[0] <= PING_INTERVAL_S + 6


@pytest.mark.asyncio
async def test_unknown_releases_an_old_stamp_on_a_new_connection_at_once(
    recovery: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The gate is the stamp's age, so a host that just reconnected doesn't wait a ping."""
    recovery.connection.connected_at = time.time() - 1
    recovery.store.touch_runner_liveness(["old"], int(time.time()) - 40)
    _unknown_host(monkeypatch)
    sleep = AsyncMock()
    monkeypatch.setattr(host_session_recovery, "_asyncio_sleep", sleep)
    await recovery.service.recover(recovery.connection, [])
    sleep.assert_not_awaited()
    recovery.launch.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("host_answer", ["alive", "sign_in_pending", None])
async def test_a_fresh_stamp_holds_a_resume_while_the_host_still_has_the_runner(
    recovery: Any, host_answer: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without the host's word that the runner is gone, a fresh stamp keeps its hold."""
    import time

    recovery.store.touch_runner_liveness(["old"], int(time.time()))
    monkeypatch.setattr(
        "omnigent.server.routes.sessions._query_host_runner_status",
        AsyncMock(return_value=host_answer),
    )
    await recovery.service.recover(recovery.connection, [])
    recovery.launch.assert_not_awaited()
    recovery.initializer.initialize.assert_not_awaited()
    assert recovery.store.get_session_recovery(recovery.conv.id).phase == "active"


def test_orphan_settle_never_fails_a_turn_the_recovery_owns(
    recovery: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stale stamp settles the running row to idle, never to failed, while recovery owns it."""
    import time

    from omnigent.server.routes._sessions import helpers
    from omnigent.stores.conversation_store import RUNNER_LIVENESS_TTL_S

    publish = Mock()
    monkeypatch.setattr(helpers, "_publish_status", publish)
    settled = helpers.reconcile_orphaned_running_status(
        recovery.conv.id,
        recovery.store,
        int(time.time()) - RUNNER_LIVENESS_TTL_S,
        host_session_recoverer=recovery.service,
    )
    assert settled is True
    assert recovery.store.get_session_recovery(recovery.conv.id).phase == "pending"
    assert all(call.args[1] != "failed" for call in publish.call_args_list)


@pytest.mark.asyncio
async def test_a_restart_resumes_its_open_episodes_before_walking_older_sessions(
    recovery: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    older = [
        recovery.store.create_conversation(
            agent_id=recovery.conv.agent_id,
            host_id=recovery.connection.host_id,
            workspace="/workspace",
        ).id
        for _ in range(40)
    ]
    cut = cut_session(recovery)
    visits: list[str] = []
    original = recovery.service._recover_session

    async def spy(connection: Any, session_id: str, live_runners: list[str], **kwargs: Any) -> str:
        # A step that waited out the launch stagger starts over; that is the same visit.
        if not kwargs.get("staggered"):
            visits.append(session_id)
        return await original(connection, session_id, live_runners, **kwargs)

    monkeypatch.setattr(recovery.service, "_recover_session", spy)
    await recovery.service.recover(recovery.connection, [])
    assert set(visits[:2]) == {recovery.conv.id, cut}
    # The walk then covers everything else once; the open episodes are not visited again.
    assert len(visits) == len(set(visits)) == len(older) + 2


@pytest.mark.asyncio
async def test_each_pass_logs_one_summary_line(
    recovery: Any, caplog: pytest.LogCaptureFixture
) -> None:
    import logging

    with caplog.at_level(logging.INFO, logger="omnigent.server.host_session_recovery"):
        await recovery.service.recover(recovery.connection, [])
    lines = [
        record.getMessage()
        for record in caplog.records
        if record.name == "omnigent.server.host_session_recovery"
        and "Host session recovery pass" in record.getMessage()
    ]
    assert len(lines) == 1, lines
    line = lines[0]
    assert f"host={recovery.connection.host_id}" in line
    assert "candidates=1" in line
    assert "launched=1" in line
    assert "rechecked=0" in line
    assert "candidate_outcomes={'launch_started': 1}" in line
    assert "launch_outcomes={'launched': 1}" in line


def test_the_base_store_lists_open_episodes_from_the_host_listing() -> None:
    """A store without its own open-episode index still gives the full host listing."""
    from unittest.mock import Mock as _Mock

    from omnigent.stores.conversation_store import ConversationStore

    fake = SimpleNamespace(list_host_conversation_ids=_Mock(return_value=["conv_a"]))
    assert ConversationStore.list_host_open_recovery_ids(fake, "h", after="conv_0", limit=5) == [
        "conv_a"
    ]
    fake.list_host_conversation_ids.assert_called_once_with("h", after="conv_0", limit=5)


@pytest.mark.asyncio
async def test_a_failed_candidate_listing_still_walks_every_session(
    recovery: Any, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Open episodes are a priority, not a gate: a listing error falls through to the walk."""

    def unavailable(*_args: Any, **_kwargs: Any) -> list[str]:
        raise RuntimeError("store unavailable")

    monkeypatch.setattr(recovery.store, "list_host_open_recovery_ids", unavailable)
    with caplog.at_level(logging.WARNING):
        await recovery.service.recover(recovery.connection, [])
    recovery.launch.assert_awaited_once()
    assert "candidate listing failed" in caplog.text


@pytest.mark.asyncio
async def test_candidates_are_listed_once_per_host_connection(
    recovery: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The open-episode label scan isn't indexed by phase, so later passes skip it."""
    listing = Mock(wraps=recovery.store.list_host_open_recovery_ids)
    monkeypatch.setattr(recovery.store, "list_host_open_recovery_ids", listing)
    await recovery.service.recover(recovery.connection, [])
    await recovery.service.recover(recovery.connection, [])
    assert listing.call_count == 1
    recovery.connection.connected_at += 1
    await recovery.service.recover(recovery.connection, [])
    assert listing.call_count == 2
