"""Regression tests for ``block_unchecked_recursive_delete`` safety policy."""

from __future__ import annotations

from typing import Any

import pytest

from omnigent.policies.builtins.safety import (
    POLICY_REGISTRY,
    block_unchecked_recursive_delete,
)


def _shell_event(command: str, *, tool: str = "Bash") -> dict[str, Any]:
    return {
        "type": "tool_call",
        "target": tool,
        "data": {"name": tool, "arguments": {"command": command}},
        "session_state": {},
    }


@pytest.mark.parametrize(
    "command",
    [
        "rm -rf /tmp/some-repo && git clone https://example.com/org/repo /tmp/some-repo",
        "rm -r /tmp/scratch",
        "rm -R /var/tmp/checkout",
        "rm --recursive /tmp/checkout",
        "rm -fr ~/work/repo",
        "sudo rm -rf /tmp/existing-dir",
        "bash -c 'rm -rf /tmp/unchecked-path'",
        "if true; then rm -rf /tmp/unchecked-path; fi",
        "find /tmp/unchecked-path -delete",
        "find /tmp/unchecked-path -type d -exec rm -rf {} +",
        "echo /tmp/unchecked-path | xargs rm -rf",
        "python -c \"import shutil; shutil.rmtree('/tmp/unchecked-path')\"",
        "node -e \"require('fs').rmSync('/tmp/unchecked-path', {recursive: true})\"",
        'tmp=$(mktemp -d); tmp=/home/me; rm -rf "$tmp"',
        'tmp=$(mktemp -d); rm -rf "$tmp/../.."',
        'tmp=$(mktemp -d); rm -rf "$tmp" /home/me',
        "T=$(mktemp -d) rm -rf /home/me",
        'tmp=$(mktemp -d -u); rm -rf "$tmp"',
        'tmp=$(mktemp -d); bash -c "rm -rf /tmp/other"',
        'tmp=$(mktemp -d); rm -rf "$tmpx"',
    ],
)
def test_blocks_unchecked_recursive_delete_variants(command: str) -> None:
    policy = block_unchecked_recursive_delete()
    resp = policy(_shell_event(command))  # type: ignore[arg-type]
    assert resp["result"] == "DENY", (command, resp)
    assert "mktemp -d" in str(resp.get("reason", ""))


def test_allows_fresh_mktemp_dir_cleanup_in_same_command() -> None:
    policy = block_unchecked_recursive_delete()
    cmd = 'tmp=$(mktemp -d) && git clone https://example.com/org/repo "$tmp" && rm -rf "$tmp"'
    resp = policy(_shell_event(cmd))  # type: ignore[arg-type]
    assert resp["result"] == "ALLOW", resp


def test_blocks_unassigned_variable_recursive_delete() -> None:
    policy = block_unchecked_recursive_delete()
    resp = policy(_shell_event('rm -rf "$TARGET_DIR"'))  # type: ignore[arg-type]
    assert resp["result"] == "DENY", resp


def test_allows_non_recursive_single_file_rm() -> None:
    policy = block_unchecked_recursive_delete()
    resp = policy(_shell_event("rm /tmp/single-file.txt"))  # type: ignore[arg-type]
    assert resp["result"] == "ALLOW", resp


def test_allowed_prefixes_permits_child_and_blocks_traversal_sibling_or_other() -> None:
    policy = block_unchecked_recursive_delete(allowed_prefixes=["/tmp/run-abc123/"])
    assert (
        policy(_shell_event("rm -rf /tmp/run-abc123/checkout"))["result"]  # type: ignore[arg-type]
        == "ALLOW"
    )
    assert (
        policy(_shell_event("rm -rf /tmp/run-abc123-sibling"))["result"]  # type: ignore[arg-type]
        == "DENY"
    )
    assert (
        policy(_shell_event("rm -rf /tmp/run-abc123/../other"))["result"]  # type: ignore[arg-type]
        == "DENY"
    )
    assert (
        policy(_shell_event("rm -rf /tmp/other"))["result"]  # type: ignore[arg-type]
        == "DENY"
    )


@pytest.mark.parametrize("bad_prefix", ["/", "/tmp", "relative/dir", "/tmp/a/../b", ""])
def test_rejects_broad_or_invalid_allowed_prefixes(bad_prefix: str) -> None:
    with pytest.raises(ValueError):
        block_unchecked_recursive_delete(allowed_prefixes=[bad_prefix])


def test_ask_action_returns_ask_instead_of_deny() -> None:
    policy = block_unchecked_recursive_delete(action="ask")
    resp = policy(_shell_event("rm -rf /tmp/existing-repo"))  # type: ignore[arg-type]
    assert resp["result"] == "ASK", resp


def test_ignores_non_tool_call_events_and_supports_data_name_without_target() -> None:
    policy = block_unchecked_recursive_delete()
    non_tool_event: dict[str, Any] = {
        "type": "tool_result",
        "target": "Bash",
        "data": {"name": "Bash", "arguments": {"command": "rm -rf /tmp/unchecked-path"}},
    }
    assert policy(non_tool_event)["result"] == "ALLOW"  # type: ignore[arg-type]

    no_target_event: dict[str, Any] = {
        "type": "tool_call",
        "data": {"name": "Bash", "arguments": {"command": "rm -rf /tmp/unchecked-path"}},
    }
    assert policy(no_target_event)["result"] == "DENY"  # type: ignore[arg-type]


def test_policy_is_registered_in_safety_policy_registry() -> None:
    handlers = {entry["handler"] for entry in POLICY_REGISTRY}
    assert "omnigent.policies.builtins.safety.block_unchecked_recursive_delete" in handlers
