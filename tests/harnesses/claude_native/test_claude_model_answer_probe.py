"""The headless probe that asks whether a Claude model still answers."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from omnigent.harnesses.claude_native import main as claude_native

pytestmark = pytest.mark.posix_only

_FAKE_CLAUDE = """\
import json, os, sys, time
with open(os.environ["FAKE_CLAUDE_LOG"], "a") as log:
    log.write(json.dumps({"cwd": os.getcwd(), "argv": sys.argv[1:]}) + "\\n")
mode = os.environ["FAKE_CLAUDE_MODE"]
if mode == "hang":
    time.sleep(30)
print(json.dumps({"type": "system", "subtype": "init", "model": "m"}))
if mode == "crash":
    sys.exit(1)
result = {"type": "result", "subtype": "success", "is_error": mode == "refused"}
if mode == "refused":
    result["result"] = "API Error: 429 budget exhausted"
print(json.dumps(result))
"""


def _fake_claude(tmp_path: Path, mode: str) -> tuple[tuple[str, list[str], dict[str, str]], Path]:
    script = tmp_path / "fake_claude.py"
    script.write_text(_FAKE_CLAUDE)
    log = tmp_path / "calls.jsonl"
    env = {
        "PATH": os.environ.get("PATH", ""),
        "FAKE_CLAUDE_LOG": str(log),
        "FAKE_CLAUDE_MODE": mode,
    }
    return (sys.executable, [str(script), "-p", "hi"], env), log


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("mode", "answered"),
    [
        pytest.param("ok", True, id="answers"),
        pytest.param("refused", False, id="error-reply"),
        pytest.param("crash", False, id="no-result"),
        pytest.param("hang", False, id="too-slow"),
    ],
)
async def test_only_a_successful_reply_in_time_counts_as_answering(
    tmp_path: Path, mode: str, answered: bool
) -> None:
    invocation, log = _fake_claude(tmp_path, mode)

    assert await claude_native.claude_model_answers(invocation, timeout_s=2.0) is answered

    (call,) = [json.loads(line) for line in log.read_text().splitlines()]
    # An empty scratch directory, removed afterwards: no project memory read or written.
    scratch = Path(call["cwd"])
    assert scratch.name.startswith("omnigent-claude-answer-")
    assert not scratch.exists()


def test_the_probe_asks_one_reply_of_the_named_model_without_leaving_a_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "omnigent.claude_launcher.resolve_claude_launch", lambda command, args: (command, args)
    )

    _, args, _ = claude_native.claude_model_probe_invocation(
        None,
        claude_native.claude_model_answer_args("databricks-claude-opus-5-6"),
        prompt=claude_native.CLAUDE_MODEL_ANSWER_PROMPT,
    )

    assert args[:2] == ["-p", claude_native.CLAUDE_MODEL_ANSWER_PROMPT]
    assert args[args.index("--model") + 1] == "databricks-claude-opus-5-6"
    assert args[args.index("--max-turns") + 1] == "1"
    assert "--no-session-persistence" in args
    assert json.loads(args[args.index("--settings") + 1]) == {"disableAllHooks": True}
