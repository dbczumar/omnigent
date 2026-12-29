"""Agent entries: each agent's owner, Managers and this month's board activity.

Runs through the real server app. Alice owns the agent and shares it (Bob an Editor,
Carol a Viewer, Erin a Manager); Dave has no access.
"""

from __future__ import annotations

import time
from typing import Any

import pytest

from omnigent.factory import agent_activity
from omnigent.factory.agent_activity import (
    MERGED_PRS_STALE_SECONDS,
    activity_summary,
    month_start,
    refresh_if_stale,
)
from omnigent.factory.beta.store import Doc
from omnigent.omni_agents import entries
from omnigent.omni_agents.guidance import AGENT_CREATE_TOOL_NAME, AGENT_LIST_TOOL_NAME
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    HEADERS,
    client_for,  # noqa: F401
)
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_create import BOB as TEAM_MANAGER
from tests.server.test_omni_agent_create import _omni_with_team
from tests.server.test_omni_agent_scope import _session
from tests.server.test_omni_agent_sessions import _register
from tests.server.test_omni_agent_sharing import BOB, CAROL, DAVE, ERIN, _as, _shared_agent

#: Refresh steps a test takes before giving up on the merged-PR snapshot.
_REFRESH_STEPS = 50


@pytest.fixture(autouse=True)
def _fresh_activity() -> Any:
    agent_activity.clear_cache()
    entries.clear_managers_cache()
    yield
    agent_activity.clear_cache()
    entries.clear_managers_cache()


class _Board:
    """Just the gate and refresh-marker reads ``refresh_if_stale`` makes.

    A stand-in, not the real runtime: the case under test is a marker a build left
    behind, which a live server only writes when a build is cut off midway.
    """

    def __init__(self, marker: dict[str, Any], updated_at: int) -> None:
        self.beta = self
        self._doc = Doc("p1", "merged_prs_refresh", "refresh", marker, updated_at, None)

    def beta_open(self, project_id: str) -> bool:
        return True

    def get_doc(self, project_id: str, kind: str, key: str) -> Doc:
        return self._doc

    def project(self, project_id: str, **_: Any) -> None:
        return None


def test_a_build_cut_off_midway_is_resumed_once_its_mark_is_stale() -> None:
    now = 1_800_000_000
    building = {
        "v": 1,
        "complete": True,
        "building": True,
        "refreshed_at": now - 7_200,
        "count": 3,
    }
    recent = _Board(building, updated_at=now - 60)
    assert refresh_if_stale(recent, "p1", now=now) is False  # type: ignore[arg-type]
    stalled = _Board(building, updated_at=now - MERGED_PRS_STALE_SECONDS - 1)
    assert refresh_if_stale(stalled, "p1", now=now) is True  # type: ignore[arg-type]
    fresh = {"v": 1, "complete": True, "refreshed_at": now - 60, "count": 3}
    assert refresh_if_stale(_Board(fresh, now - 60), "p1", now=now) is False  # type: ignore[arg-type]


def test_a_failed_gate_read_leaves_the_entry_without_activity() -> None:
    class Broken:
        def beta_open(self, project_id: str) -> bool:
            raise RuntimeError("store down")

    class Project:
        id = "p1"

    assert agent_activity.agent_activity(Broken(), Project()) is None  # type: ignore[arg-type]


async def finish_with_prs(client: Any, project_id: str, title: str, prs: list[str]) -> None:
    """File a ticket on the board as its owner, link *prs* to it, and move it to Done."""
    root = f"/v1/projects/{project_id}/tickets"
    filed = await client.post(root, json={"title": title}, headers=HEADERS)
    assert filed.status_code == 200, filed.text
    done = await client.patch(
        f"{root}/{filed.json()['id']}",
        json={
            "stage_id": "done",
            "comment": "Shipped.",
            "outputs": [{"type": "pull_request", "url": url} for url in prs],
        },
        headers=HEADERS,
    )
    assert done.status_code == 200, done.text


async def refresh_merged_prs(client: Any, project_id: str) -> None:
    """Build the board's merged-PR snapshot the way an Editor's refresh does."""
    path = f"/v1/projects/{project_id}/factory/beta/merged-prs/refresh"
    for _ in range(_REFRESH_STEPS):
        step = await client.post(path, headers=HEADERS)
        assert step.status_code == 200, step.text
        if step.json().get("building") is not True:
            return
    raise AssertionError("The merged-PR snapshot didn't finish")


def test_the_summary_names_what_happened_this_month() -> None:
    assert activity_summary({"merged_prs": 7, "tasks_done": 12}) == (
        "7 PRs merged · 12 tasks done this month"
    )
    assert activity_summary({"merged_prs": 1, "tasks_done": 0}) == "1 PR merged this month"
    assert activity_summary({"merged_prs": None, "tasks_done": 1}) == "1 task done this month"
    assert (
        activity_summary({"merged_prs": 2_000, "merged_prs_more": True, "tasks_done": 0})
        == "2000+ PRs merged this month"
    )
    assert activity_summary({"merged_prs": None, "tasks_done": 0}) == "No activity this month"


def test_the_month_starts_on_the_first_at_midnight_utc() -> None:
    # 2026-12-29T12:00:00Z
    assert month_start(1_798_545_600) == 1_796_083_200  # 2026-12-01T00:00:00Z


@pytest.mark.asyncio
async def test_an_entry_counts_the_boards_merged_prs_and_done_tasks_this_month(
    client_for: Any,  # noqa: F811
) -> None:
    client = client_for("factory")
    agent = await _shared_agent(client)
    pid = agent["project_id"]
    await finish_with_prs(
        client,
        pid,
        "Cut the release",
        ["https://github.com/acme/app/pull/1", "https://github.com/acme/app/pull/2"],
    )
    await finish_with_prs(
        client, pid, "Fix the flaky test", ["https://github.com/acme/app/pull/3"]
    )
    await finish_with_prs(client, pid, "Write the notes", [])
    opened = await client.post(
        f"/v1/projects/{pid}/tickets", json={"title": "Next"}, headers=HEADERS
    )
    assert opened.status_code == 200, opened.text
    await refresh_merged_prs(client, pid)

    for user in (ALICE, BOB, CAROL, ERIN):
        listed = await client.get("/v1/omni-agents", headers=_as(user))
        assert listed.status_code == 200, listed.text
        [entry] = [row for row in listed.json()["data"] if row["id"] == agent["id"]]
        assert entry["owner"] == ALICE
        assert entry["managers"] == [ERIN]
        assert entry["description"] == agent["description"]
        activity = entry["activity"]
        assert (activity["merged_prs"], activity["tasks_done"]) == (3, 3)
        assert activity["summary"] == "3 PRs merged · 3 tasks done this month"

    stranger = (await client.get("/v1/omni-agents", headers=_as(DAVE))).json()["data"]
    assert agent["id"] not in {row["id"] for row in stranger}


@pytest.mark.asyncio
async def test_last_months_work_doesnt_count_this_month(
    client_for: Any,  # noqa: F811
) -> None:
    client = client_for("factory")
    agent = await _shared_agent(client)
    pid = agent["project_id"]
    await finish_with_prs(client, pid, "Cut the release", ["https://github.com/acme/app/pull/9"])
    await refresh_merged_prs(client, pid)
    factory = client._transport.app.state.factory
    project = factory.project(pid, refresh_gate=False)

    now = time.time()
    this_month = agent_activity.agent_activity(factory, project, now=now)
    assert this_month is not None
    assert (this_month["merged_prs"], this_month["tasks_done"]) == (1, 1)
    next_month = agent_activity.agent_activity(factory, project, now=now + 32 * 86_400)
    assert next_month is not None
    assert (next_month["merged_prs"], next_month["tasks_done"]) == (0, 0)
    assert next_month["summary"] == "No activity this month"


@pytest.mark.asyncio
async def test_without_a_merged_pr_snapshot_an_entry_still_counts_done_tasks(
    client_for: Any,  # noqa: F811
) -> None:
    client = client_for("factory")
    agent = await _shared_agent(client)
    await finish_with_prs(client, agent["project_id"], "Write the notes", [])

    listed = (await client.get("/v1/omni-agents", headers=HEADERS)).json()["data"]
    [entry] = [row for row in listed if row["id"] == agent["id"]]
    assert entry["activity"]["merged_prs"] is None
    assert entry["activity"]["tasks_done"] == 1
    assert entry["activity"]["summary"] == "1 task done this month"


@pytest.mark.asyncio
async def test_agent_list_returns_each_agents_owner_managers_and_activity(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        omni_id = await _omni_with_team(client, db_uri)
        front_lead = _session(db_uri, omni_id, ALICE)
        failed, made = await _call(
            client, front_lead, AGENT_CREATE_TOOL_NAME, name="Deploys", description="Ships"
        )
        assert not failed, made
        await finish_with_prs(
            client, made["id"], "Ship it", ["https://github.com/acme/app/pull/4"]
        )
        await refresh_merged_prs(client, made["id"])

        failed, listed = await _call(client, front_lead, AGENT_LIST_TOOL_NAME)
        assert not failed, listed
        [row] = [row for row in listed["data"] if row["id"] == made["id"]]
        assert (row["name"], row["description"], row["owner"]) == ("Deploys", "Ships", ALICE)
        assert row["managers"] == [TEAM_MANAGER]
        assert row["activity"]["merged_prs"] == 1
        assert row["activity"]["tasks_done"] == 1
        assert row["activity"]["summary"] == "1 PR merged · 1 task done this month"
    finally:
        for undo in unregister:
            undo()
