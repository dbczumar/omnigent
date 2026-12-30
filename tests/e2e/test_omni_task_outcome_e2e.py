"""E2E: the chat that recorded a task hears how it ended, once.

A real ``omnigent server`` and host, with a scripted model. Omni's chat records a task
handed to another agent through the MCP gateway its harness uses, then moves the task
along the way a person or agent would: to Done with a final update, and into Stuck. Each
transition writes one plain line into the chat that recorded the task. A task closed by
its only sub-task says what the sub-task delivered, not the close's count.
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml

from omnigent.factory.ticket_workers import NO_WORKTREE_COMMENT
from omnigent.omni_agents.task_outcomes import TASK_OUTCOME_EVENT_TYPE
from omnigent.runner.identity import (
    ORCHESTRATION_SOURCE_HEADER,
    RUNNER_TUNNEL_TOKEN_HEADER,
    token_bound_runner_id,
)
from omnigent.server.auth import LEVEL_OWNER
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.permission_store.sqlalchemy_store import SqlAlchemyPermissionStore
from tests._helpers.polling import poll_until
from tests._helpers.server_runner import server_runner
from tests._helpers.session import bundle_files, post_session_bundle
from tests.e2e.conftest import configure_mock_llm

_TITLE = "Fix the flaky export test"
_ACK = "Filed it as T-1 on my board."
_PART_FINAL = (
    "Done: rewrote the retry loop so a failed upload waits and tries again three times. "
    "Uploads that failed on a brief outage now finish, the new test covers it, and the "
    "change is merged."
)
_FINAL = (
    "The export test was flaky because two writers shared a temp folder. Each writer now "
    "gets its own folder, the test passes on every run, and the change is merged."
)


def _spec(mock: str) -> dict[str, Any]:
    return {
        "name": "outcome",
        "prompt": "Reply briefly.",
        "executor": {
            "harness": "openai-agents",
            "model": "gpt-4o",
            "auth": {"type": "api_key", "api_key": "mock-key", "base_url": f"{mock}/v1"},
        },
    }


def _omni_chat(db_uri: str, omni_id: str, owner: str, agent_id: str) -> dict[str, str]:
    """Headers of the owner's chat with Omni, as its runner calls tools."""
    conversations = SqlAlchemyConversationStore(db_uri)
    chat = conversations.create_conversation(title="Omni", agent_id=agent_id, project_id=omni_id)
    permissions = SqlAlchemyPermissionStore(db_uri)
    permissions.ensure_user(owner)
    permissions.grant(owner, chat.id, LEVEL_OWNER)
    token = f"runner-{uuid.uuid4().hex}"
    conversations.set_runner_id(chat.id, token_bound_runner_id(token))
    return {ORCHESTRATION_SOURCE_HEADER: chat.id, RUNNER_TUNNEL_TOKEN_HEADER: token}


async def _call(
    client: httpx.AsyncClient, chat: dict[str, str], tool: str, **arguments: Any
) -> tuple[bool, Any]:
    """Call *tool* from *chat* through the gateway its harness uses: failed, and its output."""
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
    assert response.status_code == 200, response.text
    assert "result" in response.json(), response.text
    result = response.json()["result"]
    text = result["content"][0]["text"]
    return bool(result.get("isError")), text if result.get("isError") else json.loads(text)


@pytest.mark.timeout(300)
async def test_the_chat_that_recorded_a_task_hears_when_it_is_done_or_stuck_once(
    tmp_path: Path, isolated_mock_llm_server_url: str
) -> None:
    mock = isolated_mock_llm_server_url
    env = {
        "OMNIGENT_FEATURES": "factory,memory",
        "OPENAI_API_KEY": "mock-key",
        "OPENAI_BASE_URL": f"{mock}/v1",
        "OMNIGENT_SKIP_ONBOARD": "1",
        "OMNIGENT_NO_UPDATE_CHECK": "1",
        "OMNIGENT_DISABLE_CATALOG_LOOKUP": "1",
    }
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    with server_runner(tmp_path / "stack", workspace=workspace, server_env=env) as stack:
        stack.start_host(env=env, cwd=workspace)
        with httpx.Client(base_url=stack.base_url, timeout=60, trust_env=False) as owner:
            poll_until(
                lambda: any(
                    host.get("status") == "online"
                    for host in owner.get("/v1/hosts").json().get("hosts", [])
                ),
                timeout_s=45,
            )
            created = post_session_bundle(
                owner.post,
                "/v1/sessions",
                bundle_files({"agent.yaml": yaml.safe_dump(_spec(mock)).encode()}),
                metadata={"host_id": stack.host_id, "workspace": str(workspace)},
            )
            assert created.status_code in (200, 201), created.text
            agent_id = owner.get(f"/v1/sessions/{created.json()['session_id']}").json()["agent_id"]
            omni = owner.get("/v1/omni-agents").json()["data"][0]
            assert omni["builtin"] == "omni", omni
            person = omni["owner"]
            activated = owner.post(f"/v1/omni-agents/{omni['id']}/activate")
            assert activated.status_code == 200, activated.text

        chat = _omni_chat(stack.database_uri, omni["id"], person, agent_id)
        configure_mock_llm(mock, [{"text": _ACK}], match=_TITLE)
        async with httpx.AsyncClient(
            base_url=stack.base_url, timeout=60, trust_env=False
        ) as client:
            failed, made = await _call(
                client, chat, "omni_agent_create", name="Builder", description="Builds things"
            )
            assert not failed, made
            agent = (await client.get(f"/v1/projects/{made['id']}")).json()
            placed = await client.patch(
                f"/v1/projects/{made['id']}",
                json={
                    "config": {
                        **agent["config"],
                        "host_id": stack.host_id,
                        "workspace": str(workspace),
                        "agent_id": agent_id,
                    }
                },
            )
            assert placed.status_code == 200, placed.text
            failed, task = await _call(
                client,
                chat,
                "omni_task_record",
                title=_TITLE,
                handed_to=made["id"],
                why="you asked for Builder",
            )
            assert not failed, task
            failed, second = await _call(
                client,
                chat,
                "omni_task_record",
                title="Rotate the staging certificate",
                handed_to=made["id"],
                why="you asked for Builder too",
            )
            assert not failed, second

            def outcome_lines() -> list[str]:
                with httpx.Client(base_url=stack.base_url, timeout=60, trust_env=False) as owner:
                    page = owner.get(
                        f"/v1/sessions/{chat[ORCHESTRATION_SOURCE_HEADER]}/items",
                        params={"limit": 100},
                    )
                    page.raise_for_status()
                return [
                    item["resource"]["text"]
                    for item in page.json()["data"]
                    if item.get("event_type") == TASK_OUTCOME_EVENT_TYPE
                ]

            # Done, with the final update: one line, naming the task and its outcome.
            done = await _call(
                client,
                chat,
                "ticket_update",
                ticket_id=task["id"],
                stage_id="done",
                comment=_FINAL,
                final=True,
            )
            assert not done[0], done[1]
            done_line = f"{task['reference']} is done: {_FINAL}"
            poll_until(lambda: done_line in outcome_lines(), timeout_s=120)

            # A later edit to the finished task adds no second line.
            await _call(client, chat, "ticket_comment", ticket_id=task["id"], text="Thanks.")

            # Stuck, with a reason: one line for that flag.
            stuck = await _call(
                client,
                chat,
                "ticket_update",
                ticket_id=second["id"],
                add_labels=[{"key": "stuck", "value": "the certificate authority is down"}],
            )
            assert not stuck[0], stuck[1]
            stuck_line = f"{second['reference']} is stuck: the certificate authority is down."
            poll_until(lambda: stuck_line in outcome_lines(), timeout_s=120)

            # A task whose only sub-task finishes is closed with a count; its line says
            # what the sub-task delivered, and says "done" once.
            failed, third = await _call(
                client,
                chat,
                "omni_task_record",
                title="Fix the retry loop",
                handed_to=made["id"],
                why="you asked for Builder again",
            )
            assert not failed, third
            # The agent's worker files the sub-task on the board.
            created_part = await client.post(
                f"/v1/projects/{omni['id']}/tickets", json={"title": "Rewrite the loop"}
            )
            assert created_part.status_code in (200, 201), created_part.text
            part = created_part.json()
            placed_child = await client.put(
                f"/v1/projects/{omni['id']}/tickets/{third['id']}/children",
                json={"child_ticket_id": part["id"]},
            )
            assert placed_child.status_code == 200, placed_child.text
            part_done = await client.patch(
                f"/v1/projects/{omni['id']}/tickets/{part['id']}",
                json={"stage_id": "done", "comment": _PART_FINAL, "final": True},
            )
            assert part_done.status_code == 200, part_done.text
            rollup_start = f"{third['reference']} is done: rewrote the retry loop"

            def rollup_lines() -> list[str]:
                return [line for line in outcome_lines() if line.startswith(third["reference"])]

            poll_until(lambda: rollup_lines(), timeout_s=120)
            assert [line.startswith(rollup_start) for line in rollup_lines()] == [True]
            assert "Done:" not in rollup_lines()[0] and "finished" not in rollup_lines()[0]

        lines = outcome_lines()
        assert lines.count(done_line) == 1, lines
        assert lines.count(stuck_line) == 1, lines
        # The sub-task that finished posts nothing of its own.
        assert all(
            line.startswith((task["reference"], second["reference"], third["reference"]))
            for line in lines
        ), lines


_REPORT = (
    "## What changed\n\n"
    "- The export job now writes each part to **its own folder**, so two writers never "
    "share a temp file.\n"
    "- A failed upload waits and retries three times before it gives up.\n\n"
    "## How it was checked\n\n"
    "1. Ran the export test 200 times in a row; every run passed.\n"
    "2. Ran the nightly export against a copy of last week's data; the output matched "
    "byte for byte.\n\n"
    "The change is merged and the flaky-test alert is closed."
)


@pytest.mark.timeout(300)
async def test_a_finished_tasks_whole_result_reaches_its_chat_and_its_final_update(
    tmp_path: Path, isolated_mock_llm_server_url: str
) -> None:
    """A long result closed by an ordinary comment still reaches the person whole.

    The chat line carries the full markdown under the one-line summary, and the task's
    Final update is filled from the result. A worker's own final update is kept as is.
    """
    mock = isolated_mock_llm_server_url
    env = {
        "OMNIGENT_FEATURES": "factory,memory",
        "OPENAI_API_KEY": "mock-key",
        "OPENAI_BASE_URL": f"{mock}/v1",
        "OMNIGENT_SKIP_ONBOARD": "1",
        "OMNIGENT_NO_UPDATE_CHECK": "1",
        "OMNIGENT_DISABLE_CATALOG_LOOKUP": "1",
    }
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    with server_runner(tmp_path / "stack", workspace=workspace, server_env=env) as stack:
        stack.start_host(env=env, cwd=workspace)
        with httpx.Client(base_url=stack.base_url, timeout=60, trust_env=False) as owner:
            poll_until(
                lambda: any(
                    host.get("status") == "online"
                    for host in owner.get("/v1/hosts").json().get("hosts", [])
                ),
                timeout_s=45,
            )
            created = post_session_bundle(
                owner.post,
                "/v1/sessions",
                bundle_files({"agent.yaml": yaml.safe_dump(_spec(mock)).encode()}),
                metadata={"host_id": stack.host_id, "workspace": str(workspace)},
            )
            assert created.status_code in (200, 201), created.text
            agent_id = owner.get(f"/v1/sessions/{created.json()['session_id']}").json()["agent_id"]
            omni = owner.get("/v1/omni-agents").json()["data"][0]
            person = omni["owner"]
            activated = owner.post(f"/v1/omni-agents/{omni['id']}/activate")
            assert activated.status_code == 200, activated.text

        chat = _omni_chat(stack.database_uri, omni["id"], person, agent_id)
        configure_mock_llm(mock, [{"text": _ACK}], match=_TITLE)
        async with httpx.AsyncClient(
            base_url=stack.base_url, timeout=60, trust_env=False
        ) as client:
            failed, made = await _call(
                client, chat, "omni_agent_create", name="Builder", description="Builds things"
            )
            assert not failed, made
            agent = (await client.get(f"/v1/projects/{made['id']}")).json()
            placed = await client.patch(
                f"/v1/projects/{made['id']}",
                json={
                    "config": {
                        **agent["config"],
                        "host_id": stack.host_id,
                        "workspace": str(workspace),
                        "agent_id": agent_id,
                    }
                },
            )
            assert placed.status_code == 200, placed.text

            async def record(title: str) -> dict[str, Any]:
                failed, task = await _call(
                    client,
                    chat,
                    "omni_task_record",
                    title=title,
                    handed_to=made["id"],
                    why="asked",
                )
                assert not failed, task
                return task

            def outcome_items() -> list[dict[str, Any]]:
                with httpx.Client(base_url=stack.base_url, timeout=60, trust_env=False) as owner:
                    page = owner.get(
                        f"/v1/sessions/{chat[ORCHESTRATION_SOURCE_HEADER]}/items",
                        params={"limit": 100},
                    )
                    page.raise_for_status()
                return [
                    item["resource"]
                    for item in page.json()["data"]
                    if item.get("event_type") == TASK_OUTCOME_EVENT_TYPE
                ]

            def line_for(task: dict[str, Any]) -> dict[str, Any] | None:
                for resource in outcome_items():
                    if resource["text"].startswith(f"{task['reference']} is done"):
                        return resource
                return None

            async def final_of(task: dict[str, Any]) -> dict[str, Any]:
                response = await client.get(
                    f"/v1/projects/{omni['id']}/tickets/{task['id']}/final-result"
                )
                assert response.status_code == 200, response.text
                return response.json()

            # The worker reports in an ordinary comment, then closes the task bare.
            task = await record(_TITLE)
            commented = await _call(
                client, chat, "ticket_comment", ticket_id=task["id"], text=_REPORT
            )
            assert not commented[0], commented[1]
            closed = await _call(
                client, chat, "ticket_update", ticket_id=task["id"], stage_id="done"
            )
            assert not closed[0], closed[1]
            poll_until(lambda: line_for(task) is not None, timeout_s=120)
            line = line_for(task)
            assert line is not None
            assert line.get("detail") == _REPORT, line
            # The summary line reads as plain text, not raw markdown.
            assert "**" not in line["text"] and "##" not in line["text"], line
            final = await final_of(task)
            assert final["state"] == "present", final
            assert final["result"]["text"] == _REPORT, final

            # Reopened and finished again: the new result, not the first one, is reported.
            reopened = await _call(
                client, chat, "ticket_update", ticket_id=task["id"], stage_id="in_progress"
            )
            assert not reopened[0], reopened[1]
            again = _REPORT.replace("200 times", "500 times").replace("## What", "## Then what")
            commented = await _call(
                client, chat, "ticket_comment", ticket_id=task["id"], text=again
            )
            assert not commented[0], commented[1]
            closed = await _call(
                client, chat, "ticket_update", ticket_id=task["id"], stage_id="done"
            )
            assert not closed[0], closed[1]

            def final_text() -> str | None:
                with httpx.Client(base_url=stack.base_url, timeout=60, trust_env=False) as owner:
                    found = owner.get(
                        f"/v1/projects/{omni['id']}/tickets/{task['id']}/final-result"
                    ).json()
                return (found.get("result") or {}).get("text")

            poll_until(lambda: final_text() == again, timeout_s=120)

            # A worker that writes its own final update keeps it; the line carries it whole.
            second = await record("Rotate the staging certificate")
            own = _REPORT.replace("export", "certificate")
            done = await _call(
                client,
                chat,
                "ticket_update",
                ticket_id=second["id"],
                stage_id="done",
                comment=own,
                final=True,
            )
            assert not done[0], done[1]
            poll_until(lambda: line_for(second) is not None, timeout_s=120)
            assert line_for(second).get("detail") == own  # type: ignore[union-attr]
            kept = await final_of(second)
            assert kept["state"] == "present", kept
            assert kept["result"]["text"] == own, kept
            events = (
                await client.get(f"/v1/projects/{omni['id']}/tickets/{second['id']}/events")
            ).json()
            finals = [
                event
                for event in events.get("data", events.get("items", []))
                if event.get("kind") == "comment" and event.get("payload", {}).get("final")
            ]
            assert len(finals) == 1, finals

            # Closed by its sub-task, the task's own line still carries the note its worker
            # left the person, not only the sub-task's summary of it.
            third = await record("Write a note on what the export job does")
            note = _REPORT.replace("What changed", "What the export job does")
            left = await _call(
                client, chat, "ticket_comment", ticket_id=third["id"], text=note, audience="human"
            )
            assert not left[0], left[1]
            # The person's own words afterwards aren't the result.
            asked = await client.post(
                f"/v1/projects/{omni['id']}/tickets/{third['id']}/comments",
                json={"text": "Can it cover the retry case too?"},
            )
            assert asked.status_code in (200, 201), asked.text
            made_part = await client.post(
                f"/v1/projects/{omni['id']}/tickets", json={"title": "Write the note"}
            )
            assert made_part.status_code in (200, 201), made_part.text
            part = made_part.json()
            placed = await client.put(
                f"/v1/projects/{omni['id']}/tickets/{third['id']}/children",
                json={"child_ticket_id": part["id"]},
            )
            assert placed.status_code == 200, placed.text
            part_done = await client.patch(
                f"/v1/projects/{omni['id']}/tickets/{part['id']}",
                json={"stage_id": "done", "comment": _PART_FINAL, "final": True},
            )
            assert part_done.status_code == 200, part_done.text
            poll_until(lambda: line_for(third) is not None, timeout_s=120)
            detail = line_for(third).get("detail") or ""  # type: ignore[union-attr]
            assert detail.startswith("rewrote the retry loop"), detail
            assert detail.endswith(note), detail
            rolled = await final_of(third)
            assert rolled["state"] == "present", rolled
            assert rolled["result"]["text"] == detail, rolled

            # A sub-task closed by a bare move: the server's note on where its worker started
            # isn't what it delivered.
            fourth = await record("Explain the export job's retries")
            made_part = await client.post(
                f"/v1/projects/{omni['id']}/tickets", json={"title": "Explain the retries"}
            )
            assert made_part.status_code in (200, 201), made_part.text
            part = made_part.json()
            placed = await client.put(
                f"/v1/projects/{omni['id']}/tickets/{fourth['id']}/children",
                json={"child_ticket_id": part["id"]},
            )
            assert placed.status_code == 200, placed.text
            explained = "A failed upload waits and retries three times before it gives up."
            for text in (explained, NO_WORKTREE_COMMENT):
                said = await client.post(
                    f"/v1/projects/{omni['id']}/tickets/{part['id']}/comments",
                    json={"text": text, "audience": "human"},
                )
                assert said.status_code in (200, 201), said.text
            moved = await client.patch(
                f"/v1/projects/{omni['id']}/tickets/{part['id']}", json={"stage_id": "done"}
            )
            assert moved.status_code == 200, moved.text
            poll_until(lambda: line_for(fourth) is not None, timeout_s=120)
            line = line_for(fourth)
            assert line is not None
            assert "worktree" not in line["text"], line
            assert "worktree" not in (line.get("detail") or ""), line
            assert "retries three times" in line["text"], line
