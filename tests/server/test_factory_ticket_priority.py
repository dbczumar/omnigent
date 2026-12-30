"""Priority through the real app on an Omni Agent's board, over the ticket routes.

An Urgent ticket filed after a Low one lists first in its stage and its worker starts
knowing it is Urgent; raising the Low ticket's priority wakes that ticket's worker.
"""

from __future__ import annotations

from typing import Any

import pytest

from omnigent.factory.priority import PRIORITY_HIGH, PRIORITY_LOW, PRIORITY_URGENT
from omnigent.factory.ticket_workers import TicketWorkers, open_ticket_worker
from tests.server.routes.test_factory_identity_sessions import (  # noqa: F401
    ALICE,
    client_for,
)
from tests.server.test_factory_ticket_workers import _board, _settled

pytestmark = pytest.mark.asyncio

_AS_ALICE = {"X-Forwarded-Email": ALICE}


async def test_urgent_work_lists_first_starts_urgent_and_a_raise_wakes_its_worker(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    app, project_id, role_id, turns = await _board(client, db_uri, agent=True)
    factory = app.state.factory
    workers = TicketWorkers(app, factory)
    workers.start()
    root = f"/v1/projects/{project_id}/tickets"
    assigned = [{"key": "assignee", "value": role_id}]
    try:
        filed = {}
        for title, priority in [
            ("Tidy the docs", PRIORITY_LOW),
            ("Site is down", PRIORITY_URGENT),
        ]:
            response = await client.post(
                root,
                headers=_AS_ALICE,
                json={"title": title, "labels": assigned, "priority": priority},
            )
            assert response.status_code == 200, response.text
            assert response.json()["priority"] == priority
            filed[title] = response.json()
        await _settled(workers)

        # The coordinator's stage listing takes Urgent first, though it was filed second.
        listed = await client.get(
            root,
            headers=_AS_ALICE,
            params={"stage_id": filed["Tidy the docs"]["stage_id"], "order": "priority"},
        )
        assert listed.status_code == 200, listed.text
        assert [ticket["id"] for ticket in listed.json()["data"]] == [
            filed["Site is down"]["id"],
            filed["Tidy the docs"]["id"],
        ]

        project = factory.project(project_id)
        sessions = {
            title: open_ticket_worker(factory, project, ticket["id"], role_id)
            for title, ticket in filed.items()
        }
        assert all(session is not None for session in sessions.values()), sessions
        kickoffs = dict(turns.sent)
        assert "Priority: Urgent." in kickoffs[sessions["Site is down"].id]
        assert "Priority: Low." in kickoffs[sessions["Tidy the docs"].id]

        # Raising the running Low ticket wakes its own worker, and only it, as the write
        # lands.
        before = len(turns.sent)
        raised = await client.patch(
            f"{root}/{filed['Tidy the docs']['id']}",
            headers=_AS_ALICE,
            json={"priority": PRIORITY_HIGH},
        )
        assert raised.status_code == 200, raised.text
        assert raised.json()["priority"] == PRIORITY_HIGH
        await _settled(workers)
        woken = turns.sent[before:]
        assert [session for session, _ in woken] == [sessions["Tidy the docs"].id], woken
        assert "changed priority from Low to High" in woken[0][1]
        assert "Priority: High\n\n" in woken[0][1]
    finally:
        await workers.stop()
