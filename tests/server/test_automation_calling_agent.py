"""An automation an agent creates without naming an agent runs as that agent.

Asked in chat for an automation, an agent means one that runs as itself, so a create
that leaves out ``agent_id`` targets the session asking for it: its agent, and on an
Omni Agent's project, that Omni Agent.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from omnigent.entities.scheduled_task import DEFAULT_AUTOMATION_PROJECT_NAME
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from omnigent.server.omni_agents import THREAD_LABEL_KEY
from omnigent.session_level_cap import FORWARDED_INPUT_CAP_LABEL
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.host_store import HostStore
from omnigent.stores.scheduled_task_store.sqlalchemy_store import SqlAlchemyScheduledTaskStore
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    HEADERS,
    IDENTITY_AGENT_ID,
    PROJECT_AGENT_ID,
    _agent_in,
    client_for,  # noqa: F401
)
from tests.server.test_omni_agent_sessions import _agent_project

pytestmark = pytest.mark.asyncio

TRIGGER = {"provider": "omnigent", "events": ["ticket.created"]}


def _client(make: Any, db_uri: str) -> Any:
    return make(
        "factory,automations_v2,session_triggers",
        scheduled_tasks=SqlAlchemyScheduledTaskStore(db_uri),
    )


def _body(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "name": "staging pages",
        "prompt": "Summarize the new ticket and reply ok in its thread.",
        "trigger_config": TRIGGER,
        "permission_mode": None,
    }
    body.update(overrides)
    return body


async def test_omni_chat_create_without_agent_targets_the_omni_agent(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = _client(client_for, db_uri)
    omni_id = _agent_project(db_uri)
    activated = await client.post(f"/v1/omni-agents/{omni_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    chat = _agent_in(db_uri, omni_id)
    # A project-scoped agent's Omnigent events are filtered to its own projects.
    trigger = {**TRIGGER, "project_ids": [omni_id]}
    response = await client.post(
        "/v1/scheduled-tasks", json=_body(trigger_config=trigger), headers=chat
    )
    assert response.status_code == 200, response.text
    task = response.json()
    assert task["agent_id"] == IDENTITY_AGENT_ID
    assert task["omni_agent_id"] == omni_id
    assert task["project_id"] == omni_id


async def test_omni_chat_create_swaps_the_default_project_for_the_omni_agent(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = _client(client_for, db_uri)
    omni_id = _agent_project(db_uri)
    activated = await client.post(f"/v1/omni-agents/{omni_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    default = await client.post(
        "/v1/projects", json={"name": DEFAULT_AUTOMATION_PROJECT_NAME}, headers=HEADERS
    )
    assert default.status_code == 200, default.text
    chat = _agent_in(db_uri, omni_id)
    trigger = {**TRIGGER, "project_ids": [omni_id]}
    response = await client.post(
        "/v1/scheduled-tasks",
        json=_body(trigger_config=trigger, project_id=default.json()["id"]),
        headers=chat,
    )
    assert response.status_code == 200, response.text
    assert response.json()["omni_agent_id"] == omni_id


async def test_omni_chat_can_delete_an_automation_that_runs_as_its_agent(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Asked in chat to delete it, the Omni Agent's delete goes through."""
    client = _client(client_for, db_uri)
    task_id, omni_id = await _omni_agent_automation(client, db_uri)
    chat = _agent_in(db_uri, omni_id)
    deleted = await client.delete(f"/v1/scheduled-tasks/{task_id}", headers=chat)
    assert deleted.status_code == 200, deleted.text
    shown = await client.get(f"/v1/scheduled-tasks/{task_id}", headers=HEADERS)
    assert shown.status_code == 404, shown.text


async def test_other_chats_cannot_delete_an_omni_agents_automation(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Another Omni Agent's chat may not delete it."""
    client = _client(client_for, db_uri)
    task_id, _ = await _omni_agent_automation(client, db_uri)
    other_omni = _agent_project(db_uri, name="Scout", builtin=None)
    activated = await client.post(f"/v1/omni-agents/{other_omni}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    chat = _agent_in(db_uri, other_omni)
    deleted = await client.delete(f"/v1/scheduled-tasks/{task_id}", headers=chat)
    assert deleted.status_code == 403, deleted.text
    shown = await client.get(f"/v1/scheduled-tasks/{task_id}", headers=HEADERS)
    assert shown.status_code == 200, shown.text


async def _omni_agent_automation(client: Any, db_uri: str) -> tuple[str, str]:
    """An automation the owner made that runs as an activated Omni Agent: (task, agent)."""
    omni_id = _agent_project(db_uri)
    activated = await client.post(f"/v1/omni-agents/{omni_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    made = await client.post(
        "/v1/scheduled-tasks",
        json=_body(
            agent_id=IDENTITY_AGENT_ID,
            omni_agent_id=omni_id,
            trigger_config=None,
            rrule="FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR;BYHOUR=9;BYMINUTE=0",
        ),
        headers=HEADERS,
    )
    assert made.status_code == 200, made.text
    return made.json()["id"], omni_id


async def test_omni_chat_can_change_an_automation_that_runs_as_its_agent(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Asked in chat to move it to 8am, the Omni Agent's change goes through."""
    client = _client(client_for, db_uri)
    task_id, omni_id = await _omni_agent_automation(client, db_uri)
    chat = _agent_in(db_uri, omni_id)
    moved = "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR;BYHOUR=8;BYMINUTE=0"
    response = await client.patch(
        f"/v1/scheduled-tasks/{task_id}", json={"rrule": moved}, headers=chat
    )
    assert response.status_code == 200, response.text
    shown = await client.get(f"/v1/scheduled-tasks/{task_id}", headers=HEADERS)
    assert shown.json()["rrule"] == moved
    assert shown.json()["agent_id"] == IDENTITY_AGENT_ID
    assert shown.json()["project_id"] == omni_id


@pytest.mark.parametrize(
    "change",
    ["agent", "project", "no-project", "omni-agent"],
)
async def test_omni_chat_cannot_aim_its_agents_automation_elsewhere(
    client_for: Any,  # noqa: F811
    db_uri: str,
    change: str,
) -> None:
    """An edit from the chat must leave the automation running as that Omni Agent."""
    client = _client(client_for, db_uri)
    task_id, omni_id = await _omni_agent_automation(client, db_uri)
    other = await client.post("/v1/projects", json={"name": "elsewhere"}, headers=HEADERS)
    assert other.status_code == 200, other.text
    body = {
        "agent": {"agent_id": PROJECT_AGENT_ID},
        "project": {"project_id": other.json()["id"]},
        "no-project": {"project_id": None},
        "omni-agent": {"omni_agent_id": other.json()["id"]},
    }[change]
    chat = _agent_in(db_uri, omni_id)
    response = await client.patch(f"/v1/scheduled-tasks/{task_id}", json=body, headers=chat)
    assert response.status_code == 403, response.text
    shown = (await client.get(f"/v1/scheduled-tasks/{task_id}", headers=HEADERS)).json()
    assert (shown["agent_id"], shown["project_id"]) == (IDENTITY_AGENT_ID, omni_id)


async def test_named_agent_is_kept(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = _client(client_for, db_uri)
    chat = _agent_in(db_uri, None)
    response = await client.post(
        "/v1/scheduled-tasks", json=_body(agent_id=PROJECT_AGENT_ID), headers=chat
    )
    assert response.status_code == 200, response.text
    task = response.json()
    assert task["agent_id"] == PROJECT_AGENT_ID
    assert task.get("omni_agent_id") is None


async def test_plain_session_create_without_agent_runs_as_that_session(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = _client(client_for, db_uri)
    chat = _agent_in(db_uri, None)
    response = await client.post("/v1/scheduled-tasks", json=_body(), headers=chat)
    assert response.status_code == 200, response.text
    task = response.json()
    assert task["agent_id"] == IDENTITY_AGENT_ID
    assert task.get("omni_agent_id") is None
    assert task["project_id"] is None


async def test_create_without_agent_or_source_session_is_refused(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = _client(client_for, db_uri)
    response = await client.post("/v1/scheduled-tasks", json=_body(), headers=HEADERS)
    assert response.status_code == 400, response.text
    assert "agent_id is required" in response.text
    assert ORCHESTRATION_SOURCE_HEADER not in HEADERS


async def test_omni_chat_can_watch_an_outside_service_as_its_agent(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """A watch continues the session its first run starts, on the Omni Agent's project."""
    client = _client(client_for, db_uri)
    omni_id = _agent_project(db_uri)
    activated = await client.post(f"/v1/omni-agents/{omni_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    body = {
        "name": "Omnigent incidents",
        "permission_mode": None,
        "trigger_template": {
            "source": "pagerduty",
            "event": "triggered",
            "scope": "Omnigent",
            "instructions": "Investigate the incident.",
        },
    }
    response = await client.post(
        "/v1/scheduled-tasks", json=body, headers=_agent_in(db_uri, omni_id)
    )
    assert response.status_code == 200, response.text
    task = response.json()
    assert (task["omni_agent_id"], task["project_id"]) == (omni_id, omni_id)
    assert (task["session_mode"], task["session_id"]) == ("continue", None)
    assert task["agent_id"] == IDENTITY_AGENT_ID


async def test_omni_chat_can_still_change_its_watch_after_the_first_run(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """The first run records the session it started; the chat still pauses the watch."""
    client = _client(client_for, db_uri)
    omni_id = _agent_project(db_uri)
    activated = await client.post(f"/v1/omni-agents/{omni_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    chat = _agent_in(db_uri, omni_id)
    body = {
        "name": "Omnigent incidents",
        "permission_mode": None,
        "trigger_template": {
            "source": "pagerduty",
            "event": "triggered",
            "scope": "Omnigent",
            "instructions": "Investigate the incident.",
        },
    }
    made = await client.post("/v1/scheduled-tasks", json=body, headers=chat)
    assert made.status_code == 200, made.text
    task_id = made.json()["id"]
    first_run = _agent_in(db_uri, omni_id)[ORCHESTRATION_SOURCE_HEADER]
    SqlAlchemyScheduledTaskStore(db_uri).update(task_id, session_id=first_run)
    response = await client.patch(
        f"/v1/scheduled-tasks/{task_id}", json={"state": "paused"}, headers=chat
    )
    assert response.status_code == 200, response.text
    assert response.json()["state"] == "paused"


@pytest.mark.parametrize("relayed", [False, True], ids=["typed", "relayed"])
async def test_a_created_agents_watch_is_its_own_chats_and_not_a_relayed_message(
    client_for: Any,  # noqa: F811
    db_uri: str,
    relayed: bool,
) -> None:
    """A message another session relays is capped, so it can't make the agent's own watch."""
    client = _client(client_for, db_uri)
    agent_id = _agent_project(db_uri, name="Oncall", builtin=None)
    activated = await client.post(f"/v1/omni-agents/{agent_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    chat = _agent_in(db_uri, agent_id)
    store = SqlAlchemyConversationStore(db_uri)
    chat_id = chat[ORCHESTRATION_SOURCE_HEADER]
    store.set_labels(chat_id, {THREAD_LABEL_KEY: agent_id})
    if relayed:
        # The server records an outstanding relayed input's cap while the chat runs it.
        assert store.replace_label_if(
            chat_id, FORWARDED_INPUT_CAP_LABEL, expected=None, value=f'{{"{"a" * 32}":1}}'
        )
    body = {
        "name": "Omnigent incidents",
        "permission_mode": None,
        "trigger_template": {
            "source": "pagerduty",
            "event": "triggered",
            "scope": "Omnigent",
            "scope_operator": "contains",
            "instructions": "Investigate the incident.",
        },
    }
    response = await client.post("/v1/scheduled-tasks", json=body, headers=chat)
    if relayed:
        assert response.status_code == 403, response.text
        assert "relayed from another session" in response.text
    else:
        assert response.status_code == 200, response.text
        assert response.json()["omni_agent_id"] == agent_id


async def test_omni_chat_aims_recurring_work_at_the_agent_it_just_made(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Recurring work with its own process: a new agent under Omni, and its automation."""
    from tests.server.test_factory_tools import _call
    from tests.server.test_omni_agent_sessions import _register

    client = _client(client_for, db_uri)
    unregister = _register(client)
    try:
        omni_id = _agent_project(db_uri)
        activated = await client.post(f"/v1/omni-agents/{omni_id}/activate", headers=HEADERS)
        assert activated.status_code == 200, activated.text
        chat = _agent_in(db_uri, omni_id)
        failed, made = await _call(
            client,
            chat,
            "omni_agent_create",
            name="Security advisories",
            instructions="Triage each open security advisory and file fixes for real ones.",
        )
        assert not failed, made
        assert made["parent_id"] == omni_id
        response = await client.post(
            "/v1/scheduled-tasks",
            json={
                "name": "Weekly security advisory triage",
                "prompt": "Triage the open security advisories and file fixes.",
                "rrule": "FREQ=WEEKLY;BYDAY=MO;BYHOUR=10;BYMINUTE=0",
                "permission_mode": None,
                "project_id": made["id"],
            },
            headers=chat,
        )
        assert response.status_code == 200, response.text
        task = response.json()
        assert (task["omni_agent_id"], task["project_id"]) == (made["id"], made["id"])
        # Nothing was made to run as Omni.
        stored = SqlAlchemyScheduledTaskStore(db_uri).list()
        assert [t.project_id for t in stored] == [made["id"]]
    finally:
        for undo in unregister:
            undo()


async def test_omni_chat_cannot_aim_an_automation_at_an_agent_it_didnt_make(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = _client(client_for, db_uri)
    omni_id = _agent_project(db_uri)
    other_id = _agent_project(db_uri, name="Deploys", builtin=None)
    for agent in (omni_id, other_id):
        activated = await client.post(f"/v1/omni-agents/{agent}/activate", headers=HEADERS)
        assert activated.status_code == 200, activated.text
    response = await client.post(
        "/v1/scheduled-tasks",
        json={
            "name": "Weekly deploy check",
            "prompt": "Check the deploys.",
            "rrule": "FREQ=WEEKLY;BYDAY=MO;BYHOUR=10;BYMINUTE=0",
            "permission_mode": None,
            "project_id": other_id,
        },
        headers=_agent_in(db_uri, omni_id),
    )
    assert response.status_code == 403, response.text
    assert SqlAlchemyScheduledTaskStore(db_uri).list() == []


def _alices_host(db_uri: str) -> str:
    host_id = uuid.uuid4().hex
    HostStore(db_uri).upsert_on_connect(host_id, "alice-laptop", ALICE)
    return host_id


def _watch(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "name": "Omnigent incidents",
        "permission_mode": None,
        "trigger_template": {
            "source": "pagerduty",
            "event": "triggered",
            "scope": "Omnigent",
            "scope_operator": "contains",
            "instructions": "Investigate the incident.",
            "link_back": False,
        },
    }
    body.update(overrides)
    return body


async def test_a_chat_naming_its_own_agent_and_host_makes_its_watch(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Spelling out the chat's own agent and host is the same as leaving them out."""
    client = _client(client_for, db_uri)
    agent_id = _agent_project(db_uri, name="Oncall", builtin=None)
    activated = await client.post(f"/v1/omni-agents/{agent_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    host_id = _alices_host(db_uri)
    chat = _agent_in(db_uri, agent_id, host_id=host_id)
    body = _watch(agent_id=IDENTITY_AGENT_ID, host_id=host_id)
    response = await client.post("/v1/scheduled-tasks", json=body, headers=chat)
    assert response.status_code == 200, response.text
    task = response.json()
    assert (task["omni_agent_id"], task["project_id"]) == (agent_id, agent_id)
    assert (task["agent_id"], task["host_id"]) == (IDENTITY_AGENT_ID, host_id)


async def test_a_chats_watch_runs_on_the_chats_host(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = _client(client_for, db_uri)
    agent_id = _agent_project(db_uri, name="Oncall", builtin=None)
    activated = await client.post(f"/v1/omni-agents/{agent_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    host_id = _alices_host(db_uri)
    chat = _agent_in(db_uri, agent_id, host_id=host_id)
    response = await client.post("/v1/scheduled-tasks", json=_watch(), headers=chat)
    assert response.status_code == 200, response.text
    assert response.json()["host_id"] == host_id


async def test_a_chat_naming_another_agent_is_told_to_leave_it_out(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = _client(client_for, db_uri)
    agent_id = _agent_project(db_uri, name="Oncall", builtin=None)
    activated = await client.post(f"/v1/omni-agents/{agent_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    chat = _agent_in(db_uri, agent_id, placed=True)
    response = await client.post(
        "/v1/scheduled-tasks",
        json=_watch(agent_id=PROJECT_AGENT_ID, project_id=agent_id),
        headers=chat,
    )
    assert response.status_code == 403, response.text
    assert "leave out agent_id" in response.text


async def test_a_chat_naming_its_own_agent_with_the_runners_default_project_makes_its_watch(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = _client(client_for, db_uri)
    agent_id = _agent_project(db_uri, name="Oncall", builtin=None)
    activated = await client.post(f"/v1/omni-agents/{agent_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    default = await client.post(
        "/v1/projects", json={"name": DEFAULT_AUTOMATION_PROJECT_NAME}, headers=HEADERS
    )
    assert default.status_code == 200, default.text
    chat = _agent_in(db_uri, agent_id, host_id=_alices_host(db_uri))
    body = _watch(agent_id=IDENTITY_AGENT_ID, project_id=default.json()["id"])
    response = await client.post("/v1/scheduled-tasks", json=body, headers=chat)
    assert response.status_code == 200, response.text
    assert response.json()["project_id"] == agent_id


async def test_a_chat_on_someone_elses_host_makes_an_unpinned_watch(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = _client(client_for, db_uri)
    agent_id = _agent_project(db_uri, name="Oncall", builtin=None)
    activated = await client.post(f"/v1/omni-agents/{agent_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    host_id = uuid.uuid4().hex
    HostStore(db_uri).upsert_on_connect(host_id, "bob-laptop", "bob@example.com")
    chat = _agent_in(db_uri, agent_id, host_id=host_id)
    response = await client.post("/v1/scheduled-tasks", json=_watch(), headers=chat)
    assert response.status_code == 200, response.text
    assert response.json()["host_id"] is None


WEEKDAYS = "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR;BYHOUR=9;BYMINUTE=0"


def _weekday(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "name": "Count notes",
        "prompt": "Count the .md files.",
        "rrule": WEEKDAYS,
        "permission_mode": None,
    }
    body.update(overrides)
    return body


async def _agents_chat(client: Any, db_uri: str) -> tuple[str, str, dict[str, str]]:
    agent_id = _agent_project(db_uri, name="Counter", builtin=None)
    activated = await client.post(f"/v1/omni-agents/{agent_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    host_id = _alices_host(db_uri)
    return agent_id, host_id, _agent_in(db_uri, agent_id, host_id=host_id)


async def test_a_chats_automation_runs_as_its_agent_on_its_host(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = _client(client_for, db_uri)
    agent_id, host_id, chat = await _agents_chat(client, db_uri)
    response = await client.post("/v1/scheduled-tasks", json=_weekday(), headers=chat)
    assert response.status_code == 200, response.text
    task = response.json()
    assert (task["omni_agent_id"], task["host_id"]) == (agent_id, host_id)


async def test_a_chat_naming_its_own_agents_project_runs_on_the_chats_host(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = _client(client_for, db_uri)
    agent_id, host_id, chat = await _agents_chat(client, db_uri)
    body = _weekday(project_id=agent_id)
    response = await client.post("/v1/scheduled-tasks", json=body, headers=chat)
    assert response.status_code == 200, response.text
    task = response.json()
    assert (task["omni_agent_id"], task["host_id"]) == (agent_id, host_id)


async def test_a_chat_continuing_itself_makes_an_automation_of_its_agent(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = _client(client_for, db_uri)
    agent_id, host_id, chat = await _agents_chat(client, db_uri)
    body = _weekday(session_mode="continue", session_id=chat[ORCHESTRATION_SOURCE_HEADER])
    response = await client.post("/v1/scheduled-tasks", json=body, headers=chat)
    assert response.status_code == 200, response.text
    task = response.json()
    assert (task["omni_agent_id"], task["host_id"]) == (agent_id, host_id)


async def test_a_non_manager_continuing_a_shared_agents_chat_still_sets_its_reminder(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only Managers aim automations at an agent; anyone it's shared with keeps their reminder."""
    from omnigent.omni_agents import automations

    client = _client(client_for, db_uri)
    _agent, _host, chat = await _agents_chat(client, db_uri)
    # Stands in for an agent shared below Manager: building a second user's verified chat
    # in a shared agent takes a whole sharing setup this route doesn't otherwise need.
    monkeypatch.setattr(automations, "can_manage_agent", lambda *_args: False)
    body = _weekday(session_mode="continue", session_id=chat[ORCHESTRATION_SOURCE_HEADER])
    response = await client.post("/v1/scheduled-tasks", json=body, headers=chat)
    assert response.status_code == 200, response.text
    task = response.json()
    assert (task["omni_agent_id"], task["session_id"]) == (None, body["session_id"])
