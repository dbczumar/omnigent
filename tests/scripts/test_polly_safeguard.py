"""Unit tests for the Polly-style blocking PR safeguard reviewer."""

from __future__ import annotations

import pytest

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


def test_has_reviewed_sha_dedupes_exact_header_only() -> None:
    sha = "abcdef1234567890"
    quoted = {
        "html_url": "https://example.com/1",
        "body": f"Someone quoted:\n{safeguard.BOT_MARKER}\n{safeguard.sha_marker(sha)}\n",
    }
    real = {
        "html_url": "https://example.com/2",
        "body": f"{safeguard.BOT_MARKER}\n{safeguard.sha_marker(sha)}\n## Review\n",
    }
    assert safeguard.has_reviewed_sha([quoted], sha) is None
    assert safeguard.has_reviewed_sha([quoted, real], sha) == "https://example.com/2"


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
    assert comment.startswith(
        f"{safeguard.BOT_MARKER}\n{safeguard.sha_marker('1234567890abcdef')}"
    )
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
