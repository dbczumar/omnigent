"""E2E: a task that scales up into a project starts the project's Lead with the task's context.

A real ``omnigent`` server with Factory on and a real host daemon. An Omni Agent on that
host records a task with sub-tasks and a comment, then scales it up with the person's
ask. The sub-tasks must move to the project's board in order, and the agent's board must
stop coordinating them. The new project's Lead must start on its own within a minute, and
its first turn must carry the ask, the comment and the moved sub-tasks in plain words, and
the Lead may read that task, but nothing else, on the agent's board. A later ask
about the task must reach the same Lead. A scale-up while the chat's host is reconnecting
still briefs the Lead once the host is back, without the person asking again.

No model runs a turn, so no LLM credentials are needed.
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml

from omnigent.factory.identity_store import LEAD_IDENTITY_UUID, identity_key
from omnigent.factory.ticket_store import EventActor, SqlAlchemyProjectTicketStore, TicketRef
from omnigent.runner.identity import (
    ORCHESTRATION_SOURCE_HEADER,
    RUNNER_TUNNEL_TOKEN_HEADER,
    token_bound_runner_id,
)
from omnigent.server.auth import LEVEL_OWNER, RESERVED_USER_LOCAL
from omnigent.stores.conversation_store import PROJECT_IDENTITY_LABEL_KEY
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.permission_store.sqlalchemy_store import SqlAlchemyPermissionStore
from tests._helpers.host import isolated_host
from tests._helpers.live_server import isolated_local_server

pytestmark = pytest.mark.timeout(300)

_TITLE = "Migrate every service to the new build system"
_SUB_TASKS = ["Pilot on the billing service", "Roll out to the rest"]
_STEP = "Port the billing build files"


@dataclass(frozen=True)
class _Env:
    url: str
    db_uri: str
    host_id: str
    workspace: Path


def _agent_yaml(root: Path) -> Path:
    agent_yaml = root / "agent.yaml"
    agent_yaml.write_text(
        yaml.safe_dump(
            {
                "name": "omni-task-scale-up-lead-e2e",
                "prompt": "You are a terse assistant.",
                "executor": {"harness": "openai-agents", "model": "gpt-5.4"},
            }
        ),
        encoding="utf-8",
    )
    return agent_yaml


@pytest.fixture(scope="module")
def env(tmp_path_factory: pytest.TempPathFactory) -> Iterator[_Env]:
    root = tmp_path_factory.mktemp("omni_task_scale_up_lead_e2e")
    workspace = root / "workspace"
    workspace.mkdir()
    with (
        isolated_local_server(
            root / "server",
            extra_args=["--agent", str(_agent_yaml(root))],
            env={"OMNIGENT_FEATURES": "factory"},
        ) as url,
        httpx.Client(base_url=url, trust_env=False, timeout=60.0) as client,
        isolated_host(root / "host", url) as host,
    ):
        host.wait_online(client, timeout=45.0, poll_interval=0.2, require_readiness=False)
        yield _Env(
            url=url,
            db_uri=f"sqlite:///{root / 'server' / 'chat.db'}",
            host_id=host.host_id,
            workspace=workspace,
        )


def _chat(
    db_uri: str, project_id: str, agent_id: str, host_id: str, workspace: Path
) -> dict[str, str]:
    """The agent's chat on *host_id*, stored as a runner-bound session is: its session id
    and runner token."""
    conversations = SqlAlchemyConversationStore(db_uri)
    session = conversations.create_conversation(
        title="Chat",
        agent_id=agent_id,
        project_id=project_id,
        host_id=host_id,
        workspace=str(workspace),
    )
    permissions = SqlAlchemyPermissionStore(db_uri)
    permissions.ensure_user(RESERVED_USER_LOCAL)
    permissions.grant(RESERVED_USER_LOCAL, session.id, LEVEL_OWNER)
    token = f"runner-{uuid.uuid4().hex}"
    conversations.set_runner_id(session.id, token_bound_runner_id(token))
    return {ORCHESTRATION_SOURCE_HEADER: session.id, RUNNER_TUNNEL_TOKEN_HEADER: token}


def _rebind(db_uri: str, session_id: str) -> dict[str, str]:
    """Headers to call tools as *session_id*, rebinding it to a runner token the test holds.

    No model runs the Lead's turns here, so the test makes the calls its runner would. It
    waits for the host's own runner to bind first, then takes the binding over from it.
    """
    conversations = SqlAlchemyConversationStore(db_uri)
    deadline = time.monotonic() + 60.0
    while (session := conversations.get_conversation(session_id)) is None or not session.runner_id:
        assert time.monotonic() < deadline, f"no runner bound to {session_id} in a minute"
        time.sleep(0.25)
    permissions = SqlAlchemyPermissionStore(db_uri)
    permissions.ensure_user(RESERVED_USER_LOCAL)
    permissions.grant(RESERVED_USER_LOCAL, session_id, LEVEL_OWNER)
    token = f"runner-{uuid.uuid4().hex}"
    conversations.replace_runner_id(session_id, token_bound_runner_id(token))
    return {ORCHESTRATION_SOURCE_HEADER: session_id, RUNNER_TUNNEL_TOKEN_HEADER: token}


async def _call(
    client: httpx.AsyncClient, chat: dict[str, str], tool: str, /, **arguments: Any
) -> tuple[bool, Any]:
    """Call *tool* from the agent's chat, as its runner does: whether it failed, and its output."""
    response = await client.post(
        "/v1/factory/mcp",
        headers={
            "X-Omnigent-Session-Id": chat[ORCHESTRATION_SOURCE_HEADER],
            RUNNER_TUNNEL_TOKEN_HEADER: chat[RUNNER_TUNNEL_TOKEN_HEADER],
        },
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": tool, "arguments": arguments},
        },
    )
    assert response.status_code == 200 and "result" in response.json(), response.text
    result = response.json()["result"]
    text = result["content"][0]["text"]
    return (True, text) if result.get("isError") else (False, json.loads(text))


def _ok(response: httpx.Response) -> Any:
    assert response.status_code in (200, 201), (response.request.url, response.text)
    return response.json()


def _turn_texts(client: httpx.Client, db_uri: str, session_id: str) -> list[str]:
    """Every turn sent to *session_id*: those it ran and those held for its runner."""
    items = _ok(client.get(f"/v1/sessions/{session_id}/items", params={"limit": 200}))
    texts = [json.dumps(item) for item in items.get("data", [])]
    held, _ = SqlAlchemyConversationStore(db_uri).list_pending_inputs_page(session_id)
    return texts + [item.data.model_dump_json() for item in held]


def _lead_turn(client: httpx.Client, db_uri: str, project_id: str, needle: str) -> tuple[str, str]:
    """The project's session whose turns mention *needle*, and that turn, within a minute."""
    deadline = time.monotonic() + 60.0
    while True:
        sessions = _ok(
            client.get(
                "/v1/sessions", params={"project_id": project_id, "limit": 50, "visibility": "all"}
            )
        )
        for session in sessions["data"]:
            role = (session.get("labels") or {}).get(PROJECT_IDENTITY_LABEL_KEY)
            if session.get("project_id") != project_id or identity_key(role) != LEAD_IDENTITY_UUID:
                continue
            for text in _turn_texts(client, db_uri, session["id"]):
                if needle in text:
                    return session["id"], text
        assert time.monotonic() < deadline, f"no Lead turn mentioning {needle!r} in a minute"
        time.sleep(0.5)


def _agent_board(url: str, name: str) -> tuple[str, str]:
    """A new Omni Agent's board, set to run the e2e agent: the board's id and the agent's."""
    with httpx.Client(base_url=url, trust_env=False, timeout=60.0) as client:
        agent = _ok(client.post("/v1/omni-agents", json={"name": name}))
        board = _ok(client.post(f"/v1/omni-agents/{agent['id']}/activate"))["id"]
        agents = _ok(client.get("/v1/agents"))
        agent_id = next(
            row["id"] for row in agents["data"] if row["name"] == "omni-task-scale-up-lead-e2e"
        )
        # As on an agent people make, the board saves no host: the agent's chat runs on
        # one, and the project it scales up into starts its lead there too.
        project = _ok(client.get(f"/v1/projects/{board}"))
        assert "host_id" not in project["config"], project["config"]
        config = {**project["config"], "agent_id": agent_id}
        _ok(client.patch(f"/v1/projects/{board}", json={"config": config}))
    return board, agent_id


def _wait_offline(client: httpx.Client, host_id: str) -> None:
    deadline = time.monotonic() + 30.0
    while True:
        hosts = _ok(client.get("/v1/hosts"))["hosts"]
        if not any(h["host_id"] == host_id and h.get("status") == "online" for h in hosts):
            return
        assert time.monotonic() < deadline, f"host {host_id} stayed online"
        time.sleep(0.2)


async def test_a_scaled_up_task_starts_its_lead_with_the_task_and_later_asks(env: _Env) -> None:
    """Guards that the new project's Lead starts at once with the context, and gets follow-ups."""
    board, agent_id = _agent_board(env.url, "Build desk")
    chat = _chat(env.db_uri, board, agent_id, env.host_id, env.workspace)
    async with httpx.AsyncClient(base_url=env.url, trust_env=False, timeout=60.0) as rpc:
        failed, task = await _call(rpc, chat, "omni_task_record", title=_TITLE)
        assert not failed, task
        sub_task_ids = []
        for position, title in enumerate(_SUB_TASKS):
            failed, child = await _call(
                rpc, chat, "ticket_create", title=title, related_ids=[task["id"]]
            )
            assert not failed, child
            sub_task_ids.append(child["id"])
            failed, placed = await _call(
                rpc,
                chat,
                "ticket_child_place",
                ticket_id=task["id"],
                child_ticket_id=child["id"],
                position=position,
            )
            assert not failed, placed
        failed, commented = await _call(
            rpc, chat, "ticket_comment", ticket_id=task["id"], text="Billing goes first."
        )
        assert not failed, commented
        # The pilot has a step of its own, as a worker that split it would file.
        tickets = SqlAlchemyProjectTicketStore(env.db_uri)
        actor = EventActor(user_id=RESERVED_USER_LOCAL)
        pilot = tickets.get_ticket(board, sub_task_ids[0])
        assert pilot is not None
        step = tickets.create_ticket(
            board, title=_STEP, description="", stage_id=pilot.stage_id, actor=actor
        )
        tickets.place_child(
            TicketRef(board, pilot.id), TicketRef(board, step.id), position=None, actor=actor
        )

        failed, scaled = await _call(
            rpc,
            chat,
            "omni_task_scale_up",
            task_id=task["id"],
            handoff="A months-long migration across four teams, done by March.",
        )
        assert not failed, scaled
        assert scaled["made"] is True and scaled["lead_briefed"] is True, scaled
        project_id = scaled["project_id"]

        with httpx.Client(base_url=env.url, trust_env=False, timeout=60.0) as client:
            # The Lead starts on its own, and its first turn carries the ask, the comment
            # and the sub-tasks as work already under way.
            lead, brief = _lead_turn(client, env.db_uri, project_id, "done by March")
            # It runs where the agent's chat does, not hostless where nothing can run it.
            assert _ok(client.get(f"/v1/sessions/{lead}"))["host_id"] == env.host_id
            assert _TITLE in brief
            assert "Billing goes first." in brief
            # The person sees it as the Lead's first message: plain words, no ids, no
            # markers, and no gate on their OK.
            assert "ticket_id" not in brief and "<<<" not in brief
            assert task["id"] not in brief and "wait for the person's OK to plan" in brief
            # The sub-tasks moved to the project's board, in order, as the task's children.
            family = _ok(client.get(f"/v1/projects/{board}/tickets/{task['id']}/children"))
            children = family["children"]
            assert [child["project_id"] for child in children] == [project_id] * len(_SUB_TASKS)
            moved = [
                _ok(client.get(f"/v1/projects/{project_id}/tickets/{child['ticket_id']}"))
                for child in children
            ]
            assert [ticket["title"] for ticket in moved] == _SUB_TASKS
            for ticket in moved:
                assert f"T-{ticket['number']}: {ticket['title']}" in brief
            # The agent's board stops coordinating them: each original is dropped there,
            # naming its new home.
            for sub_task, ticket in zip(sub_task_ids, moved, strict=True):
                original = _ok(client.get(f"/v1/projects/{board}/tickets/{sub_task}"))
                assert original["stage_id"] == "canceled", original
                events = json.dumps(
                    _ok(client.get(f"/v1/projects/{board}/tickets/{sub_task}/events"))
                )
                assert f"as T-{ticket['number']}" in events, events
            # The pilot's own step moved with it, under its copy, and was dropped here.
            steps = _ok(
                client.get(f"/v1/projects/{project_id}/tickets/{moved[0]['id']}/children")
            )["children"]
            assert [child["project_id"] for child in steps] == [project_id], steps
            copied = _ok(client.get(f"/v1/projects/{project_id}/tickets/{steps[0]['ticket_id']}"))
            assert copied["title"] == _STEP
            # Where it came from rides in its description: a comment would wake the Lead.
            assert "Moved from" in copied["description"], copied
            assert _ok(client.get(f"/v1/projects/{board}/tickets/{step.id}"))["stage_id"] == (
                "canceled"
            )
            # The Lead's mandate says how to read the task it took over.
            mandate = _ok(client.get(f"/v1/projects/{project_id}"))["config"]["factory"]
            assert f"project_id {board} and ticket_id {task['id']}" in json.dumps(mandate)
            # The project's list shows the task with its sub-tasks: the same tickets.
            listed = _ok(
                client.get("/v1/factory/tasks", params={"show": "all", "project": project_id})
            )
            row = next(row for row in listed["data"] if row["id"] == task["id"])
            assert row["progress"]["total"] == len(_SUB_TASKS)

        # The agent's board files no new sub-task under the task: the project's Lead does.
        failed, extra = await _call(
            rpc, chat, "ticket_create", title="One more step", related_ids=[task["id"]]
        )
        assert not failed, extra
        failed, refused = await _call(
            rpc,
            chat,
            "ticket_child_place",
            ticket_id=task["id"],
            child_ticket_id=extra["id"],
            position=0,
        )
        assert failed and "project's board" in refused, refused

        # The Lead reads the task it took over on the agent's board, though the board
        # doesn't list the project as a reader.
        other = await _call(rpc, chat, "omni_task_record", title="Unrelated chore")
        assert not other[0], other
        lead_chat = _rebind(env.db_uri, lead)
        failed, read = await _call(
            rpc,
            lead_chat,
            "project_board_read",
            project_id=board,
            action="get",
            ticket_id=task["id"],
        )
        assert not failed, read
        assert _TITLE in read["content"]
        failed, read = await _call(
            rpc,
            lead_chat,
            "project_board_read",
            project_id=board,
            action="comments",
            ticket_id=task["id"],
        )
        assert not failed and "Billing goes first." in read["content"], read
        # Nothing else on the board: not another task, and not the board's list.
        failed, refused = await _call(
            rpc,
            lead_chat,
            "project_board_read",
            project_id=board,
            action="get",
            ticket_id=other[1]["id"],
        )
        assert failed and refused == "Project not found", refused
        failed, refused = await _call(
            rpc,
            lead_chat,
            "project_board_read",
            project_id=board,
            action="comments",
            ticket_id=other[1]["id"],
        )
        assert failed and refused == "Project not found", refused
        failed, refused = await _call(
            rpc, lead_chat, "project_board_read", project_id=board, action="list"
        )
        assert failed and refused == "Project not found", refused

        # A copy's own label can't aim the move at another of the board's tickets.
        failed, relabeled = await _call(
            rpc,
            lead_chat,
            "ticket_update",
            ticket_id=moved[1]["id"],
            add_labels=[{"key": "moved-from", "value": other[1]["id"]}],
        )
        assert not failed, relabeled

        # A later ask about the task goes to the same Lead.
        failed, again = await _call(
            rpc,
            chat,
            "omni_task_scale_up",
            task_id=task["id"],
            handoff="Move the CI images over too.",
        )
        assert not failed, again
        assert again["made"] is False and again["lead_briefed"] is True, again
        # Asking again moves nothing twice.
        with httpx.Client(base_url=env.url, trust_env=False, timeout=60.0) as client:
            family = _ok(client.get(f"/v1/projects/{board}/tickets/{task['id']}/children"))
            assert [child["ticket_id"] for child in family["children"]] == [
                ticket["id"] for ticket in moved
            ]
            listed = _ok(client.get(f"/v1/projects/{project_id}/tickets", params={"limit": 50}))
            titles = [row["title"] for row in listed["data"]]
            assert sorted(titles) == sorted([*_SUB_TASKS, _STEP]), titles
            for untouched in (other[1]["id"], task["id"]):
                stage = _ok(client.get(f"/v1/projects/{board}/tickets/{untouched}"))["stage_id"]
                assert stage != "canceled", untouched

    with httpx.Client(base_url=env.url, trust_env=False, timeout=60.0) as client:
        followed, turn = _lead_turn(client, env.db_uri, project_id, "CI images over too")
    assert followed == lead
    assert "new ask" in turn
    # A later ask carries the whole context too, so a Lead that missed its first brief learns it.
    assert all(title in turn for title in _SUB_TASKS)


async def test_a_scale_up_while_the_host_reconnects_still_briefs_the_lead(
    tmp_path: Path,
) -> None:
    """Guards that a brief that can't start the Lead yet is retried, not left for the person.

    The project's only host is the chat's, briefly gone, as when hosts reconnect after a
    server restart.
    """
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    host_id = uuid.uuid4().hex
    with (
        isolated_local_server(
            tmp_path / "server",
            extra_args=["--agent", str(_agent_yaml(tmp_path))],
            env={"OMNIGENT_FEATURES": "factory"},
        ) as url,
        httpx.Client(base_url=url, trust_env=False, timeout=60.0) as client,
    ):
        db_uri = f"sqlite:///{tmp_path / 'server' / 'chat.db'}"
        with isolated_host(tmp_path / "host-1", url, host_id=host_id) as host:
            host.wait_online(client, timeout=45.0, poll_interval=0.2, require_readiness=False)
            board, agent_id = _agent_board(url, "Wiki desk")
        _wait_offline(client, host_id)

        chat = _chat(db_uri, board, agent_id, host_id, workspace)
        async with httpx.AsyncClient(base_url=url, trust_env=False, timeout=90.0) as rpc:
            failed, task = await _call(rpc, chat, "omni_task_record", title=_TITLE)
            assert not failed, task
            scaling = asyncio.create_task(
                _call(
                    rpc,
                    chat,
                    "omni_task_scale_up",
                    task_id=task["id"],
                    handoff="More agents on this, in parallel.",
                )
            )
            await asyncio.sleep(2.0)
            # The Lead has no host to start on yet, so the call waits for one.
            # The same host comes back, as a restarted daemon does.
            with isolated_host(tmp_path / "host-2", url, host_id=host_id) as back:
                await asyncio.to_thread(
                    back.wait_online,
                    client,
                    timeout=45.0,
                    poll_interval=0.2,
                    require_readiness=False,
                )
                failed, scaled = await scaling
                assert not failed, scaled
                assert scaled["made"] is True and scaled["lead_briefed"] is True, scaled
                lead, _ = _lead_turn(client, db_uri, scaled["project_id"], "in parallel")
                assert _ok(client.get(f"/v1/sessions/{lead}"))["host_id"] == host_id
