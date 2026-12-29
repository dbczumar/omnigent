"""E2E: a task another agent asked for names that agent, and closes saying what was delivered.

Starts a real ``omnigent server`` subprocess with Factory on and header auth, then drives
it over HTTP. Omni's chat hands Deploys a poem; Deploys' thread records the task, as an
agent does for another agent's message, and its Back office files the work under it.
The person reads which agent asked, never a raw session id. The sub-task is finished the
way a worker finishes one: its result as a comment, then a move to Done. The server's own
task watcher closes the task with that result as its update, not a count of sub-tasks,
and Omni's chat hears it under its own task number without Deploys taking another turn.
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

import httpx

from omnigent.entities.conversation import MessageData, NewConversationItem
from omnigent.omni_agents.task_outcomes import TASK_OUTCOME_EVENT_TYPE
from omnigent.runner.identity import (
    ORCHESTRATION_SOURCE_HEADER,
    RUNNER_TUNNEL_TOKEN_HEADER,
    token_bound_runner_id,
)
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from tests.e2e.test_omni_agent_list_e2e import _accepted, _send
from tests.e2e.test_omni_agent_person_scope_e2e import factory_server  # noqa: F401
from tests.server.routes.test_factory_identity_sessions import ALICE, HEADERS
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_scope import _session
from tests.server.test_omni_agent_sessions import _agent_project

_RESULT = "Wrote the two-line poem: Quiet tickets close at dusk, each one saying what it did."


async def _ticket(client: httpx.AsyncClient, project_id: str, ticket_id: str) -> dict[str, Any]:
    read = await client.get(f"/v1/projects/{project_id}/tickets/{ticket_id}", headers=HEADERS)
    assert read.status_code == 200, read.text
    return read.json()


async def _outcome_lines(client: httpx.AsyncClient, chat_id: str) -> list[str]:
    page = await client.get(
        f"/v1/sessions/{chat_id}/items", headers=HEADERS, params={"limit": 100}
    )
    assert page.status_code == 200, page.text
    return [
        item["resource"]["text"]
        for item in page.json()["data"]
        if item.get("event_type") == TASK_OUTCOME_EVENT_TYPE
    ]


async def test_a_task_another_agent_asked_for_names_it_and_closes_with_what_was_delivered(
    factory_server: tuple[httpx.AsyncClient, str],  # noqa: F811
) -> None:
    client, db_uri = factory_server
    omni_id = _agent_project(db_uri)
    activated = await client.post(f"/v1/omni-agents/{omni_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    omni_chat = _session(db_uri, omni_id, ALICE)
    omni_chat_id = omni_chat[ORCHESTRATION_SOURCE_HEADER]
    failed, made = await _call(
        client, omni_chat, "omni_agent_create", name="Deploys", description="Writes things"
    )
    assert not failed, made
    deploys = made["id"]
    failed, picked = await _call(client, omni_chat, "agent_list", agent_id=deploys)
    assert not failed, picked
    thread_id = picked["data"][0]["session_id"]
    # Deploys' thread runs on a host that's away: the hand-off is saved there for it.
    SqlAlchemyConversationStore(db_uri).set_host_id(
        thread_id, uuid.uuid4().hex, workspace="/work/deploys"
    )
    failed, asked = await _call(
        client, omni_chat, "omni_task_record", title="Get a poem", handed_to=deploys
    )
    assert not failed, asked
    # The thread's own runner then takes its turn on the request.
    token = f"runner-{uuid.uuid4().hex}"
    SqlAlchemyConversationStore(db_uri).set_runner_id(thread_id, token_bound_runner_id(token))
    thread = {
        "X-Forwarded-Email": ALICE,
        ORCHESTRATION_SOURCE_HEADER: thread_id,
        RUNNER_TUNNEL_TOKEN_HEADER: token,
    }

    failed, task = await _call(
        client,
        thread,
        "omni_task_record",
        title="Write a two-line poem",
        details="Keep it short.",
        asked_by_session=omni_chat_id,
    )
    assert not failed, task
    recorded = await _ticket(client, deploys, task["id"])
    omni = await client.get(f"/v1/projects/{omni_id}", headers=HEADERS)
    assert omni.status_code == 200, omni.text
    assert recorded["description"] == f"Asked by {omni.json()['name']}.\n\nKeep it short."
    assert omni_chat_id not in recorded["description"]
    assert {"key": "omni-asked-by", "value": omni_chat_id} in [
        {"key": label["key"], "value": label["value"]} for label in recorded["labels"]
    ]

    # Deploys' Back office files the work under the task and its worker finishes it.
    office = _session(db_uri, deploys, ALICE, role=True)
    failed, child = await _call(client, office, "ticket_create", title="Draft the poem")
    assert not failed, child
    placed = await client.put(
        f"/v1/projects/{deploys}/tickets/{task['id']}/children",
        headers=HEADERS,
        json={"child_ticket_id": child["id"]},
    )
    assert placed.status_code == 200, placed.text
    failed, said = await _call(
        client, office, "ticket_comment", ticket_id=child["id"], text=_RESULT
    )
    assert not failed, said
    failed, moved = await _call(
        client, office, "ticket_update", ticket_id=child["id"], stage_id="done"
    )
    assert not failed, moved

    # The server's task watcher closes it on its own, a moment after the move.
    deadline = asyncio.get_running_loop().time() + 30
    done = await _ticket(client, deploys, task["id"])
    while done["stage_id"] != "done" and asyncio.get_running_loop().time() < deadline:
        await asyncio.sleep(0.2)
        done = await _ticket(client, deploys, task["id"])
    assert done["stage_id"] == "done", done
    assert done["latest_update"] == _RESULT.rstrip(".")
    # Omni's chat hears it under its own number, from the server, as the move is planned.
    heard = await _outcome_lines(client, omni_chat_id)
    while not heard and asyncio.get_running_loop().time() < deadline:
        await asyncio.sleep(0.2)
        heard = await _outcome_lines(client, omni_chat_id)
    assert heard == [f"{asked['reference']} is done: {_RESULT.rstrip('.')}."]


async def test_one_created_agent_hears_how_a_task_it_handed_another_created_agent_ended(
    factory_server: tuple[httpx.AsyncClient, str],  # noqa: F811
) -> None:
    client, db_uri = factory_server
    omni_id = _agent_project(db_uri)
    activated = await client.post(f"/v1/omni-agents/{omni_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    omni_chat = _session(db_uri, omni_id, ALICE)
    made: dict[str, str] = {}
    for name in ("Writers", "Deploys"):
        failed, agent = await _call(
            client, omni_chat, "omni_agent_create", name=name, description=f"{name} things"
        )
        assert not failed, agent
        made[name] = agent["id"]
    # The person's own chat with Writers hands a task to Deploys.
    writers_chat = _session(db_uri, made["Writers"], ALICE)
    writers_chat_id = writers_chat[ORCHESTRATION_SOURCE_HEADER]
    failed, picked = await _call(client, writers_chat, "agent_list", agent_id=made["Deploys"])
    assert not failed, picked
    thread_id = picked["data"][0]["session_id"]
    SqlAlchemyConversationStore(db_uri).set_host_id(
        thread_id, uuid.uuid4().hex, workspace="/work/deploys"
    )
    failed, asked = await _call(
        client, writers_chat, "omni_task_record", title="Ship it", handed_to=made["Deploys"]
    )
    assert not failed, asked
    token = f"runner-{uuid.uuid4().hex}"
    SqlAlchemyConversationStore(db_uri).set_runner_id(thread_id, token_bound_runner_id(token))
    thread = {
        "X-Forwarded-Email": ALICE,
        ORCHESTRATION_SOURCE_HEADER: thread_id,
        RUNNER_TUNNEL_TOKEN_HEADER: token,
    }
    failed, task = await _call(
        client, thread, "omni_task_record", title="Ship it", asked_by_session=writers_chat_id
    )
    assert not failed, task

    # Deploys' thread reports back to Writers' chat, which handed it the task.
    word = await _send(client, thread, writers_chat_id, f"{task['reference']} is filed.")
    assert _accepted(word), word.text

    failed, closed = await _call(
        client,
        thread,
        "ticket_update",
        ticket_id=task["id"],
        stage_id="done",
        comment="Shipped build 42.",
    )
    assert not failed, closed
    deadline = asyncio.get_running_loop().time() + 30
    heard = await _outcome_lines(client, writers_chat_id)
    while not heard and asyncio.get_running_loop().time() < deadline:
        await asyncio.sleep(0.2)
        heard = await _outcome_lines(client, writers_chat_id)
    assert heard == [f"{asked['reference']} is done: Shipped build 42."]


async def test_a_chat_that_handed_a_task_over_hears_when_that_task_is_stuck(
    factory_server: tuple[httpx.AsyncClient, str],  # noqa: F811
) -> None:
    client, db_uri = factory_server
    omni_id = _agent_project(db_uri)
    activated = await client.post(f"/v1/omni-agents/{omni_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    omni_chat = _session(db_uri, omni_id, ALICE)
    omni_chat_id = omni_chat[ORCHESTRATION_SOURCE_HEADER]
    failed, made = await _call(
        client, omni_chat, "omni_agent_create", name="Deploys", description="Ships builds"
    )
    assert not failed, made
    failed, picked = await _call(client, omni_chat, "agent_list", agent_id=made["id"])
    assert not failed, picked
    thread_id = picked["data"][0]["session_id"]
    SqlAlchemyConversationStore(db_uri).set_host_id(
        thread_id, uuid.uuid4().hex, workspace="/work/deploys"
    )
    failed, asked = await _call(
        client, omni_chat, "omni_task_record", title="Ship it", handed_to=made["id"]
    )
    assert not failed, asked
    token = f"runner-{uuid.uuid4().hex}"
    SqlAlchemyConversationStore(db_uri).set_runner_id(thread_id, token_bound_runner_id(token))
    thread = {
        "X-Forwarded-Email": ALICE,
        ORCHESTRATION_SOURCE_HEADER: thread_id,
        RUNNER_TUNNEL_TOKEN_HEADER: token,
    }
    failed, task = await _call(
        client, thread, "omni_task_record", title="Ship it", asked_by_session=omni_chat_id
    )
    assert not failed, task

    # The task can't go on; Omni's chat hears why under its own number, not "filed it".
    failed, flagged = await _call(
        client,
        thread,
        "ticket_update",
        ticket_id=task["id"],
        add_labels=[{"key": "stuck", "value": "no host is available to run it"}],
    )
    assert not failed, flagged
    deadline = asyncio.get_running_loop().time() + 30
    heard = await _outcome_lines(client, omni_chat_id)
    while not heard and asyncio.get_running_loop().time() < deadline:
        await asyncio.sleep(0.2)
        heard = await _outcome_lines(client, omni_chat_id)
    assert heard == [f"{asked['reference']} is stuck: no host is available to run it."]


async def test_with_two_tasks_handed_over_the_line_goes_to_the_one_the_agent_named(
    factory_server: tuple[httpx.AsyncClient, str],  # noqa: F811
) -> None:
    client, db_uri = factory_server
    omni_id = _agent_project(db_uri)
    activated = await client.post(f"/v1/omni-agents/{omni_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    omni_chat = _session(db_uri, omni_id, ALICE)
    omni_chat_id = omni_chat[ORCHESTRATION_SOURCE_HEADER]
    failed, made = await _call(
        client, omni_chat, "omni_agent_create", name="Deploys", description="Ships releases"
    )
    assert not failed, made
    deploys = made["id"]
    failed, picked = await _call(client, omni_chat, "agent_list", agent_id=deploys)
    assert not failed, picked
    thread_id = picked["data"][0]["session_id"]
    store = SqlAlchemyConversationStore(db_uri)
    store.set_host_id(thread_id, uuid.uuid4().hex, workspace="/work/deploys")
    asked = []
    for title in ("Ship the docs", "Ship the app"):
        failed, task = await _call(
            client, omni_chat, "omni_task_record", title=title, handed_to=deploys
        )
        assert not failed, task
        asked.append(task)
    token = f"runner-{uuid.uuid4().hex}"
    store.set_runner_id(thread_id, token_bound_runner_id(token))
    thread = {
        "X-Forwarded-Email": ALICE,
        ORCHESTRATION_SOURCE_HEADER: thread_id,
        RUNNER_TUNNEL_TOKEN_HEADER: token,
    }
    # Deploys' own earlier task keeps its numbers apart from Omni's.
    failed, earlier = await _call(client, thread, "omni_task_record", title="Tidy the runbook")
    assert not failed, earlier
    recorded = []
    for task in asked:
        failed, mine = await _call(
            client, thread, "omni_task_record", title=task["title"], asked_by_session=omni_chat_id
        )
        assert not failed, mine
        recorded.append(mine)

    async def close(ticket_id: str, stage_id: str, comment: str) -> None:
        failed, closed = await _call(
            client,
            thread,
            "ticket_update",
            ticket_id=ticket_id,
            stage_id=stage_id,
            comment=comment,
        )
        assert not failed, closed

    # Nothing says which of the two this is, so no line guesses.
    await close(recorded[0]["id"], "done", "Docs are live.")
    await asyncio.sleep(1)
    assert await _outcome_lines(client, omni_chat_id) == []

    # Deploys acknowledged the app as its own task: that one gets the line, once.
    store.append(
        omni_chat_id,
        [
            NewConversationItem(
                response_id="ack",
                type="message",
                data=MessageData(
                    role="user",
                    content=[
                        {
                            "type": "input_text",
                            "text": f"[Message from session {thread_id}]\n"
                            f"Your {asked[1]['reference']} is my {recorded[1]['reference']}.",
                        }
                    ],
                ),
            )
        ],
    )
    await close(recorded[1]["id"], "done", "App is live.")
    deadline = asyncio.get_running_loop().time() + 30
    heard = await _outcome_lines(client, omni_chat_id)
    while not heard and asyncio.get_running_loop().time() < deadline:
        await asyncio.sleep(0.2)
        heard = await _outcome_lines(client, omni_chat_id)
    assert heard == [f"{asked[1]['reference']} is done: App is live."]
    await close(recorded[1]["id"], "in_progress", "Reopened to recheck.")
    await close(recorded[1]["id"], "done", "App is live again.")
    # custom-lint: disable-next=sleep-then-assert -- a window to show no second line comes
    await asyncio.sleep(1)
    assert await _outcome_lines(client, omni_chat_id) == heard
