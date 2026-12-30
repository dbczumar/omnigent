"""A task's category: the record field, the label it files, the Tasks API and the guidance."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from omnigent.omni_agents.categories import (
    CATEGORY_CHIP_CHARS,
    CATEGORY_MAX_CHARS,
    categories_in_use,
    settled_category,
)
from omnigent.omni_agents.guidance import TASK_TOOL_NAME
from omnigent.omni_agents.tools import TaskRecord
from tests._helpers.omni_guidance import assert_lives_in
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    HEADERS,
    client_for,  # noqa: F401
)
from tests.server.routes.test_factory_routes import BOB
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
    assert_lives_in(
        "skill:omni-hand-off",
        "give each task you record a `category`",
        "never ask the person to pick one",
        "name a new one only when none does",
        f"at most {CATEGORY_CHIP_CHARS} characters",
        "`add_labels` with key `category`",
    )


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


@pytest.mark.asyncio
async def test_a_persons_chat_sees_only_their_own_tasks_categories(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        board = await _omni_with_team(client, db_uri)
        bobs_chat = _session(db_uri, board, BOB)
        failed, bobs = await _call(
            client, bobs_chat, TASK_TOOL_NAME, title="Plan the move", category="Office move"
        )
        assert not failed, bobs
        alices_chat = _session(db_uri, board, ALICE)
        failed, alices = await _call(
            client, alices_chat, TASK_TOOL_NAME, title="Sign-in is down", category="office MOVE"
        )
        assert not failed, alices
        # Bob's spelling isn't hers to see, so it isn't adopted either.
        assert alices["categories"] == ["office MOVE"]
    finally:
        for stop in unregister:
            stop()


@pytest.mark.asyncio
async def test_a_task_is_still_filed_when_the_categories_cant_be_read(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    factory = client._transport.app.state.factory

    # Stands in for a board page that can't be opened (a damaged row, a cipher outage):
    # the real store has no switch for that, and only this read is made to fail.
    def unreadable(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("unreadable page")

    try:
        board = await _omni_with_team(client, db_uri)
        chat = _session(db_uri, board, ALICE)
        monkeypatch.setattr(factory.tickets, "list_tickets", unreadable)
        failed, filed = await _call(
            client, chat, TASK_TOOL_NAME, title="Ship 2.1", category=" Releases "
        )
        assert not failed, filed
        assert filed["categories"] == ["Releases"]
        monkeypatch.undo()
        rows = await _tasks(client, board)
        assert [row["category"] for row in rows if row["id"] == filed["id"]] == ["Releases"]
    finally:
        for stop in unregister:
            stop()
