"""Plain tasks end to end on the live server: real app, SQLite stores and Factory hooks."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from omnigent.entities import Conversation
from omnigent.entities.conversation import MessageData
from omnigent.factory.runtime import SessionTurnEnd
from omnigent.omni_agents.live_adapters import build_progress_card_sink, build_prompt_answer_sink
from omnigent.omni_agents.models import ProgressCardPayload, SystemNoticeKind, TaskLifecycleState
from omnigent.omni_agents.module import OmniAgentsRuntime
from omnigent.omni_agents.reconciler import HOST_OFFLINE_HOLD_STATE
from omnigent.runtime import pending_elicitations
from omnigent.server.auth import LEVEL_OWNER
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.permission_store.sqlalchemy_store import SqlAlchemyPermissionStore
from omnigent.util.uuid import nonsecret_uuid4_hex
from tests._helpers.polling import poll_until
from tests.server.test_project_access_provider import (
    AGENT_ID,
    ALICE,
    BOB,
    _build_app,
    _seed_session,
)

S = TaskLifecycleState
AS_ALICE = {"X-Forwarded-Email": ALICE}
AS_BOB = {"X-Forwarded-Email": BOB}
HOST = nonsecret_uuid4_hex()


class World:
    """One live app with Alice's requester session and a project to file tasks in."""

    def __init__(self, app: FastAPI, client: TestClient, db_uri: str) -> None:
        self.app = app
        self.client = client
        self.conversations = SqlAlchemyConversationStore(db_uri)
        self.permissions = SqlAlchemyPermissionStore(db_uri)
        self.requester = _seed_session(db_uri, ALICE)
        created = client.post("/v1/projects", json={"name": "Board"}, headers=AS_ALICE)
        self.project_id: str = created.json()["id"]

    @property
    def omni(self) -> OmniAgentsRuntime:
        return self.app.state.omni_agents

    @property
    def factory(self) -> Any:
        return self.app.state.factory

    def create_task(self, title: str = "Fix the build") -> dict[str, Any]:
        response = self.client.post(
            "/v1/factory/tasks",
            json={
                "agent_id": AGENT_ID,
                "project_id": self.project_id,
                "title": title,
                "requester_session_id": self.requester,
            },
            headers=AS_ALICE,
        )
        assert response.status_code == 201, response.text
        return response.json()

    def dispatch(self, task_id: str) -> dict[str, Any]:
        response = self.client.post(
            f"/v1/factory/tasks/{task_id}/dispatch-plain", headers=AS_ALICE
        )
        assert response.status_code == 200, response.text
        return response.json()["task"]

    def running_task(self, title: str = "Fix the build") -> dict[str, Any]:
        return self.dispatch(self.create_task(title)["id"])

    def task(self, task_id: str) -> dict[str, Any]:
        response = self.client.get(f"/v1/factory/tasks/{task_id}", headers=AS_ALICE)
        assert response.status_code == 200, response.text
        return response.json()["task"]

    def requester_texts(self) -> list[str]:
        items = self.conversations.list_items(self.requester, limit=100).data
        return [
            block["text"]
            for item in items
            if item.type == "message"
            if isinstance(item.data, MessageData)
            for block in item.data.content
            if block.get("type") == "output_text"
        ]

    def turn_ended(self, worker_id: str, status: str, result: str | None = None) -> None:
        conversation = self.conversations.get_conversation(worker_id)
        assert isinstance(conversation, Conversation)
        event = SessionTurnEnd(conversation, ALICE, status, result_summary=result)
        self.factory.extensions.emit_turn_ended(event)

    def level(self, user_id: str, session_id: str) -> int | None:
        grant = self.permissions.get_direct(user_id, session_id)
        return None if grant is None else grant.level

    def needs_you(self) -> list[dict[str, Any]]:
        response = self.client.get("/v1/needs-you", headers=AS_ALICE)
        assert response.status_code == 200, response.text
        return response.json()["items"]


@pytest.fixture
def world(db_uri: str, tmp_path: Path) -> Iterator[World]:
    app = _build_app(db_uri, tmp_path, None, "factory")
    app.state.factory.start_beta_hooks()
    pending_elicitations.reset_for_tests()
    yield World(app, TestClient(app), db_uri)
    pending_elicitations.reset_for_tests()
    app.state.factory.close()


def test_direct_dispatch_starts_an_owned_ephemeral_worker_and_posts_a_card(world: World) -> None:
    task = world.running_task()

    assert task["state"] == S.RUNNING and task["worker_session_id"]
    worker = world.conversations.get_conversation(task["worker_session_id"])
    assert worker is not None
    assert worker.kind == "sub_agent"
    assert worker.parent_conversation_id == world.requester
    assert worker.agent_id == AGENT_ID and worker.project_id == world.project_id
    assert worker.title is not None
    assert worker.title.startswith("Task: Fix the build (") and len(worker.title) <= 120
    assert world.level(ALICE, worker.id) == LEVEL_OWNER
    assert world.level(BOB, worker.id) is None
    assert world.requester_texts() == ["[running] Fix the build\nStarted: Fix the build"]


def test_dispatching_another_owners_task_is_not_found(world: World) -> None:
    created = world.create_task()
    response = world.client.post(
        f"/v1/factory/tasks/{created['id']}/dispatch-plain", headers=AS_BOB
    )
    assert response.status_code == 404
    assert world.task(created["id"])["state"] == S.QUEUED


def test_worker_completion_finishes_the_task_once_with_a_result_card(world: World) -> None:
    task = world.running_task()
    worker_id = task["worker_session_id"]

    world.turn_ended(worker_id, "completed", "Fixed 3 files")
    world.turn_ended(worker_id, "completed", "Fixed 3 files")

    done = world.task(task["id"])
    assert done["state"] == S.DONE and done["result_summary"] == "Fixed 3 files"
    texts = world.requester_texts()
    assert texts[-1] == "[done] Fix the build\nFinished: Fix the build\nFixed 3 files"
    assert len(texts) == 2  # Started and finished; the repeat added no card.


def test_a_failed_worker_auto_retries_once_then_leaves_the_task_stuck_behind_a_notice(
    world: World,
) -> None:
    task = world.running_task()
    first_worker = task["worker_session_id"]

    # First transient failure auto-retries once quietly on a fresh worker.
    world.turn_ended(first_worker, "failed")
    retried = world.task(task["id"])
    assert retried["state"] == S.RUNNING
    assert retried["worker_session_id"] != first_worker
    assert world.omni.store.list_needs_you_feed(ALICE).systemic_banners == []

    # Second failure exhausts the bounded retry and holds the task behind a notice.
    world.turn_ended(retried["worker_session_id"], "failed")
    assert world.task(task["id"])["state"] == S.STUCK


def test_a_disconnect_pauses_and_a_reconnect_relaunches_a_fresh_worker(world: World) -> None:
    task = world.running_task()
    first_worker = task["worker_session_id"]

    world.factory.runner_disconnected(first_worker, HOST)

    held = world.task(task["id"])
    assert held["state"] == HOST_OFFLINE_HOLD_STATE
    assert held["blocker_group_key"] == f"host_offline:{HOST}"
    [banner] = world.omni.store.list_needs_you_feed(ALICE).systemic_banners
    assert banner.notice_kind == SystemNoticeKind.HOST_OFFLINE

    world.factory.host_reconnected(HOST)

    resumed = world.task(task["id"])
    assert resumed["state"] == S.RUNNING and resumed["blocker_group_key"] is None
    second_worker = resumed["worker_session_id"]
    assert second_worker and second_worker != first_worker
    fresh = world.conversations.get_conversation(second_worker)
    assert fresh is not None and fresh.kind == "sub_agent"
    assert world.level(ALICE, second_worker) == LEVEL_OWNER
    assert world.omni.store.list_needs_you_feed(ALICE).systemic_banners == []

    # The resumed worker reports back like the first one would have.
    world.turn_ended(second_worker, "completed", "Done after restart")
    assert world.task(task["id"])["state"] == S.DONE


def test_resumption_survives_a_restart_of_the_server(
    world: World, db_uri: str, tmp_path: Path
) -> None:
    task = world.running_task()
    world.factory.runner_disconnected(task["worker_session_id"], HOST)
    world.app.state.factory.close()

    restarted = _build_app(db_uri, tmp_path, None, "factory")
    restarted.state.factory.start_beta_hooks()
    try:
        restarted.state.factory.host_reconnected(HOST)
        client = TestClient(restarted)
        response = client.get(f"/v1/factory/tasks/{task['id']}", headers=AS_ALICE)
        resumed = response.json()["task"]
        assert resumed["state"] == S.RUNNING
        assert resumed["worker_session_id"] != task["worker_session_id"]
    finally:
        restarted.state.factory.close()


def test_a_permission_prompt_surfaces_and_answering_it_resumes_the_task(world: World) -> None:
    task = world.running_task()
    worker_id = task["worker_session_id"]
    pending_elicitations.record_publish(
        worker_id,
        {"type": "response.elicitation_request", "elicitation_id": "p1", "params": {}},
    )

    # The server's session hooks carry the prompt to the reconciler on their worker thread.
    poll_until(lambda: world.task(task["id"])["state"] == S.WAITING_ON_USER, interval_s=0.05)
    [item] = world.needs_you()
    assert item["session_id"] == worker_id and item["task_id"] == task["id"]
    assert pending_elicitations.count_for(worker_id) == 1

    response = world.client.post(
        f"/v1/needs-you/{item['id']}/answer", json={"text": "allow"}, headers=AS_ALICE
    )

    assert response.status_code == 200, response.text
    assert pending_elicitations.count_for(worker_id) == 0
    poll_until(lambda: world.task(task["id"])["state"] == S.RUNNING, interval_s=0.05)
    assert world.needs_you() == []


def test_answer_sink_delivers_verdict_to_registry_and_avoids_ambiguous_dismissal(
    world: World,
) -> None:
    import asyncio

    from omnigent.server._elicitation_registry import (
        _harness_elicitation_owners,
        _harness_elicitation_registry,
    )

    task = world.running_task()
    worker_id = task["worker_session_id"]
    for prompt in ("p1", "p2"):
        pending_elicitations.record_publish(
            worker_id,
            {"type": "response.elicitation_request", "elicitation_id": prompt, "params": {}},
        )
    # Without a prompt_ref, multiple open prompts are ambiguous and stay open.
    build_prompt_answer_sink()(worker_id, None, {"text": "allow"})
    assert pending_elicitations.count_for(worker_id) == 2

    # With a prompt_ref, the verdict resolves the awaiting Future and closes only that prompt.
    loop = asyncio.new_event_loop()
    try:
        future = loop.create_future()
        _harness_elicitation_registry["p1"] = future
        _harness_elicitation_owners["p1"] = worker_id
        build_prompt_answer_sink()(worker_id, "p1", {"action": "accept", "text": "allow"})
        result = loop.run_until_complete(asyncio.wait_for(future, timeout=1.0))
        assert result.action == "accept"
        assert result.content == {"text": "allow"}
        assert pending_elicitations.count_for(worker_id) == 1
    finally:
        _harness_elicitation_registry.pop("p1", None)
        _harness_elicitation_owners.pop("p1", None)
        loop.close()


def test_systemic_blockers_group_tasks_and_one_bulk_unblock_resumes_them(world: World) -> None:
    tasks = [world.running_task(title) for title in ("Fix the build", "Write the notes")]
    group_key = "budget:default"
    world.omni.state_machine.record_systemic_blocker(
        ALICE,
        SystemNoticeKind.BUDGET_EXHAUSTED,
        group_key,
        "Model budget used up",
        "Paused until more budget is available.",
        [task["id"] for task in tasks],
    )

    feed = world.client.get("/v1/needs-you", headers=AS_ALICE).json()
    [banner] = feed["systemic_banners"]
    assert banner["group_key"] == group_key and banner["affected_count"] == 2

    response = world.client.post(
        "/v1/needs-you/bulk-unblock", json={"group_key": group_key}, headers=AS_ALICE
    )

    assert response.status_code == 200, response.text
    assert sorted(response.json()["resumed_task_ids"]) == sorted(t["id"] for t in tasks)
    for task in tasks:
        assert world.task(task["id"])["state"] == S.QUEUED
    assert world.client.get("/v1/needs-you", headers=AS_ALICE).json()["systemic_banners"] == []


def test_a_card_for_a_missing_requester_session_is_dropped_without_raising(
    world: World,
) -> None:
    task = world.omni.store.get_task(world.running_task()["id"])
    assert task is not None
    ghost = nonsecret_uuid4_hex()
    sink = build_progress_card_sink(world.conversations)
    card = ProgressCardPayload(
        task_id=task.id,
        state=S.DONE,
        change_summary="Finished",
        card_hash="0" * 64,
        emitted_at=1,
        requester_session_id=ghost,
    )

    sink(task, card)  # Must not raise.

    assert world.conversations.get_conversation(ghost) is None


def test_ephemeral_worker_launcher_inherits_thread_host_and_delivers_turn(
    world: World,
) -> None:
    """Launcher inherits host/workspace/harness from the agent thread and delivers after save."""
    from omnigent.factory.runtime import SessionTurnEnd
    from omnigent.omni_agents.agent_service import THREAD_LABEL_KEY
    from omnigent.omni_agents.agent_threads import OmniAgentThreads
    from omnigent.omni_agents.live_adapters import build_ephemeral_worker_launcher
    from omnigent.omni_agents.plain_execution import PlainTaskDispatcher

    agent_project_id = nonsecret_uuid4_hex()
    runtime_agent_id = nonsecret_uuid4_hex()
    worker_host_id = nonsecret_uuid4_hex()
    thread = world.conversations.create_conversation(
        project_id=agent_project_id,
        title="Agent main thread",
        agent_id=runtime_agent_id,
        host_id=worker_host_id,
        workspace="/tmp/agent-ws",
        git_branch="main",
        harness_override="claude",
        model_override="claude-sonnet",
    )
    world.conversations.set_labels(thread.id, {THREAD_LABEL_KEY: agent_project_id})
    world.permissions.grant(ALICE, thread.id, LEVEL_OWNER)

    created = world.omni.state_machine.create_task(
        owner_user_id=ALICE,
        agent_id=agent_project_id,
        project_id=agent_project_id,
        title="Ship worker turn",
        change_summary="Verify live execution",
    )

    deliveries: list[tuple[str, str, str | None]] = []

    def _deliver(task_rec: Any, worker_session_id: str, prompt: str) -> bool:
        bound = world.omni.store.get_task_by_worker_session(worker_session_id)
        deliveries.append((worker_session_id, prompt, bound.id if bound is not None else None))
        return True

    launcher = build_ephemeral_worker_launcher(
        world.conversations,
        world.permissions,
        turn_deliverer=_deliver,
        threads=OmniAgentThreads(world.conversations, world.permissions),
    )
    dispatcher = PlainTaskDispatcher(
        world.omni.state_machine,
        worker_launcher=launcher,
    )

    dispatched, _ = dispatcher.dispatch(
        created.id,
        owner_user_id=ALICE,
        require_turn_delivery=True,
    )
    assert dispatched.state == S.RUNNING
    assert dispatched.host_id == worker_host_id
    assert dispatched.worker_session_id is not None
    assert len(deliveries) == 1
    worker_id, prompt, bound_task_id = deliveries[0]
    assert worker_id == dispatched.worker_session_id
    assert bound_task_id == created.id
    assert "Ship worker turn" in prompt

    worker_conv = world.conversations.get_conversation(worker_id)
    assert worker_conv is not None
    assert worker_conv.host_id == worker_host_id
    assert worker_conv.workspace == "/tmp/agent-ws"
    assert worker_conv.git_branch == "main"
    assert worker_conv.agent_id == runtime_agent_id
    assert worker_conv.harness_override == "claude"
    assert worker_conv.model_override == "claude-sonnet"

    world.omni.reconciler.on_turn_ended(
        SessionTurnEnd(
            conversation=worker_conv,
            owner_id=ALICE,
            status="completed",
            result_summary="All done.",
        )
    )
    finished = world.omni.store.get_task(created.id)
    assert finished is not None
    assert finished.state == S.DONE
    assert finished.result_summary == "All done."


def test_resumed_task_preserves_description_extracts_worker_answer_and_attributes_front_chat(
    world: World,
) -> None:
    """Resumed task delivers full description, captures answer, and posts to agent chat."""
    from types import SimpleNamespace

    from omnigent.entities.conversation import MessageData, NewConversationItem
    from omnigent.factory.runtime import SessionTurnEnd
    from omnigent.omni_agents.agent_service import THREAD_LABEL_KEY
    from omnigent.omni_agents.agent_threads import OmniAgentThreads
    from omnigent.omni_agents.live_adapters import (
        build_ephemeral_worker_launcher,
        build_progress_card_sink,
    )
    from omnigent.omni_agents.plain_execution import PlainTaskDispatcher
    from omnigent.omni_agents.reconciler import OmniOrchestrationReconciler

    agent_project_id = nonsecret_uuid4_hex()
    runtime_agent_id = nonsecret_uuid4_hex()
    worker_host_id = nonsecret_uuid4_hex()
    thread = world.conversations.create_conversation(
        project_id=agent_project_id,
        title="Release QA main chat",
        agent_id=runtime_agent_id,
        host_id=worker_host_id,
        workspace="/tmp/agent-ws",
        git_branch="main",
        harness_override="claude",
        model_override="claude-sonnet",
    )
    world.conversations.set_labels(thread.id, {THREAD_LABEL_KEY: agent_project_id})
    world.permissions.grant(ALICE, thread.id, LEVEL_OWNER)

    description = (
        "Count the open pull requests in the repo and report the latest PR number. "
        "Done looks like a concise one-sentence answer with both facts."
    )
    created = world.omni.state_machine.create_task(
        owner_user_id=ALICE,
        agent_id=agent_project_id,
        project_id=agent_project_id,
        title="Report open PR count",
        description=description,
        change_summary=description[:500],
    )

    # Simulate budget pause + unblock overwriting change_summary before dispatch.
    group_key = f"budget:agent:{agent_project_id}"
    world.omni.state_machine.record_systemic_blocker(
        ALICE,
        SystemNoticeKind.BUDGET_EXHAUSTED,
        group_key,
        "Monthly spend limit reached",
        "Paused for budget.",
        [created.id],
        agent_id=agent_project_id,
        target_state=S.PAUSED_BUDGET,
    )
    world.omni.state_machine.bulk_unblock(
        ALICE,
        group_key,
        change_summary="Spend limit updated — re-queued for execution",
    )

    deliveries: list[tuple[str, str]] = []

    def _deliver(_task_rec: Any, worker_session_id: str, prompt: str) -> bool:
        deliveries.append((worker_session_id, prompt))
        return True

    fake_project_store = SimpleNamespace(
        get=lambda pid, *, user_id=None: (
            SimpleNamespace(name="Release QA") if pid == agent_project_id else None
        )
    )
    card_sink = build_progress_card_sink(world.conversations)
    launcher = build_ephemeral_worker_launcher(
        world.conversations,
        world.permissions,
        turn_deliverer=_deliver,
        threads=OmniAgentThreads(world.conversations, world.permissions),
        project_store=fake_project_store,  # type: ignore[arg-type]
    )
    dispatcher = PlainTaskDispatcher(
        world.omni.state_machine,
        worker_launcher=launcher,
        card_sink=card_sink,
    )
    reconciler = OmniOrchestrationReconciler(
        world.omni.store,
        world.omni.state_machine,
        dispatcher=dispatcher,
        card_sink=card_sink,
        conversation_store=world.conversations,
    )

    dispatched, _ = dispatcher.dispatch(
        created.id,
        owner_user_id=ALICE,
        require_turn_delivery=True,
    )
    assert dispatched.requester_session_id == thread.id
    assert len(deliveries) == 1
    worker_id, prompt = deliveries[0]
    assert "Release QA" in prompt
    assert agent_project_id in prompt
    assert created.id in prompt
    assert "Report open PR count" in prompt
    assert description in prompt
    assert "Spend limit updated" not in prompt

    # Orchestrated task workers carry the task-worker wrapper label so the runner
    # suppresses the generic sys_read_inbox parent wake that makes front chat disown work.
    from omnigent.runner.subagent_work import (
        TASK_WORKER_WRAPPER_VALUE,
        _SubagentWorkEntry,
        subagent_needs_inbox_wake,
    )

    worker_conv = world.conversations.get_conversation(worker_id)
    assert worker_conv is not None
    assert worker_conv.labels.get("omnigent.wrapper") == TASK_WORKER_WRAPPER_VALUE
    assert not subagent_needs_inbox_wake(
        _SubagentWorkEntry(
            work_id="w1",
            parent_session_id=thread.id,
            child_session_id=worker_id,
            agent="sub-agent",
            title=created.title,
            status="completed",
            wrapper_label=TASK_WORKER_WRAPPER_VALUE,
        )
    )

    # A premature SessionTurnEnd before any assistant message is persisted must not
    # complete the task with an empty result_summary.
    reconciler.on_turn_ended(
        SessionTurnEnd(
            conversation=worker_conv,
            owner_id=ALICE,
            status="completed",
            result_summary=None,
        )
    )
    still_running = world.omni.store.get_task(created.id)
    assert still_running is not None
    assert still_running.state == S.RUNNING

    # Worker writes its answer, then SessionTurnEnd fires without result_summary.
    worker_answer = "There are 4 open pull requests; the latest is #1391."
    world.conversations.append(
        worker_id,
        [
            NewConversationItem(
                type="message",
                response_id=created.id,
                data=MessageData(
                    role="assistant",
                    agent="worker",
                    content=[{"type": "output_text", "text": worker_answer}],
                ),
            )
        ],
    )
    reconciler.on_turn_ended(
        SessionTurnEnd(
            conversation=worker_conv,
            owner_id=ALICE,
            status="completed",
            result_summary=None,
        )
    )

    detail = world.client.get(f"/v1/factory/tasks/{created.id}", headers=AS_ALICE).json()["task"]
    assert detail["state"] == S.DONE.value
    assert detail["description"] == description
    assert detail["result_summary"] == worker_answer
    assert detail["requester_session_id"] == thread.id

    # Front chat thread received both the running and done progress cards with the worker's answer.
    thread_texts = [
        item.data.content[0]["text"]
        for item in world.conversations.list_items(thread.id).data
        if isinstance(item.data, MessageData)
        and isinstance(item.data.content, list)
        and item.data.content
    ]
    assert any("[running] Report open PR count" in text for text in thread_texts)
    assert any(
        "[done] Report open PR count" in text and worker_answer in text for text in thread_texts
    )


def test_reconciler_ignores_pre_tool_narration_and_completes_with_final_post_tool_answer(
    world: World,
) -> None:
    """Deferred TURN_COMPLETED skips pre-tool narration and captures the final post-tool answer."""
    from omnigent.entities.conversation import (
        FunctionCallData,
        FunctionCallOutputData,
        MessageData,
        NewConversationItem,
    )
    from omnigent.factory.runtime import SessionTurnEnd
    from omnigent.omni_agents.plain_execution import PlainTaskDispatcher
    from omnigent.omni_agents.reconciler import OmniOrchestrationReconciler

    task = world.running_task(title="Audit TaskStateMachine transition guard")
    worker_id = task["worker_session_id"]
    worker_conv = world.conversations.get_conversation(worker_id)
    assert worker_conv is not None

    # Worker emits intermediate pre-tool narration followed by tool call + output.
    pre_tool_narration = (
        "Found the file and read it; stopping my leftover search and checking the graph."
    )
    world.conversations.append(
        worker_id,
        [
            NewConversationItem(
                type="message",
                response_id=task["id"],
                data=MessageData(
                    role="assistant",
                    agent="worker",
                    content=[{"type": "output_text", "text": pre_tool_narration}],
                ),
            ),
            NewConversationItem(
                type="function_call",
                response_id=task["id"],
                data=FunctionCallData(
                    agent="worker",
                    call_id="call_1",
                    name="Bash",
                    arguments='{"command": "cat state_machine.py"}',
                ),
            ),
            NewConversationItem(
                type="function_call_output",
                response_id=task["id"],
                data=FunctionCallOutputData(
                    agent="worker",
                    call_id="call_1",
                    output="require_task_transition(...)",
                ),
            ),
        ],
    )

    dispatcher = PlainTaskDispatcher(world.omni.state_machine)
    reconciler = OmniOrchestrationReconciler(
        world.omni.store,
        world.omni.state_machine,
        dispatcher=dispatcher,
        conversation_store=world.conversations,
        completion_recheck_delays=(),
    )

    # TURN_COMPLETED arrives before the final post-tool assistant message is persisted.
    reconciler.on_turn_ended(
        SessionTurnEnd(
            conversation=worker_conv,
            owner_id=ALICE,
            status="completed",
            result_summary=None,
        )
    )
    mid = world.omni.store.get_task(task["id"])
    assert mid is not None
    assert mid.state == S.RUNNING
    assert mid.result_summary is None

    # Final post-tool assistant answer lands, and reconcile_once drains the deferred completion.
    final_answer = (
        "In state_machine.py, TaskStateMachine validates every transition via "
        "require_task_transition inside a single write transaction."
    )
    world.conversations.append(
        worker_id,
        [
            NewConversationItem(
                type="message",
                response_id=task["id"],
                data=MessageData(
                    role="assistant",
                    agent="worker",
                    content=[{"type": "output_text", "text": final_answer}],
                ),
            )
        ],
    )
    reconciler.reconcile_once()

    done = world.omni.store.get_task(task["id"])
    assert done is not None
    assert done.state == S.DONE
    assert done.result_summary == final_answer
