"""Orchestration lifecycle over real HTTP with server restarts on a file-backed SQLite database."""

from __future__ import annotations

import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient

from omnigent.entities import Conversation
from omnigent.entities.conversation import MessageData
from omnigent.factory.runtime import SessionTurnEnd
from omnigent.omni_agents.models import SystemNoticeKind, TaskLifecycleState
from omnigent.omni_agents.reconciler import HOST_OFFLINE_HOLD_STATE
from omnigent.runtime import pending_elicitations
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.util.uuid import nonsecret_uuid4_hex
from tests.server.test_project_access_provider import (
    AGENT_ID,
    ALICE,
    _build_app,
    _seed_session,
)

S = TaskLifecycleState
AS_ALICE = {"X-Forwarded-Email": ALICE}
ACK_SLA_S = 10.0
WORKER_START_SLA_S = 60.0


class Server:
    """One booted app (stores, hooks, reconciler) on a shared database file."""

    def __init__(self, db_uri: str, tmp_path: Path) -> None:
        self.db_uri = db_uri
        self.app: FastAPI = _build_app(db_uri, tmp_path, None, "factory")
        self.app.state.factory.start_beta_hooks()
        self.client = TestClient(self.app)
        self.conversations = SqlAlchemyConversationStore(db_uri)

    @property
    def factory(self) -> Any:
        return self.app.state.factory

    def close(self) -> None:
        self.client.close()
        self.factory.close()

    def create_project(self) -> str:
        created = self.client.post("/v1/projects", json={"name": "Board"}, headers=AS_ALICE)
        assert created.status_code == 200, created.text
        return created.json()["id"]

    def create_task(self, project_id: str, requester: str, title: str) -> tuple[dict, float]:
        started = time.monotonic()
        response = self.client.post(
            "/v1/factory/tasks",
            json={
                "agent_id": AGENT_ID,
                "project_id": project_id,
                "title": title,
                "requester_session_id": requester,
            },
            headers=AS_ALICE,
        )
        elapsed = time.monotonic() - started
        assert response.status_code == 201, response.text
        return response.json(), elapsed

    def dispatch(self, task_id: str, host_id: str | None = None) -> tuple[dict, float]:
        body = {"host_id": host_id} if host_id else None
        started = time.monotonic()
        response = self.client.post(
            f"/v1/factory/tasks/{task_id}/dispatch-plain", json=body, headers=AS_ALICE
        )
        elapsed = time.monotonic() - started
        assert response.status_code == 200, response.text
        return response.json()["task"], elapsed

    def task(self, task_id: str) -> dict[str, Any]:
        response = self.client.get(f"/v1/factory/tasks/{task_id}", headers=AS_ALICE)
        assert response.status_code == 200, response.text
        return response.json()["task"]

    def texts(self, session_id: str) -> list[str]:
        items = self.conversations.list_items(session_id, limit=100).data
        return [
            block["text"]
            for item in items
            if item.type == "message"
            if isinstance(item.data, MessageData)
            for block in item.data.content
            if block.get("type") == "output_text"
        ]

    def turn_ended(
        self,
        worker_id: str,
        status: str,
        result: str | None = None,
        failure_code: str | None = None,
    ) -> None:
        conversation = self.conversations.get_conversation(worker_id)
        assert isinstance(conversation, Conversation)
        event = SessionTurnEnd(
            conversation, ALICE, status, failure_code=failure_code, result_summary=result
        )
        self.factory.extensions.emit_turn_ended(event)

    def feed(self) -> dict[str, Any]:
        response = self.client.get("/v1/needs-you", headers=AS_ALICE)
        assert response.status_code == 200, response.text
        return response.json()


@contextmanager
def booted(db_uri: str, tmp_path: Path) -> Iterator[Server]:
    pending_elicitations.reset_for_tests()
    server = Server(db_uri, tmp_path)
    try:
        yield server
    finally:
        server.close()
        pending_elicitations.reset_for_tests()


def test_direct_task_meets_ack_and_start_slas_and_completes_atomically(
    db_uri: str, tmp_path: Path
) -> None:
    with booted(db_uri, tmp_path) as server:
        requester = _seed_session(db_uri, ALICE)
        project_id = server.create_project()

        task, ack_s = server.create_task(project_id, requester, "Fix the build")
        assert ack_s <= ACK_SLA_S
        running, start_s = server.dispatch(task["id"])
        assert start_s <= WORKER_START_SLA_S

        worker = server.conversations.get_conversation(running["worker_session_id"])
        assert worker is not None and worker.kind == "sub_agent"
        assert worker.parent_conversation_id == requester
        assert server.texts(requester) == ["[running] Fix the build\nStarted: Fix the build"]

        server.turn_ended(worker.id, "completed", "Fixed 3 files")

        done = server.task(task["id"])
        assert done["state"] == S.DONE and done["result_summary"] == "Fixed 3 files"
        assert server.texts(requester) == [
            "[running] Fix the build\nStarted: Fix the build",
            "[done] Fix the build\nFinished: Fix the build\nFixed 3 files",
        ]
        assert server.feed()["items"] == []
        assert server.feed()["systemic_banners"] == []


def _handoff_source(server: Server, db_uri: str) -> tuple[str, str]:
    requester = _seed_session(db_uri, ALICE)
    project_id = server.create_project()
    task, _ = server.create_task(project_id, requester, "Ship the feature")
    server.dispatch(task["id"])
    waiting = server.client.patch(
        f"/v1/factory/tasks/{task['id']}",
        json={"state": S.WAITING_ON_DEPENDENCY, "change_summary": "Waiting on specialist"},
        headers=AS_ALICE,
    )
    assert waiting.status_code == 200, waiting.text
    return task["id"], requester


def _move_handoff(server: Server, handoff_id: str, state: str, result: str | None = None) -> dict:
    response = server.client.patch(
        f"/v1/factory/handoffs/{handoff_id}",
        json={"state": state, "result_summary": result},
        headers=AS_ALICE,
    )
    assert response.status_code == 200, response.text
    return response.json()["handoff"]


def test_specialist_handoff_completes_cleanly_and_updates_the_source_task(
    db_uri: str, tmp_path: Path
) -> None:
    with booted(db_uri, tmp_path) as server:
        task_id, _ = _handoff_source(server, db_uri)
        created = server.client.post(
            f"/v1/factory/tasks/{task_id}/handoffs",
            json={"target_agent_id": nonsecret_uuid4_hex()},
            headers=AS_ALICE,
        )
        assert created.status_code == 201, created.text
        handoff_id = created.json()["handoff"]["id"]
        assert created.json()["handoff"]["state"] == "dispatched"

        for state in ("accepted", "running"):
            assert _move_handoff(server, handoff_id, state)["state"] == state
        finished = _move_handoff(server, handoff_id, "completed", "Specialist report")
        assert finished["state"] == "completed"

        source = server.task(task_id)
        assert source["state"] == S.RUNNING
        assert source["result_summary"] == "Specialist report"
        assert server.feed()["items"] == []
        assert server.feed()["systemic_banners"] == []


def test_canceling_a_source_task_cancels_its_in_flight_handoffs(
    db_uri: str, tmp_path: Path
) -> None:
    with booted(db_uri, tmp_path) as server:
        task_id, _ = _handoff_source(server, db_uri)
        handoff_ids = []
        for _ in range(2):
            created = server.client.post(
                f"/v1/factory/tasks/{task_id}/handoffs",
                json={"target_agent_id": nonsecret_uuid4_hex()},
                headers=AS_ALICE,
            )
            assert created.status_code == 201, created.text
            handoff_ids.append(created.json()["handoff"]["id"])
        _move_handoff(server, handoff_ids[1], "accepted")

        canceled = server.client.patch(
            f"/v1/factory/tasks/{task_id}",
            json={"state": S.CANCELED, "change_summary": "No longer needed"},
            headers=AS_ALICE,
        )
        assert canceled.status_code == 200, canceled.text

        detail = server.client.get(f"/v1/factory/tasks/{task_id}", headers=AS_ALICE).json()
        assert detail["task"]["state"] == S.CANCELED
        assert sorted(h["id"] for h in detail["handoffs"]) == sorted(handoff_ids)
        assert {h["state"] for h in detail["handoffs"]} == {"canceled"}


def test_a_restarted_server_relaunches_the_worker_after_the_host_reconnects(
    db_uri: str, tmp_path: Path
) -> None:
    host_id = nonsecret_uuid4_hex()
    requester = _seed_session(db_uri, ALICE)

    with booted(db_uri, tmp_path) as first:
        project_id = first.create_project()
        task, _ = first.create_task(project_id, requester, "Survive a restart")
        running, _ = first.dispatch(task["id"], host_id)
        first_worker = running["worker_session_id"]
        first.factory.runner_disconnected(first_worker, host_id)
        held = first.task(task["id"])
        assert held["state"] == HOST_OFFLINE_HOLD_STATE
        [banner] = first.feed()["systemic_banners"]
        assert banner["notice_kind"] == SystemNoticeKind.HOST_OFFLINE

    with booted(db_uri, tmp_path) as second:
        assert second.task(task["id"])["state"] == HOST_OFFLINE_HOLD_STATE
        second.factory.host_reconnected(host_id)

        resumed = second.task(task["id"])
        assert resumed["state"] == S.RUNNING
        fresh_worker = resumed["worker_session_id"]
        assert fresh_worker and fresh_worker != first_worker
        conversation = second.conversations.get_conversation(fresh_worker)
        assert conversation is not None and conversation.kind == "sub_agent"
        assert second.feed()["systemic_banners"] == []

        second.turn_ended(fresh_worker, "completed", "Done after restart")

        done = second.task(task["id"])
        assert done["state"] == S.DONE and done["result_summary"] == "Done after restart"
        assert second.texts(requester)[-1] == (
            "[done] Survive a restart\nFinished: Survive a restart\nDone after restart"
        )


def test_budget_pauses_bubble_into_one_banner_and_one_click_unblocks_them(
    db_uri: str, tmp_path: Path
) -> None:
    with booted(db_uri, tmp_path) as server:
        requester = _seed_session(db_uri, ALICE)
        project_id = server.create_project()
        task_ids = []
        for index in range(4):
            task, _ = server.create_task(project_id, requester, f"Task {index}")
            running, _ = server.dispatch(task["id"])
            server.turn_ended(
                running["worker_session_id"], "failed", failure_code="budget_exhausted"
            )
            task_ids.append(task["id"])
        assert {server.task(t)["state"] for t in task_ids} == {S.PAUSED_BUDGET}

        feed = server.feed()
        [banner] = feed["systemic_banners"]
        assert banner["affected_count"] == 4
        assert banner["notice_kind"] == SystemNoticeKind.BUDGET_EXHAUSTED

        response = server.client.post(
            "/v1/needs-you/bulk-unblock",
            json={"group_key": banner["group_key"]},
            headers=AS_ALICE,
        )
        assert response.status_code == 200, response.text
        assert sorted(response.json()["resumed_task_ids"]) == sorted(task_ids)
        assert {server.task(t)["state"] for t in task_ids} == {S.QUEUED}
        assert server.feed()["systemic_banners"] == []
