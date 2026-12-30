"""The orchestration scorecard's numbers, read through the real server from what it stored."""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from omnigent.entities import MessageData, NewConversationItem
from omnigent.factory.ticket_store import EventActor
from omnigent.factory.ticket_workers import WORKER_INVOLVEMENTS
from omnigent.omni_agents.failure_watch import (
    FAILURE_WATCH_AGENT_ID,
    MARKER_KEY,
    SYSTEM_ACTOR_NAME,
)
from omnigent.omni_agents.hand_offs import HAND_OFF_CHAT_LABEL
from tests.server.routes.test_factory_identity_sessions import (
    HEADERS,
    client_for,  # noqa: F401
)

pytestmark = pytest.mark.asyncio

BOB = {"X-Forwarded-Email": "bob@example.com"}
#: The involvement a worker started for its ticket records.
_WORKING = next(value for value in WORKER_INVOLVEMENTS if value.startswith("Works this ticket"))


def _say(store: Any, conversation_id: str, role: str, text: str) -> None:
    store.append(
        conversation_id,
        [
            NewConversationItem(
                type="message",
                response_id=uuid.uuid4().hex,
                data=MessageData(
                    role=role,
                    agent="worker" if role == "assistant" else None,
                    content=[{"type": "text", "text": text}],
                ),
            )
        ],
    )


async def test_scorecard_reads_an_agents_recorded_tasks(client_for: Any) -> None:  # noqa: F811
    """A clean task, one the watch restarted into a crash loop, and one a person flagged
    come back as one clean finish of three, with each flag's catcher. A board ticket no chat
    recorded isn't a task, and someone without the board sees none of it."""
    client = client_for("factory")
    app = client._transport.app
    factory = app.state.factory
    store = factory.conversation_store
    created = await client.post("/v1/omni-agents", headers=HEADERS, json={"name": "Research"})
    assert created.status_code == 200, created.text
    board = created.json()["project_id"]
    activated = await client.post(
        f"/v1/omni-agents/{created.json()['id']}/activate", headers=HEADERS
    )
    assert activated.status_code == 200, activated.text
    chat = store.create_conversation(title="Research", project_id=board).id
    _say(store, chat, "user", "Export the release notes, and also fix the login page.")

    def record(title: str, *labels: dict[str, str]) -> str:
        return factory.tickets.create_ticket(
            board,
            title=title,
            description="",
            stage_id="open",
            actor=EventActor(session_id=chat),
            labels=[{"key": HAND_OFF_CHAT_LABEL, "value": chat}, *labels],
        ).id

    clean = record("Export the release notes")
    worker = store.create_conversation(title="worker", project_id=board).id
    factory.tickets.link_session(board, clean, worker, involvement=_WORKING)
    _say(store, worker, "assistant", "Reading the notes now.")
    done = await client.patch(
        f"/v1/projects/{board}/tickets/{clean}", json={"stage_id": "done"}, headers=HEADERS
    )
    assert done.status_code == 200, done.text

    looping = record("Fix the login page", {"key": "priority", "value": "urgent"})
    watch = EventActor(agent_id=FAILURE_WATCH_AGENT_ID)
    for marker in (
        {"kind": "restart", "cycle": "c"},
        {"kind": "stuck", "cycle": "c", "tries": 1},
    ):
        factory.tickets.append_event(
            board,
            looping,
            kind="execution",
            payload={"text": "", "system_actor": SYSTEM_ACTOR_NAME, MARKER_KEY: marker},
            actor=watch,
        )

    flagged = record("Draft the announcement")
    stuck = await client.patch(
        f"/v1/projects/{board}/tickets/{flagged}",
        json={"add_labels": [{"key": "stuck", "value": "Waiting on legal"}]},
        headers=HEADERS,
    )
    assert stuck.status_code == 200, stuck.text
    factory.tickets.create_ticket(
        board, title="A note on the board", description="", stage_id="open", actor=EventActor()
    )

    response = await client.get("/v1/factory/orchestration-health", headers=HEADERS)
    assert response.status_code == 200, response.text
    body = response.json()
    assert [entry["id"] for entry in body["boards"]] == [board]
    assert body["attempts"] == 3
    assert body["finished"] == {"clean": 1, "done": 1, "cancelled": 0, "open": 2}
    assert body["timings"]["request_to_recorded"]["count"] == 3
    assert body["timings"]["recorded_to_worker"]["count"] == 1
    assert body["timings"]["recorded_to_worker"]["worst_task"]["ticket_id"] == clean
    assert body["timings"]["recorded_to_progress"]["count"] == 1
    assert (body["restarts"], body["crash_loops"]) == (1, 1)
    assert body["flags"]["by_kind"] == {
        "crash_loop": {"failure_watch": 1},
        "stuck": {"person": 1},
    }
    assert body["urgent"]["count"] == 1
    # One chat recorded all three: its items are the request and the server's lines that
    # one task is done and one is Stuck.
    assert body["chat_items"]["chats"] == [
        {"chat_id": chat, "tasks": 3, "items": 3, "items_floor": False, "items_per_task": 1.0}
    ]
    # The done line is word back; the Stuck one isn't.
    assert body["outcome_lines"] == 1
    assert (body["truncated"], body["unreadable"], body["events_floor"]) == (False, 0, 0)
    assert body["hosts"]["total"] == body["hosts"]["online"] == 0

    narrowed = await client.get(
        "/v1/factory/orchestration-health", params={"project": board, "hours": 1}, headers=HEADERS
    )
    assert narrowed.json()["attempts"] == 3

    outsider = await client.get(
        "/v1/factory/orchestration-health", params={"project": board}, headers=BOB
    )
    assert outsider.status_code == 200, outsider.text
    assert (outsider.json()["boards"], outsider.json()["attempts"]) == ([], 0)
