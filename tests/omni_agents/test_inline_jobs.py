from __future__ import annotations

import pytest

from omnigent.omni_agents.inline_jobs import allow_window, asks_for_the_chat, writes_files


@pytest.mark.parametrize(
    ("name", "arguments"),
    [
        ("Edit", {"file_path": "a.py"}),
        ("Write", {"file_path": "a.py", "content": "x"}),
        ("apply_patch", {"input": "*** Begin Patch"}),
        ("Bash", {"command": "git commit -am 'wip'"}),
        ("Bash", {"command": "git -C repo push origin HEAD"}),
        ("Bash", {"command": "git checkout -b draft"}),
        ("Bash", {"command": "sed -i 's/a/b/' notes.md"}),
        ("Bash", {"command": "echo hi > notes.md"}),
        ("Bash", {"command": "printf x | tee out.txt"}),
        ("exec_command", {"cmd": ["bash", "-lc", "echo x >> log.txt"]}),
        ("Bash", {"command": "cp a.md b.md"}),
        ("Bash", {"command": "cd docs && mv a.md b.md"}),
        ("Bash", {"command": "rm -rf build"}),
        ("Bash", {"command": "mkdir -p docs/new"}),
        ("Bash", {"command": "touch notes.md"}),
        ("Bash", {"command": "git restore a.py"}),
        ("Bash", {"command": "git reset --hard HEAD~1"}),
        ("Bash", {"command": "git checkout -- a.py"}),
        ("Bash", {"command": "git stash"}),
        ("Bash", {"command": "make test &> out.log"}),
    ],
)
def test_writes_are_recognized(name: str, arguments: dict) -> None:
    assert writes_files(name, arguments)


@pytest.mark.parametrize(
    ("name", "arguments"),
    [
        ("Read", {"file_path": "a.py"}),
        ("Grep", {"pattern": "x"}),
        ("Bash", {"command": "rg -n guide docs"}),
        ("Bash", {"command": "git status && git diff"}),
        ("Bash", {"command": "make test 2>&1"}),
        ("Bash", {"command": "ls > /dev/null"}),
        ("Bash", {"command": "cmd 2>&1 >&2"}),
        ("Bash", "not a mapping"),
        ("Bash", {"command": "git stash list"}),
        ("Bash", {"command": "git merge-base HEAD origin/main"}),
        ("Bash", {"command": "grep -n '=>' app.js"}),
        ("Bash", {"command": "echo 'a -> b'"}),
        ("Bash", {"command": "git checkout main"}),
        ("Bash", {"command": "rg -n 'rm ' docs"}),
        ("mcp__omnigent__omni_task_record", {"title": "x"}),
    ],
)
def test_reads_and_other_tools_are_not_writes(name: str, arguments: object) -> None:
    assert not writes_files(name, arguments)


@pytest.mark.parametrize(
    "text",
    [
        "Just do it here",
        "Please keep this in this chat.",
        "can you handle it right here?",
        "Don't make a task for this, just fix it.",
        "no need to create a task",
    ],
)
def test_a_clear_ask_for_the_chat_counts(text: str) -> None:
    assert asks_for_the_chat(text)


@pytest.mark.parametrize(
    "text",
    [
        "Write the setup guide and open a PR",
        "Where is the task list?",
        "Here's the doc",
        "make the fix, the logs are here",
        "Please run the tests, the repro is here",
        "Do it all, I already pasted the diff here",
    ],
)
def test_other_messages_are_not_an_ask_for_the_chat(text: str) -> None:
    assert not asks_for_the_chat(text)


class _Labels:
    def __init__(self, mark: str | None) -> None:
        self.mark = mark

    def get_labels(self, conversation_id: str, keys: tuple[str, ...]) -> dict[str, str]:
        return {} if self.mark is None else {keys[0]: self.mark}


@pytest.mark.parametrize(
    ("mark", "asked", "window"),
    [
        (None, 300.0, 300.0),  # Not a chat with an agent.
        ("other", 120.0, 120.0),
        ("other", 300.0, 180.0),  # A later person turn could start inside it.
        ("pending:1000.000", 300.0, 180.0),
        ("person:1000.000", 120.0, 80.0),  # 180 s limit, 100 s in: 80 s left.
        ("person:900.000", 120.0, 0.0),
        ("person:1090.000", 120.0, 120.0),
    ],
)
def test_a_reused_allow_never_outlasts_the_persons_turn_limit(
    mark: str | None, asked: float, window: float
) -> None:
    assert allow_window(_Labels(mark), "conv_a", asked, now=1100.0) == window  # type: ignore[arg-type]
