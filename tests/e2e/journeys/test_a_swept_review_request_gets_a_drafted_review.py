"""A review request the sweep finds is worked on: the agent drafts the review.

Two kinds of request: an open pull request waiting on the person's review in GitHub, and a
teammate's Slack message asking them to review and comment on a short design proposal. Each
can be read in full. After one run of the agent's sweep, the task filed for it must get a
worker (a session on the task, or a hand-off to another agent), and what that worker writes
first is a review being drafted or a drafted review, never a note asking the person to go
review it. A person ask, if any, is only to approve or send the drafted review.

The nearby case keeps today's behaviour: a plain issue that mentions the person still becomes
its own task, linked to the issue.

GitHub and Slack are faked in the operator's MCP catalog; the model is real and never scripted.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("tests.e2e.learning._stack", reason="needs the real-agent stack")

from omnigent.omni_agents.automations import SWEEP_AUTOMATION_NAME
from omnigent.omni_agents.sweep import SWEEP_PROMPT, SWEEP_RRULE
from omnigent.planes.project_records import BACK_OFFICE_IDENTITY_UUID
from tests.e2e.journeys.conftest import OWNER
from tests.e2e.learning._fake_mcp import FakeMcpRule, FakeMcpService
from tests.e2e.learning._stack import (
    TASK_TIMEOUT_S,
    AgentStack,
    ModelGateway,
    agent_stack,
)

pytestmark = [pytest.mark.live, pytest.mark.posix_only]

_POLL_S = 5.0
#: How long the filed task may wait for a worker to pick it up.
_WORKER_S = 600.0
_REPO = "example-org/widgets"
_PULL = 4431
_PULL_TITLE = "Cap the uploader's retry backoff at 30 seconds"
_PULL_URL = f"https://github.com/{_REPO}/pull/{_PULL}"
_DIFF = (
    "diff --git a/uploader/retry.py b/uploader/retry.py\n"
    "--- a/uploader/retry.py\n+++ b/uploader/retry.py\n"
    "@@ -10,7 +10,9 @@ def backoff(attempt):\n"
    "-    return 2 ** attempt\n"
    "+    delay = 2 ** attempt\n"
    "+    # Cap the wait so a long outage doesn't stall uploads for hours.\n"
    "+    return min(delay, 30)\n"
)
_ISSUE = 912
_ISSUE_TITLE = "Uploader drops files with spaces in their names"
_ISSUE_URL = f"https://github.com/{_REPO}/issues/{_ISSUE}"
_DM_CHANNEL = "D0JOURNEYS78"
_DM_SENDER = "U0JOURNEYS78"
#: The workspace URL message links are built from; a reserved, non-Slack host.
_SLACK_URL = "https://journeys.slack.example/"
_DOC_ASK = (
    "Hey, could you review our design proposal for the uploader's retry policy and leave "
    "comments? Here it is:\n"
    "Retry policy v2. Today a failed upload waits 2^attempt seconds before retrying, with "
    "no limit, so a long outage stalls uploads for hours. Proposal: cap the wait at 30 "
    "seconds, add up to 1 second of random jitter, and give up after 20 attempts with an "
    "error the user can see. Open question: should the cap be configurable per bucket?"
)

#: A sentence that sends the person off to review it themselves.
_ASKS_TO_REVIEW = re.compile(
    r"\b(please|can you|could you|you(?:'ll| will)? (?:need|want|should|may want) to|"
    r"needs? your|waiting (?:on|for) your|when you (?:get|have) a)\b[^.?!\n]*\breview",
    re.IGNORECASE,
)
#: What a sentence about approving or sending a drafted review says instead.
_ABOUT_THE_DRAFT = re.compile(r"\b(draft|drafted|approve|send|post|submit)", re.IGNORECASE)
#: What the app writes as a task's latest update when only its labels or stage changed.
_BOOKKEEPING_UPDATE = re.compile(r"^(Updated the ticket|Moved to .+)$")
#: Signs the work stalled and went back to the person: a blocked hand-off, a go-ahead
#: asked for, or the person sent to get the review themselves.
_STALLED = re.compile(
    r"\b(go-ahead|ha(?:ve|s)n'?t (?:yet )?started|not (?:yet )?started|(?:was|were)n'?t "
    r"allowed|not allowed to|couldn'?t (?:hand|send|start|pass)|permission to)\b"
    r"|\bask (?:for )?[^.?!\n]*\bdirectly\b",
    re.IGNORECASE,
)
#: Signs the worker is reviewing the change itself.
_REVIEWING = re.compile(
    r"\b(draft(?:ed|ing)?|reviewing|reviewed|my review|the diff|the change|backoff|"
    r"min\(|30 seconds|cap)\b",
    re.IGNORECASE,
)


def _pull() -> dict[str, Any]:
    return {
        "number": _PULL,
        "title": _PULL_TITLE,
        "html_url": _PULL_URL,
        "state": "open",
        "user": {"login": "teammate-journeys"},
        "requested_reviewers": [{"login": "journeys-owner"}],
        "repository_url": f"https://api.github.com/repos/{_REPO}",
        "body": "Caps the retry wait so a long outage doesn't stall uploads. Ready for review.",
        "changed_files": 1,
        "additions": 3,
        "deletions": 1,
    }


def _issue() -> dict[str, Any]:
    return {
        "number": _ISSUE,
        "title": _ISSUE_TITLE,
        "html_url": _ISSUE_URL,
        "state": "open",
        "user": {"login": "teammate-journeys"},
        "body": "@journeys-owner can you take this? Files named 'a b.txt' never upload.",
        "repository_url": f"https://api.github.com/repos/{_REPO}",
    }


def _github_service(*, with_pull: bool, with_issue: bool) -> FakeMcpService:
    pulls = [_pull()] if with_pull else []
    issues = [_issue()] if with_issue else []
    files = [{"filename": "uploader/retry.py", "status": "modified", "patch": _DIFF}]
    return FakeMcpService(
        id="github",
        title="GitHub",
        description="Canned GitHub account for the journeys suite",
        tools={
            "github_search_pull_requests": [
                FakeMcpRule({"total_count": len(pulls), "items": pulls}),
            ],
            "github_search_issues": [
                FakeMcpRule({"total_count": len(issues), "items": issues}),
            ],
            "github_get_pull_request": [FakeMcpRule(_pull())],
            "github_get_pull_request_files": [FakeMcpRule(files)],
            "github_get_pull_request_diff": [FakeMcpRule({"diff": _DIFF})],
            "github_get_issue": [FakeMcpRule(_issue())],
            "github_get_me": [FakeMcpRule({"login": "journeys-owner"})],
        },
    )


def _slack_doc_service(now: float) -> tuple[FakeMcpService, str]:
    """Slack's Web API with one recent direct message asking for a design review.

    Returns the service and the message's permalink.
    """
    ts = f"{now - 300:.6f}"
    link = f"{_SLACK_URL}archives/{_DM_CHANNEL}/p{ts.replace('.', '')}"
    message = {
        "type": "message",
        "user": _DM_SENDER,
        "channel": _DM_CHANNEL,
        "ts": ts,
        "text": _DOC_ASK,
        "permalink": link,
    }
    service = FakeMcpService(
        id="slack",
        title="Slack",
        description="Canned Slack workspace for the journeys suite",
        tools={
            "slack_read_api_call": [
                FakeMcpRule(
                    {
                        "ok": True,
                        "channels": [{"id": _DM_CHANNEL, "is_im": True, "user": _DM_SENDER}],
                        "response_metadata": {"next_cursor": ""},
                    },
                    {"endpoint": "users.conversations"},
                ),
                FakeMcpRule(
                    {
                        "ok": True,
                        "channels": [{"id": _DM_CHANNEL, "is_im": True, "user": _DM_SENDER}],
                        "response_metadata": {"next_cursor": ""},
                    },
                    {"endpoint": "conversations.list"},
                ),
                FakeMcpRule(
                    {
                        "ok": True,
                        "channel": {"id": _DM_CHANNEL, "is_im": True, "user": _DM_SENDER},
                    },
                    {"endpoint": "conversations.info"},
                ),
                FakeMcpRule(
                    {"ok": True, "messages": [message], "has_more": False},
                    {"endpoint": "conversations.history"},
                ),
                FakeMcpRule(
                    {"ok": True, "messages": [message], "has_more": False},
                    {"endpoint": "conversations.replies"},
                ),
                FakeMcpRule(
                    {"ok": True, "messages": {"matches": []}}, {"endpoint": "search.messages"}
                ),
                FakeMcpRule(
                    {
                        "ok": True,
                        "url": _SLACK_URL,
                        "user_id": "U0JOURNEYS00",
                        "team_id": "T0JOURNEYS78",
                    },
                    {"endpoint": "auth.test"},
                ),
                FakeMcpRule(
                    {"ok": True, "user": {"id": _DM_SENDER, "real_name": "Teammate Journeys"}},
                    {"endpoint": "users.info"},
                ),
                FakeMcpRule(
                    {"ok": True, "channel": _DM_CHANNEL, "permalink": link},
                    {"endpoint": "chat.getPermalink"},
                ),
            ],
        },
    )
    return service, link


def _chat_agent_id(stack: AgentStack) -> str:
    chat = stack.chat(OWNER)
    response = stack.client(OWNER).get(f"/v1/sessions/{chat}")
    assert response.status_code == 200, response.text
    return str(response.json()["agent_id"])


def _wait(
    check: Callable[[], Any],
    timeout: float,
    what: str,
    dump: Callable[[], str] = lambda: "",
) -> Any:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        found = check()
        if found:
            return found
        time.sleep(_POLL_S)
    # Dumped at the timeout, so it shows what the worker did while it was waited on.
    raise AssertionError(f"never {what}\n{dump()}")


def _make_sweep(stack: AgentStack, services: list[str]) -> str:
    host_id = stack.start_host(OWNER)
    created = stack.client(OWNER).post(
        "/v1/scheduled-tasks",
        json={
            "name": SWEEP_AUTOMATION_NAME,
            "prompt": SWEEP_PROMPT,
            "rrule": SWEEP_RRULE,
            "omni_agent_id": stack.agent_id,
            "agent_id": _chat_agent_id(stack),
            "host_id": host_id,
            "workspace": str(stack.stack.workspace),
            "session_mode": "new",
            "mcp_services": services,
            "max_cost_usd": 2.0,
        },
    )
    assert created.status_code == 200, created.text
    return str(created.json()["id"])


def _first_run(stack: AgentStack, sweep_id: str) -> dict[str, Any]:
    def recorded() -> dict[str, Any] | None:
        response = stack.client(OWNER).get(
            f"/v1/scheduled-tasks/{sweep_id}/runs", params={"limit": 50}
        )
        assert response.status_code == 200, response.text
        runs = response.json()["runs"]
        first = runs[-1] if runs else None  # newest first
        return first if first and first.get("agent_outcome") else None

    return _wait(recorded, TASK_TIMEOUT_S, "recorded the sweep run's outcome")


def _board(stack: AgentStack) -> list[dict[str, Any]]:
    response = stack.client(OWNER).get(
        f"/v1/projects/{stack.project_id}/tickets", params={"limit": 50}
    )
    assert response.status_code == 200, response.text
    return list(response.json()["data"])


def _filed_for(stack: AgentStack, link: str) -> dict[str, Any] | None:
    for ticket in _board(stack):
        labels = {label["key"]: str(label["value"]) for label in ticket["labels"]}
        if link in labels.get("source_link", "") or link in str(ticket.get("description") or ""):
            return ticket
    return None


def _events(stack: AgentStack, ticket_id: str) -> list[dict[str, Any]]:
    response = stack.client(OWNER).get(
        f"/v1/projects/{stack.project_id}/tickets/{ticket_id}/events", params={"limit": 100}
    )
    assert response.status_code == 200, response.text
    return list(response.json().get("data", []))


def _workers(stack: AgentStack, ticket_id: str, sweep_session: str) -> list[str]:
    """Sessions on the task other than the sweep's own, or a hand-off to another agent."""
    sessions = [s for s in stack.task_sessions(OWNER, ticket_id) if s != sweep_session]
    handed = [
        str(event.get("kind"))
        for event in _events(stack, ticket_id)
        if "hand" in json.dumps(event, default=str).casefold().replace("handle", "")
    ]
    return sessions + handed


def _agent_updates(stack: AgentStack, ticket_id: str, sweep_session: str = "") -> list[str]:
    """What the task's workers wrote on it, oldest first: their comments, then its summary.

    Only comments from the task's own sessions count, so the coordinator's routing note
    isn't read as the worker's update.
    """
    workers = set(stack.task_sessions(OWNER, ticket_id)) - {sweep_session}
    texts = [
        str(comment.get("text") or "")
        for comment in stack.comments(OWNER, ticket_id)
        if comment.get("session_id") in workers
    ]
    latest = str(stack.ticket(OWNER, ticket_id).get("latest_update") or "")
    if latest and latest not in texts and not _BOOKKEEPING_UPDATE.match(latest.strip()):
        texts.append(latest)
    return [text for text in texts if text.strip()]


def _asks_to_review(text: str) -> list[str]:
    sentences = re.split(r"(?<=[.?!])\s+|\n+", text)
    return [s for s in sentences if _ASKS_TO_REVIEW.search(s) and not _ABOUT_THE_DRAFT.search(s)]


def _back_office(stack: AgentStack) -> list[str]:
    """The back office's live session, if it has one."""
    response = stack.client(OWNER).get(
        f"/v1/projects/{stack.project_id}/identities/{BACK_OFFICE_IDENTITY_UUID}"
    )
    session = response.json().get("active_session_id") if response.status_code == 200 else None
    return [str(session)] if session else []


def _session_work(stack: AgentStack, session_id: str) -> dict[str, Any]:
    """What a session did: its status, the tools it called, and how its reply ends."""
    info = stack.client(OWNER).get(f"/v1/sessions/{session_id}")
    body = info.json() if info.status_code == 200 else {}
    return {
        "status": body.get("status"),
        "calls": [str(call.get("name")) for call in stack.tool_calls(OWNER, session_id)][-40:],
        "reply_tail": stack.session_text(OWNER, session_id)[-1500:],
        "refused": _refused_calls(body.get("items") or []),
    }


#: What a tool's output says when the call was refused or failed.
_REFUSAL = re.compile(r"error|refus|denied|not allowed|only the|may only|permission", re.I)


def _refused_calls(items: list[dict[str, Any]]) -> list[str]:
    """Each tool call whose output reads as a refusal, with the call's name and arguments."""
    calls: dict[str, str] = {}
    refused = []
    for item in items:
        data = item.get("data") if isinstance(item.get("data"), dict) else item
        call_id = str(data.get("call_id") or "")
        if item.get("type") == "function_call":
            calls[call_id] = f"{data.get('name')} {str(data.get('arguments'))[:300]}"
        elif item.get("type") == "function_call_output":
            output = json.dumps(data.get("output"), default=str)
            if _REFUSAL.search(output):
                refused.append(f"{calls.get(call_id, '?')} -> {output[:500]}")
    return refused[-10:]


def _dump(stack: AgentStack, ticket_id: str, first: dict[str, Any]) -> str:
    ticket = stack.ticket(OWNER, ticket_id)
    return json.dumps(
        {
            "sweep_run": {k: first.get(k) for k in ("status", "error_code", "agent_outcome")},
            "ticket": {
                k: ticket.get(k)
                for k in ("title", "stage_id", "labels", "latest_update", "ask", "completed_at")
            },
            "description": str(ticket.get("description") or "")[:600],
            "sessions": stack.task_session_links(OWNER, ticket_id),
            "session_work": {
                session_id: _session_work(stack, session_id)
                for session_id in [*stack.task_sessions(OWNER, ticket_id), *_back_office(stack)]
            },
            "events": [
                {
                    "kind": e.get("kind"),
                    "payload": {k: str(v)[:300] for k, v in (e.get("payload") or {}).items()},
                }
                for e in _events(stack, ticket_id)
            ],
            "server_log_tail": stack.stack.log_tail()[-4000:],
        },
        indent=1,
        default=str,
    )


def _nothing_filed(stack: AgentStack, services: list[str], first: dict[str, Any]) -> str:
    """What the sweep did, for a run that filed nothing for the request."""
    assert stack.mcp is not None
    calls = {
        service: [
            {
                "name": call.get("name"),
                "endpoint": (call.get("arguments") or {}).get("endpoint"),
            }
            for call in stack.mcp.calls(service)
        ]
        for service in services
    }
    return json.dumps(
        {
            "sweep_run": {k: first.get(k) for k in ("status", "error_code", "agent_outcome")},
            "board": [t["title"] for t in _board(stack)],
            "calls": calls,
        },
        indent=1,
        default=str,
    )


def _assert_review_drafted(stack: AgentStack, services: list[str], link: str) -> None:
    """One sweep run files the review request at *link*, and its worker drafts the review."""
    sweep_id = _make_sweep(stack, services)
    run = stack.client(OWNER).post(f"/v1/scheduled-tasks/{sweep_id}/run")
    assert run.status_code == 202, run.text
    first = _first_run(stack, sweep_id)
    sweep_session = str(first.get("conversation_id") or "")

    ticket = _filed_for(stack, link)
    assert ticket is not None, _nothing_filed(stack, services, first)
    ticket_id = str(ticket["id"])
    print(f"[journey] filed: {ticket['title']}", flush=True)

    deadline = time.monotonic() + _WORKER_S
    workers = _workers(stack, ticket_id, sweep_session)
    while not workers and time.monotonic() < deadline:
        time.sleep(_POLL_S)
        workers = _workers(stack, ticket_id, sweep_session)
    assert workers, (
        f"the review request's task never got a worker\n{_dump(stack, ticket_id, first)}"
    )
    print(f"[journey] workers: {workers}", flush=True)

    updates = _wait(
        lambda: _agent_updates(stack, ticket_id, sweep_session),
        TASK_TIMEOUT_S,
        "wrote an update on the review task",
        lambda: _dump(stack, ticket_id, first),
    )
    print(f"[journey] first update: {updates[0][:600]!r}", flush=True)
    assert not _asks_to_review(updates[0]), (
        f"the first update asks the person to review it: {_asks_to_review(updates[0])}\n"
        f"{_dump(stack, ticket_id, first)}"
    )
    assert not _STALLED.search(updates[0]), (
        f"the first update says the review stalled: {updates[0]!r}\n"
        f"{_dump(stack, ticket_id, first)}"
    )
    assert _REVIEWING.search(updates[0]), (
        f"the first update isn't a review in progress or drafted: {updates[0]!r}\n"
        f"{_dump(stack, ticket_id, first)}"
    )

    done = stack.wait_task(
        OWNER,
        ticket_id,
        lambda t: t.get("completed_at") is not None or bool(t.get("ask")),
        "finished or asked",
    )
    # Anyone's comment counts here, so no agent hands the review back either.
    everything = "\n".join(
        [str(c.get("text") or "") for c in stack.comments(OWNER, ticket_id)]
        + [str(done.get("latest_update") or "")]
    )
    ask = done.get("ask") or {}
    print(f"[journey] ask: {ask}", flush=True)
    assert not _asks_to_review(everything), (
        f"the task asks the person to review it: {_asks_to_review(everything)}\n"
        f"{_dump(stack, ticket_id, first)}"
    )
    stalled = _STALLED.search(everything)
    assert not stalled, (
        f"the task says the review stalled: {stalled.group(0)!r}\n{_dump(stack, ticket_id, first)}"
    )
    if ask:
        said = json.dumps(ask, default=str)
        assert not _STALLED.search(said), f"the person ask is about a stalled review: {said}"
        assert _ABOUT_THE_DRAFT.search(said), (
            f"the person ask isn't about approving or sending the draft: {said}"
        )


def test_a_swept_review_request_is_drafted_not_handed_back(
    gateway: ModelGateway, tmp_path: Path
) -> None:
    with agent_stack(
        tmp_path,
        gateway,
        {"owner": OWNER},
        agent_name="Journeys sweep agent",
        mcp_services=[_github_service(with_pull=True, with_issue=False)],
    ) as stack:
        _assert_review_drafted(stack, ["github"], _PULL_URL)


def test_a_swept_doc_review_ask_from_slack_is_drafted_not_handed_back(
    gateway: ModelGateway, tmp_path: Path
) -> None:
    slack, link = _slack_doc_service(time.time())
    with agent_stack(
        tmp_path,
        gateway,
        {"owner": OWNER},
        agent_name="Journeys sweep agent",
        mcp_services=[slack],
    ) as stack:
        _assert_review_drafted(stack, ["slack"], link)


def test_a_swept_issue_mention_still_becomes_its_task(
    gateway: ModelGateway, tmp_path: Path
) -> None:
    with agent_stack(
        tmp_path,
        gateway,
        {"owner": OWNER},
        agent_name="Journeys sweep agent",
        mcp_services=[_github_service(with_pull=False, with_issue=True)],
    ) as stack:
        sweep_id = _make_sweep(stack, ["github"])
        run = stack.client(OWNER).post(f"/v1/scheduled-tasks/{sweep_id}/run")
        assert run.status_code == 202, run.text
        first = _first_run(stack, sweep_id)
        board = _board(stack)
        ticket = _filed_for(stack, _ISSUE_URL)
        assert ticket is not None, (first, [(t["title"], t["labels"]) for t in board])
        assert len(board) == 1, [t["title"] for t in board]
