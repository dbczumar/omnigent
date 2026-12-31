"""An agent with an ongoing purpose watches its own area, and a live incident has its own watch.

The model's choices can't run here, so each test plays the turns the system skills ask for
through the real server's routes: the agent's automations are aimed at its own project,
the sweep is made beside them, and a live incident's watch is deleted when it's over.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from omnigent.omni_agents.guidance import AGENT_CREATE_TOOL_NAME
from omnigent.stores.scheduled_task_store.sqlalchemy_store import SqlAlchemyScheduledTaskStore
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    HEADERS,
    client_for,  # noqa: F401
)
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_create import _omni_with_team
from tests.server.test_omni_agent_scope import _session
from tests.server.test_omni_agent_sessions import _register

pytestmark = pytest.mark.asyncio

INCIDENTS = "Investigates rollouts and incidents."
INCIDENT_INSTRUCTIONS = "Own rollouts and incidents: find each one and report what it needs."
SWEEP_NAME = "Find work from connected sources"
SWEEP_RRULE = "FREQ=MINUTELY;INTERVAL=15"
PAGERDUTY_SCOPE = "Checkout"
SITUATION = "Watch: checkout latency incident"
TIMEZONE = "America/Los_Angeles"


def _pagerduty_template() -> dict[str, Any]:
    return {
        "source": "pagerduty",
        "event": "triggered",
        "scope": PAGERDUTY_SCOPE,
        "scope_operator": "contains",
        "instructions": "Investigate the incident and report what you find.",
    }


def _slack_template() -> dict[str, Any]:
    return {
        "source": "slack",
        "event": "posted",
        "scope": "#incident-channel",
        "scope_operator": "in",
        "instructions": "Read the message and report what it asks for.",
    }


async def _make(client: Any, chat: dict[str, str], name: str, **arguments: Any) -> dict[str, Any]:
    """The automation `sys_scheduled_task_create` makes from *chat*, posted as the tool does."""
    body = {"name": name, "permission_mode": None, "timezone": TIMEZONE, **arguments}
    created = await client.post("/v1/scheduled-tasks", headers=chat, json=body)
    assert created.status_code in (200, 201), created.text
    return created.json()


async def _aimed_at(client: Any, project_id: str) -> list[dict[str, Any]]:
    listed = await client.get("/v1/scheduled-tasks", headers=HEADERS)
    assert listed.status_code == 200, listed.text
    tasks = listed.json()["scheduled_tasks"]
    return [task for task in tasks if task.get("omni_agent_id") == project_id]


async def test_an_incident_agent_gets_its_event_watches_and_the_sweep_in_one_turn(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory", scheduled_tasks=SqlAlchemyScheduledTaskStore(db_uri))
    unregister = _register(client)
    try:
        omni_id = await _omni_with_team(client, db_uri)
        chat = _session(db_uri, omni_id, ALICE)
        failed, made = await _call(
            client,
            chat,
            AGENT_CREATE_TOOL_NAME,
            name="Incidents",
            description=INCIDENTS,
            instructions=INCIDENT_INSTRUCTIONS,
        )
        assert not failed, made
        agent_id = made["id"]

        # The turn the new-agent skill asks for: one automation per source, then the sweep.
        pagerduty = await _make(
            client,
            chat,
            "Watch PagerDuty",
            project_id=agent_id,
            trigger_template=_pagerduty_template(),
        )
        slack = await _make(
            client,
            chat,
            "Watch the incident channel",
            project_id=agent_id,
            trigger_template=_slack_template(),
        )
        sweep = await _make(
            client,
            chat,
            SWEEP_NAME,
            project_id=agent_id,
            rrule=SWEEP_RRULE,
            prompt="Find work from connected sources.",
        )

        for made_task in (pagerduty, slack, sweep):
            assert made_task["omni_agent_id"] == agent_id, made_task
        assert "watches PagerDuty" in pagerduty["prompt"], pagerduty["prompt"][:300]
        assert sweep["rrule"] == SWEEP_RRULE, sweep
        # Together, the agent's automations: two event watches and the sweep, and no task.
        names = sorted(task["name"] for task in await _aimed_at(client, agent_id))
        assert names == sorted(["Watch PagerDuty", "Watch the incident channel", SWEEP_NAME])
        assert await _tickets(client, agent_id) == []
    finally:
        for stop in unregister:
            stop()


async def test_a_live_incident_gets_its_own_watch_and_the_watch_ends_on_resolution(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory", scheduled_tasks=SqlAlchemyScheduledTaskStore(db_uri))
    unregister = _register(client)
    try:
        omni_id = await _omni_with_team(client, db_uri)
        chat = _session(db_uri, omni_id, ALICE)
        failed, made = await _call(
            client,
            chat,
            AGENT_CREATE_TOOL_NAME,
            name="Incidents",
            description=INCIDENTS,
            instructions=INCIDENT_INSTRUCTIONS,
        )
        assert not failed, made
        agent_id = made["id"]
        # The agent's own chat, where its live-incident watch is made.
        own_chat = _session(db_uri, agent_id, ALICE)

        # Left without project_id, as the skill says: the server aims it at the agent.
        until = (datetime.now(UTC) + timedelta(days=7)).strftime("%Y%m%dT%H%M%SZ")
        watch = await _make(
            client,
            own_chat,
            SITUATION,
            prompt="Check the checkout latency incident.",
            rrule=f"FREQ=MINUTELY;INTERVAL=15;UNTIL={until}",
            max_cost_usd=1,
        )
        assert watch["omni_agent_id"] == agent_id, watch
        assert SITUATION in [t["name"] for t in await _aimed_at(client, agent_id)]

        # Resolution: the same turn deletes the watch.
        deleted = await client.delete(f"/v1/scheduled-tasks/{watch['id']}", headers=own_chat)
        assert deleted.status_code in (200, 204), deleted.text
        assert SITUATION not in [t["name"] for t in await _aimed_at(client, agent_id)]
    finally:
        for stop in unregister:
            stop()


async def _tickets(client: Any, project_id: str) -> list[dict[str, Any]]:
    listed = await client.get(f"/v1/projects/{project_id}/tickets", headers=HEADERS)
    assert listed.status_code == 200, listed.text
    return listed.json()["data"]
