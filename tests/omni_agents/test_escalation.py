"""Labels for tickets filed onto a board outside the ticket writes."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from omnigent.factory.identity_store import LEAD_IDENTITY_UUID
from omnigent.omni_agents import OMNI_AGENT_CONFIG_KEY
from omnigent.omni_agents.escalation import ESCALATES_TO_LABEL, labels_for_new_ticket

OWNER = "alice@example.com"


def _project(config: dict[str, Any]) -> Any:
    return SimpleNamespace(id="p1", user_id=OWNER, config=config)


def test_a_ticket_filed_onto_an_agent_board_goes_to_its_lead_and_owner() -> None:
    source = {"key": "source", "value": "via Schedule"}
    labels = labels_for_new_ticket(_project({OMNI_AGENT_CONFIG_KEY: {}}), [source])
    assert source in labels
    assert {"key": "assignee", "value": f"identity:{LEAD_IDENTITY_UUID}"} in labels
    assert {"key": ESCALATES_TO_LABEL, "value": OWNER} in labels


def test_a_ticket_filed_onto_an_ordinary_board_keeps_its_labels() -> None:
    assert labels_for_new_ticket(_project({}), []) == []
