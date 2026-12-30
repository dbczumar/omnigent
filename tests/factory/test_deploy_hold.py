"""An agent's Done waits until the app runs a build that includes the task's merge."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from starlette.requests import Request

from omnigent.factory import deploy_hold, tickets
from omnigent.factory.assignees import Roles
from omnigent.factory.stall import WAITING_LABEL, check_wait_value, wait_deploy
from omnigent.factory.tickets import event_view
from omnigent.factory.tools import FactoryTools
from tests.factory import test_board_scan
from tests.factory.test_board_scan import _owner_account, _ticket, _worker

scan_board = test_board_scan.scan_board
github = test_board_scan.github

PR = "https://github.com/dbczumar/omnigent/pull/781"
#: The build the app ran before the merge, the merge, and a commit on another line.
RUNNING = "0a1b2c3d4e" + "0" * 30
MERGE = "9f8e7d6c5b" + "1" * 30
ELSEWHERE = "5555555555" + "2" * 30


class _GitHub:
    """The pull request's read and compares on the branch it merged into, oldest first."""

    def __init__(self) -> None:
        self.history = [RUNNING, MERGE]

    def _place(self, commit: str) -> int | None:
        return next((at for at, sha in enumerate(self.history) if sha.startswith(commit)), None)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        parts = request.url.path.strip("/").split("/")
        if parts[3] == "pulls":
            return httpx.Response(
                200,
                json={
                    "state": "closed",
                    "merged_at": "2026-12-30T11:50:00Z",
                    "merge_commit_sha": MERGE,
                    "head": {"sha": "3" * 40},
                    "base": {"repo": {"private": False}},
                },
            )
        assert parts[3] == "compare"
        base, head = parts[4].split("...")
        since, now = self._place(base), self._place(head)
        if since is None:
            return httpx.Response(404, json={"message": "Not Found"})
        if now is None:
            return httpx.Response(200, json={"status": "diverged"})
        status = "ahead" if now > since else "behind" if now < since else "identical"
        return httpx.Response(200, json={"status": status})


def _labels(board, project, ticket) -> dict[str, str]:
    stored = board.factory.tickets.get_ticket(project.id, ticket["id"])
    assert stored is not None
    return {label["key"]: label.get("value", "") for label in stored.labels}


def _stage(board, project, ticket) -> str:
    stored = board.factory.tickets.get_ticket(project.id, ticket["id"])
    assert stored is not None
    return stored.stage_id


@pytest.mark.parametrize(
    ("value", "shown"),
    [
        ("on a deployed check of dbczumar/omnigent@9f8e7d6c5b11 (#781)", "#781"),
        # A wait stored before it named its pull request reads by its short commit.
        ("on a deployed check of dbczumar/omnigent@9f8e7d6c5b11", "9f8e7d6c5b11"),
    ],
)
def test_a_deploy_wait_is_stored(value: str, shown: str) -> None:
    assert check_wait_value(value) == value
    wait = wait_deploy(value)
    assert wait is not None and wait.value == value
    assert wait.merge == "dbczumar/omnigent@9f8e7d6c5b11"
    assert wait.shown == shown


@pytest.mark.asyncio
async def test_done_is_held_until_the_deploy_with_the_merge_is_live(
    scan_board, github, monkeypatch: pytest.MonkeyPatch
) -> None:
    board, clock = scan_board
    project = board.project()
    role = board.role(project, "Engineer")
    ticket = _ticket(board, project, role)
    worker_session = board.conversations.get_conversation(role.active_session_id)
    assert worker_session is not None
    tickets.update_ticket(
        board.factory,
        board.agent(project, role.active_session_id),
        ticket["id"],
        stage_id="in_progress",
        outputs=[{"type": "pull_request", "url": PR}],
    )
    fake = _GitHub()
    transport = httpx.MockTransport(fake)
    running = [RUNNING]
    monkeypatch.setattr(deploy_hold, "running_build_commit", lambda: running[0])
    monkeypatch.setattr(test_board_scan.board_scan, "running_build_commit", lambda: running[0])
    app = SimpleNamespace(state=SimpleNamespace(factory_github_transport=transport))
    request = Request({"type": "http", "app": app, "headers": []})
    tools = FactoryTools(board.factory)

    async def done() -> dict[str, Any]:
        called = await tools.call(
            worker_session,
            "ticket_update",
            {"ticket_id": ticket["id"], "stage_id": "done", "comment": "Checked on a local copy."},
            None,
            request=request,
        )
        assert not called["isError"], called
        return json.loads(called["result"]["output"])

    # Merged, but the app still runs the build from before the merge: Done is held.
    held = await done()
    assert "waiting on a deployed check" in held["held"]
    # The agent checks the commit itself, so its note names the merge, not the PR.
    assert f"dbczumar/omnigent@{MERGE[:12]}" in held["held"]
    assert _stage(board, project, ticket) == "in_progress"
    wait = f"on a deployed check of dbczumar/omnigent@{MERGE[:12]} (#781)"
    assert _labels(board, project, ticket)[WAITING_LABEL] == wait

    # A board scan on that build keeps the wait, and a second try at Done is held again.
    scanner = _worker(board, clock)
    scanner._board_scan._github_transport = transport
    scanner._board_scan._github_credential = _owner_account
    clock.now += 61
    await scanner._board_scan.maybe_scan(leased=False)
    assert _labels(board, project, ticket)[WAITING_LABEL] == wait
    assert "held" in await done()
    assert _stage(board, project, ticket) == "in_progress"

    # The deploy with the merge goes live: the scan ends the wait, and Done goes through.
    running[0] = MERGE
    scanner = _worker(board, clock)
    scanner._board_scan._github_transport = transport
    scanner._board_scan._github_credential = _owner_account
    clock.now += 61
    await scanner._board_scan.maybe_scan(leased=False)
    assert WAITING_LABEL not in _labels(board, project, ticket)
    events = board.factory.tickets.list_events(project.id, ticket["id"]).items
    cleared = next(
        event
        for event in events
        if event.payload.get("text") == "No longer waiting: the deploy with #781 is live"
    )
    # The board ended the wait: it carries the owner's user id, but isn't shown as theirs.
    assert event_view(cleared, Roles())["system"] is True
    moved = await done()
    assert "held" not in moved
    assert _stage(board, project, ticket) == "done"


@pytest.mark.asyncio
async def test_a_merge_the_app_isnt_built_from_never_holds_done(
    scan_board, github, monkeypatch: pytest.MonkeyPatch
) -> None:
    board, _clock = scan_board
    project = board.project()
    role = board.role(project, "Engineer")
    ticket = _ticket(board, project, role)
    worker_session = board.conversations.get_conversation(role.active_session_id)
    assert worker_session is not None
    monkeypatch.setattr(deploy_hold, "running_build_commit", lambda: ELSEWHERE)
    app = SimpleNamespace(
        state=SimpleNamespace(factory_github_transport=httpx.MockTransport(_GitHub()))
    )
    request = Request({"type": "http", "app": app, "headers": []})
    called = await FactoryTools(board.factory).call(
        worker_session,
        "ticket_update",
        {
            "ticket_id": ticket["id"],
            "stage_id": "done",
            "outputs": [{"type": "pull_request", "url": PR}],
        },
        None,
        request=request,
    )
    assert not called["isError"], called
    assert "held" not in json.loads(called["result"]["output"])
    assert _stage(board, project, ticket) == "done"


@pytest.mark.asyncio
async def test_a_done_that_sets_its_own_wait_keeps_it(
    scan_board, github, monkeypatch: pytest.MonkeyPatch
) -> None:
    board, _clock = scan_board
    project = board.project()
    role = board.role(project, "Engineer")
    ticket = _ticket(board, project, role)
    worker_session = board.conversations.get_conversation(role.active_session_id)
    assert worker_session is not None
    stale = f"on a deployed check of dbczumar/omnigent@{MERGE[:12]}"
    tickets.update_ticket(
        board.factory,
        board.agent(project, role.active_session_id),
        ticket["id"],
        add_labels=[{"key": WAITING_LABEL, "value": stale}],
    )
    monkeypatch.setattr(deploy_hold, "running_build_commit", lambda: ELSEWHERE)
    app = SimpleNamespace(
        state=SimpleNamespace(factory_github_transport=httpx.MockTransport(_GitHub()))
    )
    request = Request({"type": "http", "app": app, "headers": []})
    own = f"on a deployed check of dbczumar/omnigent@{ELSEWHERE[:12]}"
    called = await FactoryTools(board.factory).call(
        worker_session,
        "ticket_update",
        {
            "ticket_id": ticket["id"],
            "stage_id": "done",
            "add_labels": [{"key": WAITING_LABEL, "value": own}],
        },
        None,
        request=request,
    )
    assert not called["isError"], called
    assert _stage(board, project, ticket) == "done"
    assert _labels(board, project, ticket)[WAITING_LABEL] == own


@pytest.mark.asyncio
async def test_a_deploy_wait_without_its_pull_request_clears_by_its_commit(
    scan_board, github, monkeypatch: pytest.MonkeyPatch
) -> None:
    board, clock = scan_board
    project = board.project()
    role = board.role(project, "Engineer")
    ticket = _ticket(board, project, role)
    tickets.update_ticket(
        board.factory,
        board.agent(project, role.active_session_id),
        ticket["id"],
        add_labels=[
            {
                "key": WAITING_LABEL,
                "value": f"on a deployed check of dbczumar/omnigent@{MERGE[:12]}",
            }
        ],
    )
    monkeypatch.setattr(test_board_scan.board_scan, "running_build_commit", lambda: MERGE)
    scanner = _worker(board, clock)
    scanner._board_scan._github_transport = httpx.MockTransport(_GitHub())
    scanner._board_scan._github_credential = _owner_account
    clock.now += 61
    await scanner._board_scan.maybe_scan(leased=False)
    assert WAITING_LABEL not in _labels(board, project, ticket)
    texts = [
        str(event.payload.get("text"))
        for event in board.factory.tickets.list_events(project.id, ticket["id"]).items
    ]
    assert f"No longer waiting: the deploy with {MERGE[:12]} is live" in texts


def _summary(board, project, ticket) -> str:
    stored = board.factory.tickets.get_ticket(project.id, ticket["id"])
    assert stored is not None
    return stored.latest_update


EARLIER = (
    "Shipped the retry fix and checked it on the deployed app on desktop. Payments that "
    "failed on a timeout now retry once; the receipts page change still needs a look."
)
CLOSING = (
    "Shipped the retry fix and checked it on the deployed app on desktop and on a phone. "
    "Payments that failed on a timeout now retry once, and the receipts page lists them."
)


@pytest.mark.asyncio
async def test_a_held_or_refused_done_keeps_the_summary_and_names_the_stage(
    scan_board, github, monkeypatch: pytest.MonkeyPatch
) -> None:
    board, _clock = scan_board
    project = board.project()
    role = board.role(project, "Engineer")
    ticket = _ticket(board, project, role)
    worker_session = board.conversations.get_conversation(role.active_session_id)
    assert worker_session is not None
    tickets.update_ticket(
        board.factory,
        board.agent(project, role.active_session_id),
        ticket["id"],
        stage_id="in_progress",
        outputs=[{"type": "pull_request", "url": PR}],
    )
    tickets.comment_on_ticket(
        board.factory,
        board.agent(project, role.active_session_id),
        ticket["id"],
        text="Working on the retry fix.",
        audience="human",
    )
    before = _summary(board, project, ticket)
    assert before == "Working on the retry fix."
    in_progress = deploy_hold.stage_name(project, "in_progress")
    transport = httpx.MockTransport(_GitHub())
    running = [RUNNING]
    monkeypatch.setattr(deploy_hold, "running_build_commit", lambda: running[0])
    monkeypatch.setattr(test_board_scan.board_scan, "running_build_commit", lambda: running[0])
    app = SimpleNamespace(state=SimpleNamespace(factory_github_transport=transport))
    request = Request({"type": "http", "app": app, "headers": []})
    tools = FactoryTools(board.factory)

    async def done(comment: str | None) -> dict[str, Any]:
        closing = {"comment": comment, "final": True} if comment is not None else {}
        return await tools.call(
            worker_session,
            "ticket_update",
            {"ticket_id": ticket["id"], "stage_id": "done", **closing},
            None,
            request=request,
        )

    # Held twice: each closing note waits in the activity for agents, and the summary stays.
    for closing in (EARLIER, CLOSING):
        called = await done(closing)
        assert not called["isError"], called
        held = json.loads(called["result"]["output"])["held"]
        assert f"still in {in_progress}" in held
        assert "kept in its activity" in held
        assert _stage(board, project, ticket) == "in_progress"
        assert _summary(board, project, ticket) == before
        kept = [
            event.payload
            for event in board.factory.tickets.list_events(project.id, ticket["id"]).items
            if event.kind == "comment" and str(event.payload.get("text")).endswith(closing)
        ]
        assert [(payload["audience"], payload.get("final")) for payload in kept] == [
            ("agents", None)
        ]
    # A later note for agents, with a label edit, isn't the one a held move kept.
    tickets.update_ticket(
        board.factory,
        board.agent(project, role.active_session_id),
        ticket["id"],
        add_labels=[{"key": "area", "value": "payments"}],
        comment=(
            "Rebased on the new head and reran the checks, all green. Nothing else changed in "
            "the retry fix; this is a progress note for the other agents, not a closing one."
        ),
        audience="agents",
    )
    before = _summary(board, project, ticket)

    # Refused: a closing note too short for a final update changes nothing, and says so.
    running[0] = MERGE
    called = await done("Done.")
    assert called["isError"]
    refused = str(called["result"]["output"])
    assert f"Not moved: the ticket is still in {in_progress}." in refused
    assert _stage(board, project, ticket) == "in_progress"
    assert _summary(board, project, ticket) == before

    # The move that goes through, with no note of its own, posts the kept one as its final.
    called = await done(None)
    assert not called["isError"], called
    assert "held" not in json.loads(called["result"]["output"])
    assert _stage(board, project, ticket) == "done"
    assert CLOSING.startswith(_summary(board, project, ticket))
    finals = [
        event.payload["text"]
        for event in board.factory.tickets.list_events(project.id, ticket["id"]).items
        if event.kind == "comment" and event.payload.get("final") is True
    ]
    assert finals == [CLOSING]
