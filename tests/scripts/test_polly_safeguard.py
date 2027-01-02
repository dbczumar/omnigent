"""Unit tests for the Polly-style blocking PR safeguard reviewer."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

import dev.polly_safeguard as safeguard


def test_parse_reviewer_payload_passes_clean_verdict() -> None:
    res = safeguard.parse_reviewer_payload(
        {
            "verdict": "pass",
            "blocking": [],
            "non_blocking": [],
            "summary": "No safeguard violations found.",
        },
        reviewer="claude:test",
    )
    assert res.passed is True
    assert res.verdict == "pass"
    assert res.blocking == ()


def test_parse_reviewer_payload_forces_fail_when_blocking_present() -> None:
    res = safeguard.parse_reviewer_payload(
        {
            "verdict": "pass",
            "blocking": [
                {
                    "rule": "R1-no-prose-matching",
                    "file": "omnigent/policies/builtins/safety.py",
                    "line": 1163,
                    "evidence": "Regex matching user prompt prose to classify read-only safety.",
                    "fix": "Use an explicit structured tool parameter instead of prompt regex.",
                }
            ],
            "non_blocking": [],
            "summary": "Found prompt regex safety classification.",
        },
        reviewer="codex:test",
    )
    assert res.passed is False
    assert res.verdict == "fail"
    assert len(res.blocking) == 1
    assert res.blocking[0].rule == "R1-no-prose-matching"


@pytest.mark.parametrize(
    "bad_payload",
    [
        "not-a-dict",
        {"verdict": "maybe", "blocking": [], "non_blocking": [], "summary": "x"},
        {"verdict": "pass", "blocking": "nope", "non_blocking": [], "summary": "x"},
        {"verdict": "pass", "blocking": [], "non_blocking": [], "summary": ""},
        {
            "verdict": "fail",
            "blocking": [{"rule": "R1", "file": "a.py", "line": 0, "evidence": "e", "fix": "f"}],
            "non_blocking": [],
            "summary": "bad line number",
        },
    ],
)
def test_parse_reviewer_payload_rejects_malformed_output(bad_payload: object) -> None:
    with pytest.raises(ValueError):
        safeguard.parse_reviewer_payload(bad_payload, reviewer="test")


def test_merge_results_fails_closed_when_empty_or_either_reviewer_blocks() -> None:
    empty = safeguard.merge_results([])
    assert empty.passed is False
    assert empty.verdict == "fail"

    clean = safeguard.SafeguardResult(
        verdict="pass",
        summary="Clean.",
        reviewers=("claude:test",),
    )
    blocked = safeguard.SafeguardResult(
        verdict="fail",
        blocking=(
            safeguard.BlockingFinding(
                rule="R1-no-prose-matching",
                file="omnigent/omni_agents/module.py",
                line=42,
                evidence="Substring check on assistant reply text.",
                fix="Read structured tool state from the store.",
                reviewer="codex:test",
            ),
        ),
        summary="Blocked on R1.",
        reviewers=("codex:test",),
    )
    merged = safeguard.merge_results([clean, blocked])
    assert merged.passed is False
    assert len(merged.blocking) == 1
    assert merged.reviewers == ("claude:test", "codex:test")


def test_has_completed_status_checks_structured_terminal_states() -> None:
    unrelated = {
        "context": "Other Check",
        "state": "success",
        "target_url": "https://example.com/other",
    }
    pending = {
        "context": safeguard.STATUS_CONTEXT,
        "state": "pending",
        "target_url": "",
    }
    passed = {
        "context": safeguard.STATUS_CONTEXT,
        "state": "success",
        "target_url": "https://example.com/comment/2",
    }
    failed = {
        "context": safeguard.STATUS_CONTEXT,
        "state": "failure",
        "target_url": "https://example.com/comment/3",
    }
    assert safeguard.has_completed_status([unrelated, pending]) is None
    assert safeguard.has_completed_status([unrelated, pending, passed]) == {
        "state": "success",
        "target_url": "https://example.com/comment/2",
    }
    assert safeguard.has_completed_status([failed, passed]) == {
        "state": "failure",
        "target_url": "https://example.com/comment/3",
    }


def test_render_comment_and_status_payload() -> None:
    finding = safeguard.BlockingFinding(
        rule="R1-no-prose-matching",
        file="omnigent/policies/builtins/safety.py",
        line=1163,
        evidence="Prompt regex classifies mutating vs read-only intent.",
        fix="Replace with explicit structured read-only tool flag.",
        reviewer="claude:test",
    )
    res = safeguard.SafeguardResult(
        verdict="fail",
        blocking=(finding,),
        summary="1 blocking issue.",
        reviewers=("claude:test",),
    )
    comment = safeguard.render_pr_comment(res, head_sha="1234567890abcdef")
    assert comment.startswith("## Omni v2 Polly Safeguard: BLOCKED (`1234567`)")
    assert "<!--" not in comment
    assert "## Blocking issues" in comment
    assert "R1-no-prose-matching" in comment

    payload = safeguard.status_payload(res, target_url="https://example.com/comment/1")
    assert payload["context"] == "Omni v2 Polly Safeguard"
    assert payload["state"] == "failure"
    assert payload["target_url"] == "https://example.com/comment/1"

    clean_payload = safeguard.status_payload(
        safeguard.SafeguardResult(verdict="pass", summary="Clean.", reviewers=("claude:test",))
    )
    assert clean_payload["state"] == "success"
    assert clean_payload["context"] == "Omni v2 Polly Safeguard"


def test_gateway_harness_config_uses_ci_gateway_base_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "omnigent.databricks_ai_gateway.DATABRICKS_TRUSTED_HOST_SUFFIXES", (".example.test",)
    )
    claude_env = safeguard.build_claude_env(
        {
            "GATEWAY_BASE_URL": "https://wkspc.example.test/serving-endpoints",
            "LLM_API_KEY": "sk-test-12345678",
        }
    )
    assert claude_env["ANTHROPIC_BASE_URL"] == "https://wkspc.example.test/ai-gateway/anthropic"
    assert claude_env["ANTHROPIC_AUTH_TOKEN"] == "sk-test-12345678"

    codex_toml = safeguard.build_codex_config_toml("https://wkspc.example.test/serving-endpoints")
    assert 'base_url = "https://wkspc.example.test/ai-gateway/codex/v1"' in codex_toml
    assert 'approval_policy = "never"' in codex_toml

    with pytest.raises(ValueError):
        safeguard.build_codex_config_toml("http://wkspc.example.test")


def test_assert_no_secret_leak_blocks_secret_in_output() -> None:
    env = {"LLM_API_KEY": "secret-token-value-12345"}
    safeguard.assert_no_secret_leak("Clean review comment.", env=env)
    with pytest.raises(RuntimeError, match="LLM_API_KEY"):
        safeguard.assert_no_secret_leak("Leaked secret-token-value-12345 here.", env=env)


def test_workflow_targets_omni_agents_v2_and_checks_out_trusted_base() -> None:
    workflow_path = (
        Path(__file__).resolve().parents[2] / ".github/workflows/omni-v2-polly-safeguard.yml"
    )
    workflow = yaml.safe_load(workflow_path.read_text(encoding="utf-8"))
    triggers = workflow[True]
    assert triggers["pull_request"]["branches"] == ["omni-agents-v2"]
    assert workflow["permissions"]["statuses"] == "write"
    assert workflow["permissions"]["pull-requests"] == "write"

    job = workflow["jobs"]["safeguard"]
    assert job["name"] == safeguard.STATUS_CONTEXT
    assert "!github.event.pull_request.draft" in job["if"]

    checkout = next(s for s in job["steps"] if "actions/checkout" in str(s.get("uses", "")))
    assert "head" not in str(checkout["with"]["ref"])
    assert "omni-agents-v2" in str(checkout["with"]["ref"])

    review_step = next(
        s for s in job["steps"] if s.get("name") == "Run Omni v2 Polly Safeguard review"
    )
    assert review_step["env"]["PYTHONPATH"] == "${{ github.workspace }}"


def test_reviewer_timeout_omits_command_argv(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import subprocess

    def _raise_timeout(*args: object, **kwargs: object) -> object:
        raise subprocess.TimeoutExpired(cmd=["claude", "-p", "HUGE_SECRET_PROMPT"], timeout=12)

    monkeypatch.setattr(safeguard.shutil, "which", lambda _name: "/usr/bin/fake")
    monkeypatch.setattr(safeguard.subprocess, "run", _raise_timeout)
    with pytest.raises(TimeoutError) as exc_info:
        safeguard.run_claude_reviewer(
            "HUGE_SECRET_PROMPT", cwd=tmp_path, model="test", timeout_s=12
        )
    assert str(exc_info.value) == "claude reviewer timed out after 12s"
    assert "HUGE_SECRET_PROMPT" not in str(exc_info.value)
