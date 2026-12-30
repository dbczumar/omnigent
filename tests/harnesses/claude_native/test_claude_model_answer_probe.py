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
result = {"type": "result", "subtype": "success", "is_error": mode != "ok"}
if mode == "rate-limited":
    result["result"] = "API Error: 429 budget exhausted"
if mode == "not-found":
    result["result"] = (
        'API Error: 404 {"type":"error","error":{"type":"not_found_error","message":"model: m"}}'
    )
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
    ("mode", "verdict"),
    [
        pytest.param("ok", "answered", id="answers"),
        pytest.param("not-found", "unserved", id="not-found"),
        # A rate limit, a crash or a slow reply says nothing about whether it is served.
        pytest.param("rate-limited", "unknown", id="rate-limited"),
        pytest.param("crash", "unknown", id="no-result"),
        pytest.param("hang", "unknown", id="too-slow"),
    ],
)
async def test_only_a_reply_in_time_answers_and_only_a_not_found_refusal_is_unserved(
    tmp_path: Path, mode: str, verdict: str
) -> None:
    invocation, log = _fake_claude(tmp_path, mode)

    assert await claude_native.claude_model_answer(invocation, timeout_s=2.0) == verdict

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


def _result(*, is_error: bool, subtype: str = "success", result: str = "") -> str:
    init = json.dumps({"type": "system", "subtype": "init", "model": "claude-opus-5-6"})
    return f"{init}\n" + json.dumps(
        {"type": "result", "subtype": subtype, "is_error": is_error, "result": result}
    )


_NOT_FOUND = (
    'API Error: 404 {"type":"error","error":{"type":"not_found_error",'
    '"message":"model: claude-opus-5-6"}}'
)


@pytest.mark.parametrize(
    ("stdout", "verdict"),
    [
        pytest.param(_result(is_error=False, result="ok"), "answered", id="reply"),
        pytest.param(_result(is_error=True, result=_NOT_FOUND), "unserved", id="not-found"),
        pytest.param(
            _result(
                is_error=True,
                result="There's an issue with the selected model (claude-opus-5-6). "
                "It may not exist or you may not have access to it.",
            ),
            "unserved",
            id="claude-model-issue",
        ),
        pytest.param(
            _result(
                is_error=True,
                result='API Error: 429 {"type":"error","error":{"type":"rate_limit_error",'
                '"message":"Number of request tokens has exceeded your per-minute rate limit"}}',
            ),
            "unknown",
            id="rate-limited",
        ),
        pytest.param(
            _result(
                is_error=True,
                result='API Error: 529 {"type":"error","error":{"type":"overloaded_error",'
                '"message":"Overloaded"}}',
            ),
            "unknown",
            id="overloaded",
        ),
        pytest.param(_result(is_error=True, subtype="error_max_turns"), "unknown", id="max-turns"),
        pytest.param("not json\n", "unknown", id="no-result"),
        pytest.param("", "unknown", id="no-output"),
    ],
)
def test_only_a_reply_answers_and_only_a_not_found_refusal_is_unserved(
    stdout: str, verdict: str
) -> None:
    assert claude_native.claude_model_answer_from_output(stdout) == verdict
