"""Guards that a ticket read carries its source, as the Tasks list reads it from its labels."""

from __future__ import annotations

from typing import Any

import pytest

from omnigent.omni_agents.task_source import person_source, task_source
from tests.factory.test_ticket_journeys import board as board
from tests.server.conftest import _first_party_origin_on_asgi as _first_party_origin_on_asgi
from tests.server.conftest import mock_llm as mock_llm
from tests.server.conftest import runtime_init as runtime_init
from tests.server.routes.test_factory_routes import server as server

pytestmark = pytest.mark.asyncio


async def test_a_ticket_read_carries_the_source_its_labels_record(board: Any) -> None:
    """The task detail reads the ticket, so the ticket's source is the list's source."""
    labels = person_source("alice@example.com", when=7).labels()
    filed = await board.request("POST", "", title="Plan the offsite", labels=labels)
    read = await board.request("GET", f"/{filed['id']}")
    assert read["source"] == task_source(labels)
    assert read["source"]["kind"] == "person"
    assert read["source"]["who"] == "alice@example.com"

    plain = await board.request("POST", "", title="Filed before sources were kept")
    assert (await board.request("GET", f"/{plain['id']}"))["source"] is None
