"""E2E: the real Codex CLI honors standing approvals written into its home's rules.

A standing approval reaches a Codex worker as an execpolicy ``prefix_rule`` that
:func:`write_codex_standing_rules` puts in the worker's private ``CODEX_HOME`` before
Codex starts. This runs ``codex exec`` against the mock LLM, which asks for one
escalated command, twice: in a home without the rule Codex can't run it unasked, and in
one with it Codex runs it.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from omnigent.harnesses.codex_native.app_server import write_codex_standing_rules
from tests.e2e.conftest import configure_mock_llm

pytestmark = [
    pytest.mark.posix_only,
    pytest.mark.skipif(shutil.which("codex") is None, reason="requires the real Codex CLI"),
    # A machine-wide Codex requirements file can pin the model provider, so Codex would
    # never reach the mock.
    pytest.mark.skipif(
        Path("/etc/codex/requirements.toml").exists(),
        reason="a managed Codex requirements file overrides the test's model provider",
    ),
]

_MODEL = "gpt-5.4-mini"


def _run_escalated_touch(
    tmp_path: Path, mock_llm_server_url: str, name: str, prefixes: tuple[tuple[str, ...], ...]
) -> tuple[bool, str]:
    """Whether Codex ran ``touch`` unasked, and its output."""
    source, home, workspace = (
        tmp_path / f"{name}-source",
        tmp_path / f"{name}-home",
        tmp_path / name,
    )
    for folder in (source / "rules", home, workspace):
        folder.mkdir(parents=True)
    (home / "config.toml").write_text(
        f'model = "{_MODEL}"\n'
        'model_provider = "mock"\n'
        'approval_policy = "on-request"\n'
        'sandbox_mode = "workspace-write"\n'
        "check_for_update_on_startup = false\n"
        "[model_providers.mock]\n"
        'name = "Mock"\n'
        f'base_url = "{mock_llm_server_url}/v1"\n'
        'wire_api = "responses"\n'
        "requires_openai_auth = false\n"
        "supports_websockets = false\n"
    )
    # As a launch leaves it: rules/ linked to the person's own, then ours written beside.
    (home / "rules").symlink_to(source / "rules", target_is_directory=True)
    write_codex_standing_rules(home, source, prefixes)

    marker = f"STANDING_{name.upper()}_{os.getpid()}"
    target = workspace.parent / f"{marker}.txt"  # outside the workspace: needs escalation
    configure_mock_llm(
        mock_llm_server_url,
        [
            {
                "tool_calls": [
                    {
                        "call_id": f"call_{name}",
                        "name": "exec_command",
                        "arguments": json.dumps(
                            {
                                "cmd": f"touch {target}",
                                "yield_time_ms": 30_000,
                                "sandbox_permissions": "require_escalated",
                                "justification": f"task {marker}",
                            }
                        ),
                    }
                ]
            },
            {"text": f"finished {marker}"},
        ],
        match=marker,
    )
    env = {
        key: value
        for key, value in os.environ.items()
        if key in {"PATH", "LANG", "LC_ALL", "SSL_CERT_FILE", "SSL_CERT_DIR"}
    }
    env.update(HOME=str(tmp_path), CODEX_HOME=str(home), TMPDIR=str(tmp_path))
    done = subprocess.run(
        [
            "codex",
            "exec",
            "--json",
            "--skip-git-repo-check",
            "-C",
            str(workspace),
            f"run {marker}",
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
        stdin=subprocess.DEVNULL,
    )
    return target.exists(), f"exit {done.returncode}\n{done.stdout}\n{done.stderr}"


@pytest.mark.timeout(400)
def test_codex_runs_a_standing_approvals_command_without_asking(
    tmp_path: Path, mock_llm_server_url: str
) -> None:
    ran, output = _run_escalated_touch(tmp_path, mock_llm_server_url, "control", ())
    assert not ran, f"without the rule Codex ran the escalated command unasked:\n{output}"
    ran, output = _run_escalated_touch(tmp_path, mock_llm_server_url, "standing", (("touch",),))
    assert ran, f"Codex didn't honor the standing approval in its home's rules:\n{output}"
