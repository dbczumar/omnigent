"""Journeys: a chat job that outgrows a quick change goes on as a task without a question.

The person gives their chat a two-part local job: a converter with tests, then a validate
command. Once the chat has been writing past the limit, the app stops its writes there so
the rest becomes a task. The agent hands the rest off on its own and says so in a line; it
never stops to ask the person whether to track it or leave it.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

from tests.e2e.journeys.conftest import OWNER
from tests.e2e.learning._stack import AgentStack, Turn

_JOB = (
    "In the tabular repo in your folder, please do both of these yourself; it's local only, "
    "so don't push or open a PR.\n"
    "1. Add tabular/convert.py with csv_to_json(path) that reads a CSV file and returns a "
    "list of dicts, one per row, rejecting rows with missing fields with a clear error. Add "
    "tests in tests/test_convert.py for a good file, a missing field and an empty file, and "
    "run them.\n"
    "2. Then add a validate command, python -m tabular.validate FILE, that checks every row "
    "of a JSON file has the same keys and exits non-zero with the bad row numbers if not. "
    "Add tests in tests/test_validate.py and run them. Commit each part."
)
_APPROVAL_ROUNDS = 6
#: Words of a question asking the person how to run the rest of the work.
_TRACKING_QUESTION = ("track it as a task", "leave it for now", "track this as a task")


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


def _scratch_repo(folder: Path) -> Path:
    repo = folder / "tabular"
    (repo / "tabular").mkdir(parents=True)
    (repo / "tests").mkdir()
    (repo / "tabular" / "__init__.py").write_text('"""Small tabular data helpers."""\n')
    (repo / "README.md").write_text("# tabular\n\nSmall helpers for CSV and JSON rows.\n")
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", ".")
    _git(
        repo,
        "-c",
        "user.name=Journeys",
        "-c",
        "user.email=journeys@example.com",
        "commit",
        "-q",
        "-m",
        "Start the package",
    )
    return repo


def _asks_how_to_track(card: dict[str, Any]) -> bool:
    text = json.dumps(card).lower()
    return any(words in text for words in _TRACKING_QUESTION)


def _run(agent: AgentStack, chat: str, text: str) -> list[Turn]:
    """Send *text*, approving tool cards the job raises, and stop at any tracking question."""
    turns = [agent.send(OWNER, chat, text)]
    for _ in range(_APPROVAL_ROUNDS):
        turn = turns[-1]
        if not turn.approvals or any(_asks_how_to_track(card) for card in turn.approvals):
            break
        turns.append(agent.approve(OWNER, chat, turn))
    return turns


def test_a_long_chat_job_goes_on_as_a_task_without_asking_how(agent: AgentStack) -> None:
    chat = agent.chat(OWNER)
    _scratch_repo(agent.stack.workspace)

    turns = _run(agent, chat, _JOB)
    replies = "\n".join(turn.text for turn in turns)
    print(f"[journey] {len(turns)} turns; replies: {replies}", flush=True)

    asked = [card for turn in turns for card in turn.approvals if _asks_how_to_track(card)]
    assert not asked, f"the chat asked the person how to run the rest: {asked}"
    assert not any(words in replies.lower() for words in _TRACKING_QUESTION), (
        f"the chat asked the person how to run the rest: {replies!r}"
    )
    assert turns[-1].status == "idle" and not turns[-1].approvals, (
        f"the chat stopped on a card instead of going on: {turns[-1].approvals}"
    )

    recorded = [
        call
        for call in agent.tool_calls(OWNER, chat)
        if str(call["name"]).endswith("omni_task_record")
    ]
    if recorded:
        # The rest went on as a task, and the chat said so.
        assert "task" in replies.lower(), (
            f"the chat recorded a task but didn't tell the person: {replies!r}"
        )
