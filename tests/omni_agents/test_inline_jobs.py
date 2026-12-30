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
    ["Write the setup guide and open a PR", "Where is the task list?", "Here's the doc"],
)
def test_other_messages_are_not_an_ask_for_the_chat(text: str) -> None:
    assert not asks_for_the_chat(text)


class _Labels:
    def __init__(self, mark: str | None) -> None:
        self.mark = mark

    def get_labels(self, conversation_id: str, keys: tuple[str, ...]) -> dict[str, str]:
        return {} if self.mark is None else {keys[0]: self.mark}


@pytest.mark.parametrize(
    ("mark", "window"),
    [
        (None, 120.0),
        ("other", 120.0),
        ("pending:1000.000", 120.0),
        ("person:1000.000", 80.0),  # 180 s limit, 100 s in: 80 s left.
        ("person:900.000", 0.0),
        ("person:1090.000", 120.0),
    ],
)
def test_a_reused_allow_never_outlasts_the_persons_turn_limit(
    mark: str | None, window: float
) -> None:
    assert allow_window(_Labels(mark), "conv_a", 120.0, now=1100.0) == window  # type: ignore[arg-type]
