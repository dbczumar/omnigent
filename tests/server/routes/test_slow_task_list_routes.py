"""The working-agents poll and the Tasks list stay within a bounded number of reads as the
caller's agents and boards grow, so each board isn't re-read per agent."""

from __future__ import annotations

import re
from typing import Any

import pytest

from omnigent.factory.project_settings import SqlAlchemyFactorySettingsStore
from tests._helpers.statements import recorded_statements
from tests.server.routes.test_factory_identity_sessions import (  # noqa: F401 -- shared fixture
    ALICE,
    HEADERS,
    client_for,
)
from tests.server.test_omni_agent_sessions import _agent_project

AGENT_BOARDS = 10
#: The caller's boards, shares and lead checks, which each read once for all their agents.
PER_CALLER_READ = re.compile(r"\bFROM (projects|project_shares|project_identities)\b")
#: Most of those caller-wide reads a poll may make, however many agents the caller has.
CALLER_READS_MAX = 8
#: Each agent board's own ticket read, plus its staffing and worker reads when it has open work.
PER_BOARD_READS = 3
#: Every read the working poll makes for ten agent boards with open work plus the Omni board.
#: The fixed-size batched reads keep this flat; one scan per board needs about four times as many.
WORKING_READS_MAX = 14
#: Every read a Tasks list over eight boards makes, batched across the boards.
TASKS_READS_MAX = 12


async def _file(client: Any, project_id: str, title: str) -> str:
    created = await client.post(
        f"/v1/projects/{project_id}/tickets", json={"title": title}, headers=HEADERS
    )
    assert created.status_code == 200, created.text
    return created.json()["id"]


def _agent_board(db_uri: str, name: str, *, builtin: str | None = None) -> str:
    project_id = _agent_project(db_uri, name=name, builtin=builtin)
    SqlAlchemyFactorySettingsStore(db_uri).update(
        project_id, actor_user_id=ALICE, changes={"enabled": True}
    )
    return project_id


def _real(statements: list[str]) -> list[str]:
    return [statement for statement in statements if not statement.startswith("PRAGMA")]


@pytest.mark.asyncio
async def test_working_poll_reads_each_callers_boards_once(client_for: Any, db_uri: str) -> None:  # noqa: F811
    """Ten agent boards with open work cost a fixed read of the caller's boards, then a few
    reads per board, not a whole set of boards' reads for each of them."""
    client = client_for("factory")
    agents = [_agent_board(db_uri, "Omni", builtin="omni")] + [
        _agent_board(db_uri, f"Agent {i}") for i in range(AGENT_BOARDS)
    ]
    for agent in agents:
        await _file(client, agent, "Open work on this agent's board")

    with recorded_statements(db_uri) as statements:
        working = await client.get("/v1/omni-agents/working", headers=HEADERS)
    assert working.status_code == 200, working.text

    reads = _real(statements)
    caller_reads = [statement for statement in reads if PER_CALLER_READ.search(statement)]
    assert len(caller_reads) <= CALLER_READS_MAX, caller_reads
    assert len(reads) <= len(agents) * PER_BOARD_READS + CALLER_READS_MAX, len(reads)
    assert len(reads) <= WORKING_READS_MAX, reads


@pytest.mark.asyncio
async def test_tasks_list_reads_roles_for_all_boards_in_one_read(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """A Tasks list over many boards that each name a role reads the roles in one read."""
    client = client_for("factory")
    boards = [_agent_board(db_uri, f"Board {i}") for i in range(8)]
    for board in boards:
        await _file(client, board, "Work with a role on it")

    with recorded_statements(db_uri) as statements:
        listed = await client.get(
            "/v1/factory/tasks", params={"show": "all", "done_days": "365"}, headers=HEADERS
        )
    assert listed.status_code == 200, listed.text
    assert len({row["project_id"] for row in listed.json()["data"]}) == len(boards)
    assert len(_real(statements)) <= TASKS_READS_MAX, _real(statements)

    # Each board's roles are the identity rows the roles read selects, not the lead check.
    role_reads = [
        s for s in _real(statements) if s.startswith("SELECT project_identities.workspace_id")
    ]
    assert len(role_reads) <= 1, role_reads
