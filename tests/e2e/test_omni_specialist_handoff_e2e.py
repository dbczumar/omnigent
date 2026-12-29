"""E2E: Omni hands a task to a fitting or named agent, else keeps it with its own workers.

Runs against a real ``omnigent server`` subprocess the way ``test_omni_agent_list_e2e``
does: sessions are seeded in its SQLite file and call tools through the MCP gateway a
native harness uses. Which agent fits is Omni's call; these tests drive each outcome and
check what the server does with it.
"""

from __future__ import annotations

from typing import Any

import httpx

from omnigent.factory.milestones import STUCK_LABEL
from omnigent.factory.stall import WAITING_LABEL
from omnigent.omni_agents.tools import TASK_LABEL_KEY, VIA_LABEL_KEY
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from tests.e2e.test_omni_agent_list_e2e import _accepted, _acting_as, _send
from tests.e2e.test_omni_agent_person_scope_e2e import factory_server  # noqa: F401
from tests.server.routes.test_factory_identity_sessions import ALICE, HEADERS
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_scope import _session
from tests.server.test_omni_agent_sessions import _agent_project


async def _omni_with_agents(
    client: httpx.AsyncClient, db_uri: str
) -> tuple[str, dict[str, str], dict[str, str]]:
    """Alice's Omni, its chat, and her agents by name."""
    omni_id = _agent_project(db_uri)
    activated = await client.post(f"/v1/omni-agents/{omni_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    omni_chat = _session(db_uri, omni_id, ALICE)
    agents = {}
    for name, description in (
        ("Authoring PRs", "Turns code changes into reviewed PRs"),
        ("Deploys", "Ships releases"),
    ):
        failed, made = await _call(
            client, omni_chat, "omni_agent_create", name=name, description=description
        )
        assert not failed, made
        agents[name] = made["id"]
    return omni_id, omni_chat, agents


async def _ticket(client: httpx.AsyncClient, project: str, ticket_id: str) -> dict[str, Any]:
    shown = await client.get(f"/v1/projects/{project}/tickets/{ticket_id}", headers=HEADERS)
    assert shown.status_code == 200, shown.text
    return shown.json()


def _via(ticket: dict[str, Any]) -> list[str]:
    return [label["value"] for label in ticket["labels"] if label["key"] == VIA_LABEL_KEY]


async def test_a_fitting_agent_gets_the_task_and_its_word_comes_back(
    factory_server: tuple[httpx.AsyncClient, str],  # noqa: F811
) -> None:
    client, db_uri = factory_server
    omni_id, omni_chat, agents = await _omni_with_agents(client, db_uri)

    failed, task = await _call(
        client,
        omni_chat,
        "omni_task_record",
        title="Fix the flaky export test",
        handed_to=agents["Authoring PRs"],
        why="it turns code changes into PRs",
    )
    assert not failed, task
    # This server has no host, so the request can't start a turn there: it reads Stuck.
    assert task["reply"] == (
        f"Tracking {task['reference']}: Fix the flaky export test. Handing it to Authoring "
        "PRs (it turns code changes into PRs), but it didn't get it: its thread has no "
        "machine to run on. It's marked Stuck."
    )
    assert task["delivered"] is False
    handed = task["handed_to"]
    assert handed["id"] == agents["Authoring PRs"] and handed["name"] == "Authoring PRs"
    ticket = await _ticket(client, omni_id, task["id"])
    assert _via(ticket) == ["Authoring PRs"]
    keys = {label["key"] for label in ticket["labels"]}
    # Waiting on that agent, so Omni's own Lead doesn't pick it up too.
    assert {TASK_LABEL_KEY, WAITING_LABEL} <= keys
    stuck = [label["value"] for label in ticket["labels"] if label["key"] == STUCK_LABEL]
    assert stuck == ["its thread has no machine to run on"]
    listed = await client.get("/v1/factory/tasks", headers=HEADERS)
    assert listed.status_code == 200, listed.text
    [row] = [row for row in listed.json()["data"] if row["id"] == task["id"]]
    assert row["stuck"] is True
    assert row["stuck_reason"] == "its thread has no machine to run on"

    # The request goes into Alice's thread with it, which files it and answers back.
    asked = await _send(
        client, omni_chat, handed["session_id"], f"File and do for {task['reference']}: fix it."
    )
    assert _accepted(asked), asked.text
    pr_chat = _acting_as(db_uri, handed["session_id"])
    failed, theirs = await _call(
        client, pr_chat, "omni_task_record", title="Fix the flaky export test"
    )
    assert not failed, theirs
    ack = await _send(
        client, pr_chat, omni_chat[ORCHESTRATION_SOURCE_HEADER], f"Filed as {theirs['reference']}."
    )
    assert _accepted(ack), ack.text

    # Asking again reuses the same thread.
    failed, again = await _call(client, omni_chat, "agent_list", agent_id=agents["Authoring PRs"])
    assert not failed and again["data"][0]["session_id"] == handed["session_id"]


async def test_work_no_agent_fits_stays_with_omnis_workers(
    factory_server: tuple[httpx.AsyncClient, str],  # noqa: F811
) -> None:
    client, db_uri = factory_server
    omni_id, omni_chat, _ = await _omni_with_agents(client, db_uri)

    failed, task = await _call(
        client,
        omni_chat,
        "omni_task_record",
        title="Book the offsite venue",
        why="none of your agents takes on bookings",
    )
    assert not failed, task
    assert "handed_to" not in task
    assert task["reply"] == (
        f"Tracking {task['reference']}: Book the offsite venue. My own workers have it "
        "(none of your agents takes on bookings). Progress is in the Tasks tab."
    )
    own = await _ticket(client, omni_id, task["id"])
    assert _via(own) == []
    assert WAITING_LABEL not in {label["key"] for label in own["labels"]}


async def test_the_agent_the_person_names_wins_and_a_wrong_one_files_nothing(
    factory_server: tuple[httpx.AsyncClient, str],  # noqa: F811
) -> None:
    client, db_uri = factory_server
    omni_id, omni_chat, agents = await _omni_with_agents(client, db_uri)

    # A code change, which Authoring PRs fits, but Alice asked for Deploys.
    failed, task = await _call(
        client,
        omni_chat,
        "omni_task_record",
        title="Bump the release version",
        handed_to=agents["Deploys"],
        why="you asked for Deploys",
    )
    assert not failed, task
    assert task["handed_to"]["name"] == "Deploys"
    assert "Handing it to Deploys (you asked for Deploys)" in task["reply"]
    assert _via(await _ticket(client, omni_id, task["id"])) == ["Deploys"]

    # An agent that isn't one of Alice's is refused before anything is filed.
    before = await client.get(f"/v1/projects/{omni_id}/tickets", headers=HEADERS)
    assert before.status_code == 200, before.text
    failed, refused = await _call(
        client, omni_chat, "omni_task_record", title="Do it", handed_to="not-an-agent"
    )
    assert failed, refused
    after = await client.get(f"/v1/projects/{omni_id}/tickets", headers=HEADERS)
    assert after.status_code == 200, after.text
    assert len(after.json()["data"]) == len(before.json()["data"])
