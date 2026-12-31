"""E2E: an automation aimed at an Omni Agent runs as the agent and records what it did.

A real server, a real host daemon and the mock LLM behind them. The agent is an Omni Agent:
a hidden project whose config carries an ``omni_agent`` block, with Factory on so its board
exists. Two automations target it. Each is fired with Run now, so its run starts on the
agent's project and its prompt carries the brief that asks the agent to end with one outcome
line. The quick reply ends with an ``OUTCOME:`` line and only that line is recorded. The
tracked reply ends with a ``TASK:`` line, so the server files a ticket on the agent's board,
labelled with the automation's source and requested by its owner.

Run::

    uv run --no-sync pytest tests/e2e/test_omni_agent_automation_outcomes_e2e.py -v
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from tests._helpers.host import isolated_host
from tests._helpers.live_server import isolated_local_server
from tests._helpers.polling import poll_until
from tests.e2e.conftest import configure_mock_llm, lookup_agent_id, reset_mock_llm, upload_agent

_UNFINISHED = {"pending", "scheduled", "starting", "running", "queued"}
_OMNI_AGENT_BLOCK = {
    "v": 1,
    "description": "Test agent",
    "instructions": "",
    "builtin": None,
    "identity": None,
}
# Far enough off that the schedule never comes due during the test; Run now fires each one.
_NEVER_DUE_RULE = "FREQ=YEARLY;BYMONTH=2;BYMONTHDAY=29;BYHOUR=0;BYMINUTE=0"
_QUICK_REPLY = (
    "Looked it up and answered in the thread.\nOUTCOME: Answered the question in the thread."
)
_TRACKED_REPLY = "Needs a fix.\nTASK: Fix the flaky deploy\nThe deploy fails one run in five."
_BRIEF_MARKER = "<omni-agent-automation>"
_CHECK_REPLY = "Two new items.\nMATCH: INC-1 login question\nMATCH: INC-2 flaky deploy"
_ITEM_MARKER = "this run handles only this one"


def _write_agent(tmp_path: Path) -> Path:
    """A plain openai-agents agent; the mock LLM answers for it."""
    agent_dir = tmp_path / "omni-agent"
    agent_dir.mkdir()
    (agent_dir / "omni-agent.yaml").write_text(
        "name: omni-agent\n"
        "executor:\n"
        "  harness: openai-agents\n"
        "  model: gpt-4o\n"
        "prompt: You are a terse test assistant.\n"
    )
    return agent_dir


def _ok(response: httpx.Response) -> Any:
    assert response.status_code in (200, 201), (response.request.url, response.text)
    return response.json()


def _run_now(client: httpx.Client, task_id: str) -> None:
    """Fire the automation once, as Run now does; the run is recorded in the background."""
    response = client.post(f"/v1/scheduled-tasks/{task_id}/run")
    assert response.status_code == 202, (response.request.url, response.text)


def _runs(client: httpx.Client, task_id: str) -> list[dict[str, Any]]:
    return _ok(client.get(f"/v1/scheduled-tasks/{task_id}/runs", params={"limit": 50}))["runs"]


def _settled_run(
    client: httpx.Client, task_id: str, *, timeout_s: float = 300.0
) -> dict[str, Any]:
    """The automation's run once it has left the unfinished statuses."""
    settled: list[dict[str, Any]] = []

    def done() -> bool:
        settled[:] = [run for run in _runs(client, task_id) if run["status"] not in _UNFINISHED]
        return bool(settled)

    poll_until(done, timeout_s=timeout_s, interval_s=2.0)
    return settled[0]


def _run_row(client: httpx.Client, task_id: str) -> dict[str, Any]:
    rows = _runs(client, task_id)
    assert len(rows) == 1, rows
    return rows[0]


def _items_mentioning(client: httpx.Client, session_id: str, marker: str) -> list[dict[str, Any]]:
    """The session's items that carry *marker*."""
    items = _ok(client.get(f"/v1/sessions/{session_id}/items?limit=200")).get("data", [])
    return [item for item in items if marker in json.dumps(item)]


def _create_automation(
    client: httpx.Client,
    *,
    name: str,
    prompt: str,
    agent_id: str,
    host_id: str,
    workspace: Path,
    omni_agent_id: str,
    session_mode: str = "new",
) -> str:
    created = _ok(
        client.post(
            "/v1/scheduled-tasks",
            json={
                "name": name,
                "prompt": prompt,
                "rrule": _NEVER_DUE_RULE,
                "agent_id": agent_id,
                "host_id": host_id,
                "workspace": str(workspace),
                "session_mode": session_mode,
                "omni_agent_id": omni_agent_id,
                "overlap_mode": "allow",
            },
        )
    )
    assert created["omni_agent_id"] == omni_agent_id, created
    return str(created["id"])


@pytest.mark.timeout(900)
def test_automation_aimed_at_an_omni_agent_runs_as_the_agent_and_records_its_outcome(
    tmp_path: Path, mock_llm_server_url: str
) -> None:
    _with_server_and_host(tmp_path, mock_llm_server_url, _run_against_agent)


@pytest.mark.timeout(900)
def test_a_run_that_continues_its_session_reports_its_outcome_too(
    tmp_path: Path, mock_llm_server_url: str
) -> None:
    _with_server_and_host(tmp_path, mock_llm_server_url, _continue_as_agent)


@pytest.mark.timeout(900)
def test_each_item_a_trigger_check_finds_runs_as_the_agent_on_its_own(
    tmp_path: Path, mock_llm_server_url: str
) -> None:
    _with_server_and_host(tmp_path, mock_llm_server_url, _check_finds_two_items)


@pytest.mark.timeout(900)
def test_a_repeat_of_the_same_incident_adds_to_its_open_task(
    tmp_path: Path, mock_llm_server_url: str
) -> None:
    _with_server_and_host(tmp_path, mock_llm_server_url, _repeat_joins_open_task)


@pytest.mark.timeout(900)
def test_a_problem_reported_again_without_a_thread_adds_to_its_open_task(
    tmp_path: Path, mock_llm_server_url: str
) -> None:
    _with_server_and_host(tmp_path, mock_llm_server_url, _same_title_joins_open_task)


@pytest.mark.timeout(900)
def test_a_fresh_session_run_is_told_what_the_previous_run_reported(
    tmp_path: Path, mock_llm_server_url: str
) -> None:
    _with_server_and_host(tmp_path, mock_llm_server_url, _second_run_hears_the_first)


def _with_server_and_host(
    tmp_path: Path,
    mock_llm_server_url: str,
    body: Callable[[httpx.Client, str, Path, str], None],
) -> None:
    server_root = tmp_path / "server"
    with (
        isolated_local_server(server_root, env={"OMNIGENT_FEATURES": "factory"}) as base_url,
        httpx.Client(base_url=base_url, timeout=60.0, trust_env=False) as http_client,
    ):
        with isolated_host(
            tmp_path / "host",
            base_url,
            env={"OPENAI_BASE_URL": f"{mock_llm_server_url}/v1", "OPENAI_API_KEY": "mock-key"},
            ready=lambda host: host.wait_online(http_client, timeout=90),
        ) as host:
            body(http_client, host.host_id, tmp_path, mock_llm_server_url)


def _continue_as_agent(
    http_client: httpx.Client, host_id: str, tmp_path: Path, mock_llm_url: str
) -> None:
    """A keep-session automation's second run goes into its first run's session.

    That run gets the brief as well, so it can report a task, which the server files.
    """
    agent_id, workspace, omni_agent_id, suffix = _agent_setup(
        http_client, host_id, tmp_path, mock_llm_url
    )
    marker = f"continued-{uuid.uuid4().hex[:10]}"
    task_id = _create_automation(
        http_client,
        name=f"Kept session {suffix}",
        prompt=f"automation run {marker}: anything new on the deploy?",
        agent_id=agent_id,
        host_id=host_id,
        workspace=workspace,
        omni_agent_id=omni_agent_id,
        session_mode="continue",
    )
    configure_mock_llm(
        mock_llm_url, [{"text": _QUICK_REPLY}, {"text": _TRACKED_REPLY}], match=marker
    )

    _run_now(http_client, task_id)
    first = _settled_run(http_client, task_id)
    assert first["status"] == "succeeded", first
    poll_until(lambda: _run_row(http_client, task_id).get("agent_outcome"), timeout_s=90)

    _run_now(http_client, task_id)
    runs: list[dict[str, Any]] = []

    def both_settled() -> bool:
        runs[:] = _runs(http_client, task_id)
        return len(runs) == 2 and all(run["status"] not in _UNFINISHED for run in runs)

    poll_until(both_settled, timeout_s=300, interval_s=2.0)
    second = next(run for run in runs if run["id"] != first["id"])
    assert second["status"] == "succeeded", second
    assert second["conversation_id"] == first["conversation_id"], (first, second)
    # Both prompts in the one session carry the brief.
    prompts = [
        item
        for item in _items_mentioning(http_client, first["conversation_id"], _BRIEF_MARKER)
        if item.get("type") == "message"
        and item.get("role", item.get("data", {}).get("role")) == "user"
    ]
    assert len(prompts) == 2, prompts

    def second_row() -> dict[str, Any]:
        return next(row for row in _runs(http_client, task_id) if row["id"] == second["id"])

    poll_until(lambda: second_row().get("agent_outcome"), timeout_s=90)
    row = second_row()
    assert row["agent_outcome"] == "Made a task: Fix the flaky deploy", row
    assert row["agent_ticket"] is not None and row["agent_ticket"]["project_id"] == omni_agent_id


def _check_finds_two_items(
    http_client: httpx.Client, host_id: str, tmp_path: Path, mock_llm_url: str
) -> None:
    """A trigger check that lists two items gets one more run per item, one after another.

    Each item's run goes into the check's session with a brief naming only its item, and
    records its own outcome: the first a quick line, the second a task on the board.
    """
    agent_id, workspace, omni_agent_id, suffix = _agent_setup(
        http_client, host_id, tmp_path, mock_llm_url
    )
    marker = f"trigger-{uuid.uuid4().hex[:10]}"
    task_id = _create_automation(
        http_client,
        name=f"Incident watch {suffix}",
        prompt=(
            "This automation watches PagerDuty and starts one Omnigent session per new "
            f"item.\nautomation run {marker}: handle new incidents."
        ),
        agent_id=agent_id,
        host_id=host_id,
        workspace=workspace,
        omni_agent_id=omni_agent_id,
        session_mode="continue",
    )
    configure_mock_llm(
        mock_llm_url,
        [{"text": _CHECK_REPLY}, {"text": _QUICK_REPLY}, {"text": _TRACKED_REPLY}],
        match=marker,
    )

    _run_now(http_client, task_id)
    # Each listed item gets a task titled by its own words, even one its run finished.
    expected = {
        "Found 2 items; each runs on its own.",
        "Made a task: INC-1 login question",
        "Made a task: INC-2 flaky deploy",
    }
    runs: list[dict[str, Any]] = []

    def all_recorded() -> bool:
        runs[:] = _runs(http_client, task_id)
        return expected <= {run.get("agent_outcome") for run in runs}

    poll_until(all_recorded, timeout_s=600, interval_s=2.0)
    by_outcome = {run["agent_outcome"]: run for run in runs if run.get("agent_outcome")}
    check = by_outcome["Found 2 items; each runs on its own."]
    first = by_outcome["Made a task: INC-1 login question"]
    second = by_outcome["Made a task: INC-2 flaky deploy"]
    assert len({check["id"], first["id"], second["id"]}) == 3, runs
    assert {first["conversation_id"], second["conversation_id"]} == {check["conversation_id"]}
    assert check["agent_ticket"] is None, runs
    for item_run in (first, second):
        assert item_run["agent_ticket"] is not None, item_run
        assert item_run["agent_ticket"]["project_id"] == omni_agent_id, item_run

    # Each item's prompt names only its own item.
    item_prompts = [
        json.dumps(item)
        for item in _items_mentioning(http_client, check["conversation_id"], _ITEM_MARKER)
        if item.get("type") == "message"
        and item.get("role", item.get("data", {}).get("role")) == "user"
    ]
    assert len(item_prompts) == 2, item_prompts
    assert "INC-1 login question" in item_prompts[0], item_prompts[0]
    assert "INC-2" not in item_prompts[0], item_prompts[0]
    assert "INC-2 flaky deploy" in item_prompts[1], item_prompts[1]
    tickets = _ok(http_client.get(f"/v1/projects/{omni_agent_id}/tickets", params={"limit": 50}))
    assert sorted(ticket["title"] for ticket in tickets["data"]) == [
        "INC-1 login question",
        "INC-2 flaky deploy",
    ], tickets
    # The title the run asked for leads the item task's description.
    tracked = _ok(
        http_client.get(f"/v1/projects/{omni_agent_id}/tickets/{second['agent_ticket']['id']}")
    )
    assert (tracked.get("description") or "").startswith("Fix the flaky deploy"), tracked


def _agent_setup(
    http_client: httpx.Client, host_id: str, tmp_path: Path, mock_llm_url: str
) -> tuple[str, Path, str, str]:
    """Upload the test agent and make an Omni Agent; returns its ids, workspace and a suffix."""
    agent_name = upload_agent(http_client, _write_agent(tmp_path))
    agent_id = lookup_agent_id(http_client, agent_name)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    reset_mock_llm(mock_llm_url)

    suffix = uuid.uuid4().hex[:8]
    project = _ok(
        http_client.post(
            "/v1/projects",
            json={
                "name": f"Omni agent {suffix}",
                "factory_enabled": True,
                "config": {
                    "host_id": host_id,
                    "workspace": str(workspace),
                    "omni_agent": _OMNI_AGENT_BLOCK,
                },
            },
        )
    )
    omni_agent_id = project["id"]
    _ok(http_client.put(f"/v1/projects/{omni_agent_id}/factory", json={"enabled": True}))
    return agent_id, workspace, omni_agent_id, suffix


def _run_against_agent(
    http_client: httpx.Client, host_id: str, tmp_path: Path, mock_llm_url: str
) -> None:
    agent_id, workspace, omni_agent_id, suffix = _agent_setup(
        http_client, host_id, tmp_path, mock_llm_url
    )

    quick_marker = f"quick-{uuid.uuid4().hex[:10]}"
    tracked_marker = f"tracked-{uuid.uuid4().hex[:10]}"
    quick_name = f"Quick check {suffix}"
    tracked_name = f"Deploy check {suffix}"
    quick_task = _create_automation(
        http_client,
        name=quick_name,
        prompt=f"automation run {quick_marker}: did the login question get answered?",
        agent_id=agent_id,
        host_id=host_id,
        workspace=workspace,
        omni_agent_id=omni_agent_id,
    )
    tracked_task = _create_automation(
        http_client,
        name=tracked_name,
        prompt=f"automation run {tracked_marker}: is the deploy still flaky?",
        agent_id=agent_id,
        host_id=host_id,
        workspace=workspace,
        omni_agent_id=omni_agent_id,
    )
    configure_mock_llm(mock_llm_url, [{"text": _QUICK_REPLY}], match=quick_marker)
    configure_mock_llm(mock_llm_url, [{"text": _TRACKED_REPLY}], match=tracked_marker)

    # A quick run records its line and files nothing.
    _run_now(http_client, quick_task)
    quick_run = _settled_run(http_client, quick_task)
    assert quick_run["status"] == "succeeded", quick_run
    _assert_run_ran_as_agent(http_client, quick_run, omni_agent_id, quick_marker)
    poll_until(lambda: _run_row(http_client, quick_task).get("agent_outcome"), timeout_s=90)
    quick_row = _run_row(http_client, quick_task)
    assert quick_row["agent_outcome"] == "Answered the question in the thread. No task", quick_row
    assert quick_row["agent_ticket"] is None, quick_row
    assert (
        _ok(http_client.get(f"/v1/projects/{omni_agent_id}/tickets", params={"limit": 50}))["data"]
        == []
    ), "a quick run filed a ticket on the agent's board"

    # A tracked run files its task on the agent's board.
    _run_now(http_client, tracked_task)
    tracked_run = _settled_run(http_client, tracked_task)
    assert tracked_run["status"] == "succeeded", tracked_run
    _assert_run_ran_as_agent(http_client, tracked_run, omni_agent_id, tracked_marker)
    poll_until(lambda: _run_row(http_client, tracked_task).get("agent_outcome"), timeout_s=90)
    tracked_row = _run_row(http_client, tracked_task)
    assert tracked_row["agent_outcome"] == "Made a task: Fix the flaky deploy", tracked_row
    ticket_link = tracked_row["agent_ticket"]
    assert ticket_link is not None, tracked_row
    assert ticket_link["project_id"] == omni_agent_id, ticket_link
    assert ticket_link["title"] == "Fix the flaky deploy", ticket_link

    tickets = _ok(http_client.get(f"/v1/projects/{omni_agent_id}/tickets", params={"limit": 50}))
    assert [ticket["id"] for ticket in tickets["data"]] == [ticket_link["id"]], tickets
    ticket = _ok(http_client.get(f"/v1/projects/{omni_agent_id}/tickets/{ticket_link['id']}"))
    labels = {(label["key"], label["value"]) for label in ticket["labels"]}
    assert ("source", f"via Schedule · {tracked_name}") in labels, ticket["labels"]
    owner = _ok(http_client.get(f"/v1/scheduled-tasks/{tracked_task}"))["owner_user_id"]
    assert ticket["requested_by"] == owner, (ticket["requested_by"], owner)


def _assert_run_ran_as_agent(
    client: httpx.Client, run: dict[str, Any], omni_agent_id: str, marker: str
) -> None:
    """The run's session sits on the agent's project and was sent the automation's brief."""
    session_id = run["conversation_id"]
    assert session_id is not None, run
    session = _ok(client.get(f"/v1/sessions/{session_id}"))
    assert session["project_id"] == omni_agent_id, session
    assert _items_mentioning(client, session_id, marker), "the automation's prompt never arrived"
    brief_items = _items_mentioning(client, session_id, _BRIEF_MARKER)
    assert brief_items, "the run's prompt carries no outcome brief"
    assert "OUTCOME:" in json.dumps(brief_items[0]), brief_items[0]


def _repeat_joins_open_task(
    http_client: httpx.Client, host_id: str, tmp_path: Path, mock_llm_url: str
) -> None:
    """The same incident firing twice makes one task with two entries; once that task
    closes, a third firing makes a new task."""
    agent_id, workspace, omni_agent_id, suffix = _agent_setup(
        http_client, host_id, tmp_path, mock_llm_url
    )
    marker = f"repeat-{uuid.uuid4().hex[:10]}"
    task_id = _create_automation(
        http_client,
        name=f"Incident triage {suffix}",
        prompt=f"automation run {marker}: triage the incident.",
        agent_id=agent_id,
        host_id=host_id,
        workspace=workspace,
        omni_agent_id=omni_agent_id,
    )
    configure_mock_llm(
        mock_llm_url,
        [
            {"text": "Login is down.\nTHREAD: INC-42\nTASK: Fix login\nUsers can't sign in."},
            {"text": "Firing again.\nTHREAD: INC-42\nOUTCOME: The alert fired again"},
            {"text": "Back again.\nTHREAD: INC-42\nTASK: Login down again\nSame cause."},
        ],
        match=marker,
    )

    def fire(count: int) -> dict[str, Any]:
        """Run the automation once more; returns its run row once its outcome is recorded."""
        _run_now(http_client, task_id)
        rows: list[dict[str, Any]] = []

        def recorded() -> bool:
            rows[:] = _runs(http_client, task_id)
            return len(rows) == count and all(row.get("agent_outcome") for row in rows)

        poll_until(recorded, timeout_s=300, interval_s=2.0)
        return rows[0]  # newest first

    def board() -> list[dict[str, Any]]:
        return _ok(http_client.get(f"/v1/projects/{omni_agent_id}/tickets", params={"limit": 50}))[
            "data"
        ]

    first = fire(1)
    assert first["agent_outcome"] == "Made a task: Fix login", first
    ticket_id = first["agent_ticket"]["id"]
    assert first["agent_ticket"]["added"] is False

    second = fire(2)
    assert second["agent_outcome"] == "Added to Fix login", second
    assert second["agent_ticket"]["id"] == ticket_id
    assert second["agent_ticket"]["added"] is True
    assert [ticket["id"] for ticket in board()] == [ticket_id]
    events = _ok(http_client.get(f"/v1/projects/{omni_agent_id}/tickets/{ticket_id}/events"))
    comments = [event for event in events["data"] if event["kind"] == "comment"]
    assert [comment["payload"]["text"] for comment in comments] == [
        "It came up again: The alert fired again."
    ], events

    stages = _ok(http_client.get(f"/v1/projects/{omni_agent_id}/factory"))["stages"]
    stage_list = stages["stages"] if isinstance(stages, dict) else stages
    done = next(stage["id"] for stage in stage_list if stage.get("is_complete"))
    _ok(
        http_client.patch(
            f"/v1/projects/{omni_agent_id}/tickets/{ticket_id}", json={"stage_id": done}
        )
    )

    third = fire(3)
    assert third["agent_outcome"] == "Made a task: Login down again", third
    assert third["agent_ticket"]["id"] != ticket_id
    assert third["agent_ticket"]["added"] is False
    assert len(board()) == 2


def _same_title_joins_open_task(
    http_client: httpx.Client, host_id: str, tmp_path: Path, mock_llm_url: str
) -> None:
    """A watch that keeps reporting it can't sign in, with no incident to name, makes one
    task; each later run adds to it."""
    agent_id, workspace, omni_agent_id, suffix = _agent_setup(
        http_client, host_id, tmp_path, mock_llm_url
    )
    marker = f"setup-{uuid.uuid4().hex[:10]}"
    task_id = _create_automation(
        http_client,
        name=f"Incident watch {suffix}",
        prompt=f"automation run {marker}: check for new incidents.",
        agent_id=agent_id,
        host_id=host_id,
        workspace=workspace,
        omni_agent_id=omni_agent_id,
    )
    reply = "TASK: Connect PagerDuty\nNo PagerDuty tools in this session."
    configure_mock_llm(mock_llm_url, [{"text": reply}] * 3, match=marker)

    rows: list[dict[str, Any]] = []

    def recorded(count: int) -> bool:
        rows[:] = _runs(http_client, task_id)
        return len(rows) == count and all(row.get("agent_outcome") for row in rows)

    for count in (1, 2, 3):
        _run_now(http_client, task_id)
        poll_until(lambda count=count: recorded(count), timeout_s=300, interval_s=2.0)
    first, *repeats = reversed(rows)  # oldest first
    assert first["agent_outcome"] == "Made a task: Connect PagerDuty", first
    ticket_id = first["agent_ticket"]["id"]
    for repeat in repeats:
        assert repeat["agent_outcome"] == "Added to Connect PagerDuty", repeat
        assert repeat["agent_ticket"]["id"] == ticket_id, repeat
    tickets = _ok(http_client.get(f"/v1/projects/{omni_agent_id}/tickets", params={"limit": 50}))
    assert [ticket["id"] for ticket in tickets["data"]] == [ticket_id], tickets


def _second_run_hears_the_first(
    http_client: httpx.Client, host_id: str, tmp_path: Path, mock_llm_url: str
) -> None:
    """Each run of a new-session watch starts with no history, so the server's brief carries
    the previous run's report. The second run over an unchanged source then knows what was
    already reported instead of re-listing it as new. The report is read from the run
    records when the run fires, so a restart in between doesn't lose it.
    """
    agent_id, workspace, omni_agent_id, suffix = _agent_setup(
        http_client, host_id, tmp_path, mock_llm_url
    )
    marker = f"watch-{uuid.uuid4().hex[:10]}"
    task_id = _create_automation(
        http_client,
        name=f"Chat watch {suffix}",
        prompt=f"automation run {marker}: what needs the owner since the previous run?",
        agent_id=agent_id,
        host_id=host_id,
        workspace=workspace,
        omni_agent_id=omni_agent_id,
    )
    first_reply = (
        "Two items need you: the review on PR 12, and the question in the deploy thread.\n"
        "OUTCOME: Listed 2 asks for the owner."
    )
    configure_mock_llm(
        mock_llm_url,
        [
            {"text": first_reply},
            {"text": "Nothing new.\nOUTCOME: Nothing new since the last run."},
        ],
        match=marker,
    )

    _run_now(http_client, task_id)
    first = _settled_run(http_client, task_id)
    assert first["status"] == "succeeded", first
    first_prompt = _items_mentioning(http_client, first["conversation_id"], _BRIEF_MARKER)
    assert first_prompt and "this automation's first run" in json.dumps(first_prompt[0])

    _run_now(http_client, task_id)
    runs: list[dict[str, Any]] = []

    def both_settled() -> bool:
        runs[:] = _runs(http_client, task_id)
        return len(runs) == 2 and all(run["status"] not in _UNFINISHED for run in runs)

    poll_until(both_settled, timeout_s=300, interval_s=2.0)
    second = next(run for run in runs if run["id"] != first["id"])
    assert second["conversation_id"] != first["conversation_id"], second
    prompt = _items_mentioning(http_client, second["conversation_id"], _BRIEF_MARKER)
    assert prompt, second
    text = json.dumps(prompt[0])
    assert "previous run started" in text, text
    assert "the review on PR 12" in text, text
    assert "don't report it again as new" in text, text
