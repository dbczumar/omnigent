"""Tests for the action category a shell approval names."""

from __future__ import annotations

import pytest

from omnigent.policies.builtins.shell_action_category import (
    ShellActionCategory,
    shell_action_category,
)


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        # A word that names a command is not a command.
        ('echo "rm"', ShellActionCategory.SYSTEM_COMMAND),
        ("echo 'git push'", ShellActionCategory.SYSTEM_COMMAND),
        ("grep -r curl src", ShellActionCategory.SYSTEM_COMMAND),
        ("echo '$(rm x)'", ShellActionCategory.SYSTEM_COMMAND),
        ("ls -la", ShellActionCategory.SYSTEM_COMMAND),
        ("rm -f report.csv", ShellActionCategory.REMOVE_FILES),
        ("sudo rm -rf /var/data", ShellActionCategory.REMOVE_FILES),
        ("find . -name '*.log' -delete", ShellActionCategory.REMOVE_FILES),
        ("cat list.txt | xargs rm", ShellActionCategory.REMOVE_FILES),
        ("echo $(rm x)", ShellActionCategory.REMOVE_FILES),
        ('rm "unterminated', ShellActionCategory.REMOVE_FILES),
        ("x=$(cat f); rm -rf /tmp/$x", ShellActionCategory.REMOVE_FILES),
        ("rm -rf /tmp/build", ShellActionCategory.REMOVE_TEMPORARY_FILES),
        ('bash -lc "rm -rf /tmp/x"', ShellActionCategory.REMOVE_TEMPORARY_FILES),
        (
            "for d in ~/.cache/pip ~/.cache/uv; do rm -rf $d; done",
            ShellActionCategory.REMOVE_TEMPORARY_FILES,
        ),
        ("git push origin main", ShellActionCategory.GIT_PUSH),
        ("git -C repo push", ShellActionCategory.GIT_PUSH),
        ("echo hi && git push", ShellActionCategory.GIT_PUSH),
        ("echo `git push`", ShellActionCategory.GIT_PUSH),
        ("git status", ShellActionCategory.GIT),
        ("curl -s https://example.com", ShellActionCategory.NETWORK_REQUEST),
        ("wget https://example.com/a.tar", ShellActionCategory.NETWORK_REQUEST),
        ("mv a b", ShellActionCategory.MOVE_OR_COPY_FILES),
        ("cp -r a b", ShellActionCategory.MOVE_OR_COPY_FILES),
        ("", ShellActionCategory.SYSTEM_COMMAND),
    ],
)
def test_shell_action_category(command: str, expected: ShellActionCategory) -> None:
    assert shell_action_category(command) == expected


def test_the_riskiest_action_names_a_compound_command() -> None:
    assert (
        shell_action_category("git status && curl https://example.com && rm notes.txt")
        == ShellActionCategory.REMOVE_FILES
    )
