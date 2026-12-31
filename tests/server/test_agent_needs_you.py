"""An agent's sidebar row says which of its tasks wait on the viewer, by the same rule the
Tasks page's Needs you group uses, so the pill and the page can't disagree.
"""

from __future__ import annotations

from typing import Any

import pytest

from omnigent.factory.global_tasks import list_tasks
from omnigent.factory.stall import NEEDS_HUMAN_LABEL
from omnigent.factory.ticket_store import EventActor, TicketRef
from omnigent.omni_agents.working import clear_busy_cache
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    HEADERS,
    client_for,  # noqa: F401 -- shared fixture
)
from tests.server.test_omni_hand_off_link import _boards
from tests.server.test_task_spin import _IN_PROGRESS, _task, _worker


@pytest.fixture(autouse=True)
def _fresh_answers() -> None:
    clear_busy_cache()


async def _working(client: Any) -> dict[str, Any]:
    clear_busy_cache()
    response = await client.get("/v1/omni-agents/working", headers=HEADERS)
    assert response.status_code == 200, response.text
    return response.json()


async def _needs_you(client: Any) -> dict[str, list[int]]:
    return (await _working(client))["needs_you"]


def _asking(question: str) -> list[dict[str, str]]:
    return [{"key": NEEDS_HUMAN_LABEL, "value": question}]


@pytest.mark.asyncio
async def test_agent_lists_its_tasks_waiting_on_the_viewer_oldest_first(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    omni_id, builder_id = await _boards(client, db_uri)
    assert await _needs_you(client) == {}

    first = _task(factory, db_uri, builder_id, _IN_PROGRESS, _asking("Keep waiting?"))
    _task(factory, db_uri, builder_id, -1, _asking("Already done?"))
    _task(factory, db_uri, builder_id, _IN_PROGRESS)
    second = _task(factory, db_uri, builder_id, _IN_PROGRESS, _asking("Redo it?"))
    rows = list_tasks(factory, ALICE, project_id=builder_id, agent_filter="all", done_days=0)
    assert {row["number"] for row in rows["data"] if row["needs_you"]} == {
        first.number,
        second.number,
    }

    assert await _needs_you(client) == {builder_id: [first.number, second.number]}
    assert omni_id not in await _needs_you(client)

    answered = await client.patch(
        f"/v1/projects/{builder_id}/tickets/{first.id}",
        json={"remove_labels": [NEEDS_HUMAN_LABEL]},
        headers=HEADERS,
    )
    assert answered.status_code == 200, answered.text
    assert await _needs_you(client) == {builder_id: [second.number]}

    done = await client.patch(
        f"/v1/projects/{builder_id}/tickets/{second.id}",
        json={"remove_labels": [NEEDS_HUMAN_LABEL]},
        headers=HEADERS,
    )
    assert done.status_code == 200, done.text
    assert await _needs_you(client) == {}


@pytest.mark.asyncio
async def test_a_running_agent_still_reports_its_waiting_task(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    _omni_id, builder_id = await _boards(client, db_uri)
    busy = _task(factory, db_uri, builder_id, _IN_PROGRESS)
    _worker(db_uri, factory, builder_id, busy.id)
    waiting = _task(factory, db_uri, builder_id, _IN_PROGRESS, _asking("Which one?"))

    clear_busy_cache()
    response = await client.get("/v1/omni-agents/working", headers=HEADERS)
    assert response.status_code == 200, response.text
    body = response.json()
    assert builder_id in body["agents"]
    assert body["needs_you"] == {builder_id: [waiting.number]}


@pytest.mark.asyncio
async def test_a_question_on_a_sub_task_on_another_board_is_one_ask_for_both_rows(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    factory = client._transport.app.state.factory
    omni_id, builder_id = await _boards(client, db_uri)
    parent = _task(factory, db_uri, builder_id, _IN_PROGRESS)
    sub = _task(factory, db_uri, omni_id, _IN_PROGRESS, _asking("Which region?"))
    factory.tickets.place_child(
        TicketRef(builder_id, parent.id),
        TicketRef(omni_id, sub.id),
        position=None,
        actor=EventActor(),
    )

    body = await _working(client)
    assert body["needs_you"].get(builder_id) == [parent.number]
    asks = body["needs_you_asks"]
    # Both boards' rows wait on the same question, so a group counts it once.
    assert asks[builder_id] == [f"{omni_id}:{sub.id}"]
    assert set(asks.get(omni_id, [])) <= {f"{omni_id}:{sub.id}"}
