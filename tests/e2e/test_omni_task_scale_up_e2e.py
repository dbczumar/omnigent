"""E2E: a task on Omni's board scales up into a project, one way only, and sharing a
task makes it a project too.

Starts a real ``omnigent server`` subprocess with Factory on and header auth, then
drives it over HTTP. Omni's sessions are seeded in the server's SQLite file the way a
runner-bound session is stored, and call tools through the same MCP gateway a native
harness uses.
"""

from __future__ import annotations

import httpx

from omnigent.factory.project_settings import SqlAlchemyFactorySettingsStore
from omnigent.factory.share_provider import SqlProjectShareProvider
from omnigent.factory.ticket_store import SqlAlchemyProjectTicketStore
from omnigent.omni_agents import agent_block
from omnigent.omni_agents.task_projects import SCALE_UP_LINE, TASK_PROJECT_LABEL
from omnigent.server.auth import LEVEL_EDIT
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.e2e.test_omni_agent_person_scope_e2e import factory_server  # noqa: F401
from tests.server.routes.test_factory_identity_sessions import ALICE, HEADERS
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_scope import _session
from tests.server.test_omni_agent_sessions import _agent_project

BOB = "bob@example.com"


async def _task_with_milestones(
    client: httpx.AsyncClient, chat: dict[str, str], title: str, milestones: list[str]
) -> tuple[str, list[str]]:
    failed, task = await _call(client, chat, "omni_task_record", title=title)
    assert not failed, task
    children = []
    for position, milestone in enumerate(milestones):
        failed, child = await _call(
            client, chat, "ticket_create", title=milestone, related_ids=[task["id"]]
        )
        assert not failed, child
        failed, placed = await _call(
            client,
            chat,
            "ticket_child_place",
            ticket_id=task["id"],
            child_ticket_id=child["id"],
            position=position,
        )
        assert not failed, placed
        children.append(child["id"])
    return task["id"], children


async def test_a_task_scales_up_into_a_project_and_never_back(
    factory_server: tuple[httpx.AsyncClient, str],  # noqa: F811
) -> None:
    """Guards scale-up, its lead and Projects entry, the task's link and the refusal."""
    client, db_uri = factory_server
    omni_id = _agent_project(db_uri)
    activated = await client.post(f"/v1/omni-agents/{omni_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    chat = _session(db_uri, omni_id, ALICE)
    task_id, milestones = await _task_with_milestones(
        client, chat, "Move the team to the new build system", ["Pilot", "Rollout", "Outcome"]
    )

    failed, scaled = await _call(client, chat, "omni_task_scale_up", task_id=task_id)
    assert not failed, scaled
    assert scaled["made"] is True and scaled["announcement"] == SCALE_UP_LINE
    project_id = scaled["project_id"]

    # A project of Alice's own, not an agent, with its own lead, under her Projects.
    project = SqlAlchemyProjectStore(db_uri).get(project_id, user_id=ALICE)
    assert project is not None and project.user_id == ALICE
    assert agent_block(project.config) is None
    assert project.name == "Move the team to the new build system"
    assert SqlAlchemyFactorySettingsStore(db_uri).lead_exists(project_id)
    listed = await client.get("/v1/projects", headers=HEADERS)
    assert listed.status_code == 200, listed.text
    assert project_id in {row["id"] for row in listed.json()["data"]}

    # The task keeps its milestones and links to the project in Omni's Tasks tab.
    store = SqlAlchemyProjectTicketStore(db_uri)
    family = store.get_family(omni_id, task_id)
    assert family is not None
    assert [child.ticket_id for child in family.children] == milestones
    panel = await client.get(
        "/v1/factory/tasks", params={"show": "all", "project": omni_id}, headers=HEADERS
    )
    assert panel.status_code == 200, panel.text
    row = next(row for row in panel.json()["data"] if row["id"] == task_id)
    assert row["task_project"] == {"id": project_id, "name": project.name}
    assert row["progress"]["total"] == 3

    # Scaling up again is the same project, with nothing new to announce.
    failed, again = await _call(client, chat, "omni_task_scale_up", task_id=task_id)
    assert not failed, again
    assert again["project_id"] == project_id and again["announcement"] is None

    # One way only: the link can't be removed or pointed at another project.
    failed, refused = await _call(
        client, chat, "ticket_update", ticket_id=task_id, remove_labels=[TASK_PROJECT_LABEL]
    )
    assert failed and "stays one until it's done or dropped" in refused
    other, _ = await _task_with_milestones(client, chat, "Another task", [])
    failed, refused = await _call(
        client,
        chat,
        "ticket_update",
        ticket_id=other,
        add_labels=[{"key": TASK_PROJECT_LABEL, "value": project_id}],
    )
    assert failed and "not by hand" in refused
    task = store.get_ticket(omni_id, task_id)
    assert task is not None
    assert {"key": TASK_PROJECT_LABEL, "value": project_id} in [
        {"key": label["key"], "value": label["value"]} for label in task.labels
    ]
    # A link filed by hand that the project doesn't name back links nowhere, and
    # scaling that task up makes its own project in its place.
    failed, forged = await _call(
        client,
        chat,
        "ticket_create",
        title="A task claiming the project",
        related_ids=[task_id],
        labels=[{"key": TASK_PROJECT_LABEL, "value": project_id}],
    )
    assert not failed, forged
    panel = await client.get(
        "/v1/factory/tasks", params={"show": "all", "project": omni_id}, headers=HEADERS
    )
    rows = {row["id"]: row for row in panel.json()["data"]}
    assert rows[forged["id"]]["task_project"] is None
    failed, own = await _call(client, chat, "omni_task_scale_up", task_id=forged["id"])
    assert not failed, own
    assert own["made"] is True and own["project_id"] != project_id
    # A milestone isn't a task of its own to scale up.
    failed, refused = await _call(client, chat, "omni_task_scale_up", task_id=milestones[0])
    assert failed and "milestone" in refused


async def test_sharing_a_task_makes_it_a_project_shared_with_that_person(
    factory_server: tuple[httpx.AsyncClient, str],  # noqa: F811
) -> None:
    """Guards that a share lands on the task's project, and only from its owner in person."""
    client, db_uri = factory_server
    omni_id = _agent_project(db_uri)
    activated = await client.post(f"/v1/omni-agents/{omni_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    chat = _session(db_uri, omni_id, ALICE)
    task_id, _ = await _task_with_milestones(client, chat, "Plan the offsite", ["Venue"])

    share = f"/v1/omni-agents/{omni_id}/tasks/{task_id}/share"
    # Bob isn't the agent's owner, so the agent reads as missing.
    refused = await client.post(share, headers={"X-Forwarded-Email": BOB}, json={"user_id": ALICE})
    assert refused.status_code == 404, refused.text
    # Sharing exposes the work, so an agent's own request is refused.
    refused = await client.post(share, headers={**chat, **HEADERS}, json={"user_id": BOB})
    assert refused.status_code == 403, refused.text
    shared = await client.post(share, headers=HEADERS, json={"user_id": BOB, "level": "editor"})
    assert shared.status_code == 200, shared.text
    body = shared.json()
    assert body["made"] is True and body["announcement"] == SCALE_UP_LINE
    project = SqlAlchemyProjectStore(db_uri).get(body["project_id"], user_id=ALICE)
    assert project is not None
    assert SqlProjectShareProvider(db_uri).level(project, BOB) == LEVEL_EDIT
    # Omni itself stays unshared: only the task's project is.
    omni = SqlAlchemyProjectStore(db_uri).get(omni_id, user_id=ALICE)
    assert omni is not None
    assert SqlProjectShareProvider(db_uri).level(omni, BOB) is None
    # Sharing again reuses the same project.
    again = await client.post(share, headers=HEADERS, json={"user_id": BOB})
    assert again.status_code == 200, again.text
    assert again.json()["project_id"] == body["project_id"] and again.json()["made"] is False
