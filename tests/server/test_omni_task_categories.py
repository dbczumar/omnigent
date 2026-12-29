"""A task's category: the record field, the label it files, the Tasks API and the guidance."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from omnigent.omni_agents.categories import (
    CATEGORY_MAX_CHARS,
    categories_in_use,
    settled_category,
)
from omnigent.omni_agents.guidance import OMNI_GUIDANCE, TASK_TOOL_NAME
from omnigent.omni_agents.tools import TaskRecord
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    HEADERS,
    client_for,  # noqa: F401
)
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_create import _omni_with_team
from tests.server.test_omni_agent_scope import _session
from tests.server.test_omni_agent_sessions import _register


def test_a_name_that_matches_one_in_use_takes_its_spelling() -> None:
    assert settled_category("  on-CALL ", ["Releases", "On-call"]) == "On-call"
    assert settled_category("Dependency   updates", ["Releases"]) == "Dependency updates"


def test_the_categories_in_use_are_distinct_and_sorted() -> None:
    label_sets = [
        [{"key": "category", "value": "Releases"}, {"key": "omni-task", "value": ""}],
        [{"key": "category", "value": "incidents"}],
        [{"key": "category", "value": "RELEASES"}],
        [{"key": "category", "value": ""}],
        [{"key": "assignee", "value": "On-call"}],
    ]
    assert categories_in_use(label_sets) == ["incidents", "Releases"]


def test_record_takes_a_short_category_and_leaves_it_out_by_default() -> None:
    assert TaskRecord.model_validate({"title": "x"}).category is None
    assert TaskRecord.model_validate({"title": "x", "category": "Releases"}).category == (
        "Releases"
    )
    for wrong in ("", "x" * (CATEGORY_MAX_CHARS + 1)):
        with pytest.raises(ValidationError):
            TaskRecord.model_validate({"title": "x", "category": wrong})


def test_guidance_has_the_agent_name_and_merge_categories_without_asking() -> None:
    assert "give each task you record a `category`" in OMNI_GUIDANCE
    assert "never ask the person to pick one" in OMNI_GUIDANCE
    assert "name a new one only when a new kind of work shows up" in OMNI_GUIDANCE
    assert "`add_labels` with key `category`" in OMNI_GUIDANCE


async def _tasks(client: Any, board: str, **params: str) -> list[dict[str, Any]]:
    listed = await client.get(
        "/v1/factory/tasks",
        params={"show": "all", "project": board, **params},
        headers=HEADERS,
    )
    assert listed.status_code == 200, listed.text
    return listed.json()["data"]


@pytest.mark.asyncio
async def test_recorded_tasks_carry_their_category_and_the_tasks_api_filters_on_it(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        board = await _omni_with_team(client, db_uri)
        chat = _session(db_uri, board, ALICE)
        failed, outage = await _call(
            client, chat, TASK_TOOL_NAME, title="Sign-in is down", category="Incidents"
        )
        assert not failed, outage
        assert outage["categories"] == ["Incidents"]
        failed, release = await _call(
            client, chat, TASK_TOOL_NAME, title="Ship 2.1", category="Releases"
        )
        assert not failed, release
        assert release["categories"] == ["Incidents", "Releases"]
        # Another spelling of one in use joins it rather than starting a third.
        failed, second = await _call(
            client, chat, TASK_TOOL_NAME, title="Checkout errors", category=" incidents"
        )
        assert not failed, second
        assert second["categories"] == ["Incidents", "Releases"]
        failed, plain = await _call(client, chat, TASK_TOOL_NAME, title="Tidy the docs")
        assert not failed, plain

        rows = {row["id"]: row for row in await _tasks(client, board)}
        assert rows[outage["id"]]["category"] == "Incidents"
        assert rows[second["id"]]["category"] == "Incidents"
        assert rows[release["id"]]["category"] == "Releases"
        assert rows[plain["id"]]["category"] is None
        assert {"key": "category", "value": "Releases"} in rows[release["id"]]["labels"]
        assert "category" not in {label["key"] for label in rows[plain["id"]]["labels"]}

        incidents = await _tasks(client, board, category="INCIDENTS")
        assert {row["id"] for row in incidents} == {outage["id"], second["id"]}
        assert await _tasks(client, board, category="Billing") == []
    finally:
        for stop in unregister:
            stop()
