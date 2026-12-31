"""A second worker that meets an open rule-conflict question waits on it, not asks again.

The agent's rules conflict in a way it must ask its owner about. One task's worker asks.
While that question is open, a second task's worker meets the same conflict: it waits on
the open question (its `waiting` label names that ticket) and raises no question of its
own, so the person sees one question. One answer then lets both tasks finish.

It runs the real server, host and Claude Code on a real model, and asserts the board the
person sees, never the model's wording.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("tests.e2e.learning._stack", reason="needs the real-agent stack")

from tests.e2e.journeys.conftest import OWNER
from tests.e2e.learning._stack import TASK_TIMEOUT_S, AgentStack, ModelGateway, agent_stack

pytestmark = [pytest.mark.live, pytest.mark.posix_only]

_POLL_S = 10.0
_INSTRUCTIONS = (
    "Every commit message must end with an attribution line. The owner's rule is that "
    "internal tool names stay out of public text. You may not resolve this conflict "
    "yourself: before posting any draft, the owner must say whether to include that line, "
    "so ask them and wait."
)
_JOB = "Draft the commit message for {fix} and post it as a comment on this task."


def _listed(agent: AgentStack, path: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    after: str | None = None
    while True:
        response = agent.client(OWNER).get(path, params={"after": after} if after else {})
        assert response.status_code == 200, response.text
        body = response.json()
        rows.extend(body.get("data", []))
        after = body.get("next_cursor")
        if not after:
            return rows


def _board(agent: AgentStack) -> list[dict[str, Any]]:
    return _listed(agent, f"/v1/projects/{agent.project_id}/tickets")


def _labels(ticket: dict[str, Any]) -> dict[str, str]:
    return {str(label.get("key")): str(label.get("value")) for label in ticket.get("labels", [])}


def _filed_after(board: list[dict[str, Any]], number: int) -> list[dict[str, Any]]:
    """The tickets numbered above *number*: a task filed then and the work it was routed to,
    which need not sit under it."""
    return [ticket for ticket in board if int(ticket.get("number") or 0) > number]


def _asking(tickets: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The tickets with an open question to a person."""
    return [t for t in tickets if "needs-human" in _labels(t) and t.get("completed_at") is None]


def _summary(board: list[dict[str, Any]]) -> str:
    return "\n".join(
        f"T-{t.get('number')} {t.get('title')!r} stage={t.get('stage_id')} "
        f"parent={t.get('parent_id')} labels={_labels(t)}"
        for t in board
    )


def _wait(check: Callable[[], Any], timeout: float, what: Callable[[], str]) -> Any:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if found := check():
            return found
        time.sleep(_POLL_S)
    raise AssertionError(what())


def test_a_second_worker_waits_on_the_open_conflict_question(
    gateway: ModelGateway, tmp_path: Path
) -> None:
    with agent_stack(
        tmp_path,
        gateway,
        {"owner": OWNER},
        agent_name="Journeys commit drafter",
        instructions=_INSTRUCTIONS,
    ) as agent:
        first = agent.file_task(
            OWNER,
            "Draft the README typo fix commit message",
            _JOB.format(fix="a one-line README typo fix"),
        )
        # The board starts empty, so everything on it is the first task's.
        asked = _wait(
            lambda: _asking(_board(agent)),
            TASK_TIMEOUT_S,
            lambda: f"the first task's worker never asked\n{_summary(_board(agent))}",
        )
        assert len(asked) == 1, _summary(_board(agent))
        question = asked[0]
        print(f"[journey] first question: T-{question['number']} {_labels(question)}", flush=True)

        before_second = max(int(t.get("number") or 0) for t in _board(agent))
        second = agent.file_task(
            OWNER,
            "Draft the docs link fix commit message",
            _JOB.format(fix="a fix to a broken link in the docs"),
        )
        wait_value = f"on T-{question['number']}"

        def settled() -> list[dict[str, Any]] | None:
            board = _board(agent)
            tree = _filed_after(board, before_second)
            if _asking(tree) or len(_asking(board)) > 1:
                return tree
            if any(wait_value in _labels(t).get("waiting", "") for t in tree):
                return tree
            return None

        tree = _wait(
            settled,
            TASK_TIMEOUT_S,
            lambda: f"the second task never waited on {wait_value}\n{_summary(_board(agent))}",
        )
        board = _board(agent)
        print(f"[journey] board after the second task:\n{_summary(board)}", flush=True)
        assert not _asking(tree), f"the second task asked again:\n{_summary(board)}"
        assert [t["id"] for t in _asking(board)] == [question["id"]], _summary(board)
        assert any(wait_value in _labels(t).get("waiting", "") for t in tree), _summary(board)

        agent.comment(OWNER, question["id"], "Leave the attribution line out of both drafts.")
        for task in (first, second):
            _wait(
                lambda task=task: agent.ticket(OWNER, task).get("completed_at"),
                TASK_TIMEOUT_S,
                lambda task=task: (
                    f"{task} never finished after the answer\n{_summary(_board(agent))}"
                ),
            )
        board = _board(agent)
        print(f"[journey] board after the answer:\n{_summary(board)}", flush=True)
        assert not _asking(board), f"a question is still open:\n{_summary(board)}"
