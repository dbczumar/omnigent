"""Plain-language category of what a shell command does, for approval cards.

An approval card for a non-engineer names the kind of action a command takes
("Remove files", "Push changes to Git") instead of showing the raw command.
The category is read from the commands the shell would run, token by token,
so text that only mentions a command (``echo "rm"``) is not mistaken for it.
The result is display copy only; gating decisions stay with the policies.
"""

from __future__ import annotations

import re
import shlex
from enum import StrEnum

from omnigent.policies.builtins._shell import (
    MAX_SHELL_NESTING,
    UnsupportedShellSyntax,
    real_invocation_tokens,
    skip_command_substitution,
    split_command_segments,
    unwrap_shell_command,
)


class ShellActionCategory(StrEnum):
    """What a shell command does, most consequential first."""

    REMOVE_TEMPORARY_FILES = "remove_temporary_files"
    REMOVE_FILES = "remove_files"
    GIT_PUSH = "git_push"
    GIT = "git"
    NETWORK_REQUEST = "network_request"
    MOVE_OR_COPY_FILES = "move_or_copy_files"
    SYSTEM_COMMAND = "system_command"


# A command with several actions is named by its most consequential one.
_PRECEDENCE = list(ShellActionCategory)

_DELETE_COMMANDS = frozenset({"rm", "unlink", "rmdir"})
_NETWORK_COMMANDS = frozenset({"curl", "wget"})
_MOVE_OR_COPY_COMMANDS = frozenset({"mv", "cp"})
# Words that open or continue a compound command; the command they guard follows.
_SHELL_KEYWORDS = frozenset({"if", "then", "else", "elif", "while", "until", "do", "!", "{"})
_TEMPORARY_PATH_PARTS = frozenset({"cache", ".cache", "tmp", "temp", "scratch"})
_ROUGH_SEPARATORS = re.compile(r"[;&|\n()`]+")
_GIT_VALUE_OPTIONS = frozenset({"-C", "-c", "--git-dir", "--work-tree", "--namespace"})


def shell_action_category(command: str) -> ShellActionCategory:
    """
    The category of the most consequential command *command* runs.

    :param command: A shell command line, e.g. ``"git add . && git push"``.
    :returns: e.g. :attr:`ShellActionCategory.GIT_PUSH`; ``SYSTEM_COMMAND`` for
        anything else, including text the tokenizer cannot read.
    """
    found = _categories(command, depth=0)
    return min(found, key=_PRECEDENCE.index, default=ShellActionCategory.SYSTEM_COMMAND)


def _categories(command: str, *, depth: int) -> set[ShellActionCategory]:
    if depth > MAX_SHELL_NESTING:
        return set()
    found: set[ShellActionCategory] = set()
    for inner in _command_substitutions(command):
        found |= _categories(inner, depth=depth + 1)
    try:
        segments = split_command_segments(command)
    except UnsupportedShellSyntax:
        # Display copy only: a rough split still names the commands a gate would ask about.
        segments = [segment for segment in _ROUGH_SEPARATORS.split(command) if segment.strip()]
    tokenized = [_tokens(segment) for segment in segments]
    # Words a ``for`` loop hands to its body, which reaches them as a variable.
    loop_words = [
        word
        for tokens in tokenized
        if tokens[:1] == ["for"] and "in" in tokens
        for word in tokens[tokens.index("in") + 1 :]
    ]
    for tokens in tokenized:
        found |= _invocation_categories(tokens, loop_words, depth=depth)
    return found


def _command_substitutions(command: str) -> list[str]:
    """The commands inside ``$(...)`` and backticks outside single quotes."""
    inner: list[str] = []
    index, in_single_quote = 0, False
    while index < len(command):
        char = command[index]
        if char == "'":
            in_single_quote = not in_single_quote
        elif not in_single_quote and (char == "`" or command.startswith("$(", index)):
            end = skip_command_substitution(command, index)
            if end is not None:
                opening = 1 if char == "`" else 2
                inner.append(command[index + opening : end - 1])
                index = end
                continue
        index += 1
    return inner


def _tokens(segment: str) -> list[str]:
    try:
        return shlex.split(segment)
    except ValueError:
        # Unbalanced quotes in a cut-off command: whitespace words still name the command.
        return segment.split()


def _invocation_categories(
    tokens: list[str], loop_words: list[str], *, depth: int
) -> set[ShellActionCategory]:
    while tokens and tokens[0] in _SHELL_KEYWORDS:
        tokens = tokens[1:]
    tokens = real_invocation_tokens(tokens)
    if not tokens or tokens[0] == "for":
        return set()
    inner = unwrap_shell_command(tokens)
    if inner is not None:
        return _categories(inner, depth=depth + 1)
    head = tokens[0].rsplit("/", 1)[-1]
    if head == "xargs":
        rest = tokens[1:]
        while rest and rest[0].startswith("-"):
            rest = rest[1:]
        return _invocation_categories(rest, loop_words, depth=depth)
    return {_command_category(head, tokens, loop_words)}


def _command_category(head: str, tokens: list[str], loop_words: list[str]) -> ShellActionCategory:
    if head == "find" and _find_deletes(tokens):
        return ShellActionCategory.REMOVE_FILES
    if head in _DELETE_COMMANDS:
        return _delete_category(tokens[1:], loop_words)
    if head == "git":
        return (
            ShellActionCategory.GIT_PUSH
            if _git_subcommand(tokens) == "push"
            else ShellActionCategory.GIT
        )
    if head in _NETWORK_COMMANDS:
        return ShellActionCategory.NETWORK_REQUEST
    if head in _MOVE_OR_COPY_COMMANDS:
        return ShellActionCategory.MOVE_OR_COPY_FILES
    return ShellActionCategory.SYSTEM_COMMAND


def _find_deletes(tokens: list[str]) -> bool:
    if "-delete" in tokens:
        return True
    return any(
        token in ("-exec", "-execdir")
        and index + 1 < len(tokens)
        and tokens[index + 1].rsplit("/", 1)[-1] in _DELETE_COMMANDS
        for index, token in enumerate(tokens)
    )


def _delete_category(arguments: list[str], loop_words: list[str]) -> ShellActionCategory:
    targets = [argument for argument in arguments if not argument.startswith("-")]
    # A target read from a variable is one of the loop's words, when a loop sets it.
    if any("$" in target for target in targets):
        targets = [target for target in targets if "$" not in target] + loop_words
    if targets and all(_is_temporary_path(target) for target in targets):
        return ShellActionCategory.REMOVE_TEMPORARY_FILES
    return ShellActionCategory.REMOVE_FILES


def _is_temporary_path(path: str) -> bool:
    return any(part.lower() in _TEMPORARY_PATH_PARTS for part in path.split("/"))


def _git_subcommand(tokens: list[str]) -> str | None:
    index = 1
    while index < len(tokens):
        token = tokens[index]
        if token in _GIT_VALUE_OPTIONS:
            index += 2
        elif token.startswith("-"):
            index += 1
        else:
            return token
    return None
