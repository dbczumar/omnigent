"""The per-repo attribution policy: what a commit or PR body may carry, and how it is stored."""

from __future__ import annotations

import logging
import uuid
from typing import Any

import pytest

from omnigent.errors import ErrorCode, OmnigentError
from omnigent.factory.repo_attribution import (
    REPO_ATTRIBUTION_MAX_REPOS,
    REPO_ATTRIBUTION_SETTING,
    RepoPolicy,
    commit_message,
    pr_body,
    repo_attribution_unreadable,
    repo_policies,
    repo_policy,
    validate_repo_attribution,
    violations,
)

REPO = "example-org/example-repo"
SIGNOFF = "Jane Example <jane@example.com>"
FORBIDDEN = ["Example Assistant", "@corp.example.com"]


def _policy(**changes: Any) -> RepoPolicy:
    fields: dict[str, Any] = {
        "repo": REPO,
        "public": True,
        "signoff": SIGNOFF,
        "forbidden_text": FORBIDDEN,
    }
    return RepoPolicy.model_validate({**fields, **changes})


def test_commit_and_pr_text_built_to_a_public_policy_has_no_violations() -> None:
    policy = _policy()
    message = commit_message(policy, "Fix the parser", "Handle empty input.")
    assert message == (
        "Fix the parser\n\nHandle empty input.\n\nSigned-off-by: Jane Example <jane@example.com>\n"
    )
    assert violations(policy, message, kind="commit") == []
    assert violations(policy, pr_body("Handles empty input.\n\nTests added."), kind="pr") == []


def test_allowed_trailers_follow_the_sign_off_and_pass() -> None:
    reviewed = "Reviewed-by: Sam Example <sam@example.com>"
    policy = _policy(allowed_trailers=[reviewed])
    message = commit_message(policy, "Fix the parser", "")
    assert message.endswith(f"Signed-off-by: {SIGNOFF}\n{reviewed}\n")
    assert violations(policy, message, kind="commit") == []


@pytest.mark.parametrize(
    "trailer",
    [
        "Co-authored-by: Pat Example <no-reply@example.com>",
        "Signed-off-by: Sam Example <sam@example.com>",
    ],
)
def test_a_trailer_the_policy_does_not_allow_is_reported(trailer: str) -> None:
    policy = _policy()
    text = f"Fix the parser\n\nHandle empty input.\n\nSigned-off-by: {SIGNOFF}\n{trailer}\n"
    problems = violations(policy, text, kind="commit")
    assert len(problems) == 1
    assert trailer in problems[0] and REPO in problems[0]


def test_trailer_keys_are_case_insensitive_but_values_must_match() -> None:
    policy = _policy()
    same_key_other_case = f"signed-off-by: {SIGNOFF}"
    assert violations(policy, f"Fix\n\nBody.\n\n{same_key_other_case}\n", kind="commit") == []
    other_value = "signed-off-by: Jane Example <jane@other.example.com>"
    problems = violations(policy, f"Fix\n\nBody.\n\n{other_value}\n", kind="commit")
    assert problems == [
        f'commit message for {REPO} has a trailer the policy does not allow: "{other_value}"',
        f'commit message for {REPO} lacks "Signed-off-by: {SIGNOFF}"',
    ]


def test_forbidden_text_in_a_pr_body_is_reported_on_its_line() -> None:
    policy = _policy()
    body = pr_body("Fix parsing.\n\nThis pull request was written by example assistant.")
    problems = violations(policy, body, kind="pr")
    assert len(problems) == 1
    assert "Example Assistant" in problems[0]
    assert "written by example assistant." in problems[0]


def test_forbidden_text_in_a_commit_message_is_reported() -> None:
    policy = _policy()
    message = commit_message(policy, "Fix parsing", "Reviewed via bot@corp.example.com.")
    problems = violations(policy, message, kind="commit")
    assert len(problems) == 1 and "@corp.example.com" in problems[0]


def test_a_public_commit_with_no_sign_off_identity_reports_only_that() -> None:
    policy = _policy(signoff=None)
    message = commit_message(policy, "Fix the parser", "Handle empty input.")
    assert violations(policy, message, kind="commit") == [
        f"no sign-off identity is set for {REPO}"
    ]
    # A PR body carries no sign-off, so a missing identity is only a commit problem.
    assert violations(policy, pr_body("Handles empty input."), kind="pr") == []


def test_a_private_repo_gets_no_trailer_check_but_keeps_forbidden_text() -> None:
    policy = _policy(public=False, signoff=None)
    text = "Fix the parser\n\nBody.\n\nCo-authored-by: Pat Example <no-reply@example.com>\n"
    assert violations(policy, text, kind="commit") == []
    problems = violations(policy, "Fix the parser\n\nExample Assistant wrote this.", kind="commit")
    assert len(problems) == 1 and "Example Assistant" in problems[0]


def test_a_commit_subject_is_never_read_as_a_trailer() -> None:
    policy = _policy()
    message = commit_message(policy, "Fix: the parser", "")
    assert violations(policy, message, kind="commit") == []


def test_a_final_paragraph_of_prose_is_not_read_as_trailers() -> None:
    policy = _policy()
    body = "Note: the old flag still works.\nIt goes away next release."
    assert violations(policy, f"## Summary\n\nChanged the parser.\n\n{body}\n", kind="pr") == []


def test_a_trailer_block_with_a_stray_trailer_is_still_reported() -> None:
    policy = _policy()
    message = commit_message(policy, "Fix the parser", "Body.").rstrip("\n")
    message += "\nCo-authored-by: Sam Example <sam@example.com>\n"
    assert violations(policy, message, kind="commit") == [
        f"commit message for {REPO} has a trailer the policy does not allow: "
        '"Co-authored-by: Sam Example <sam@example.com>"'
    ]


def test_the_repo_policy_is_found_case_insensitively_and_a_missing_one_is_none() -> None:
    settings = {REPO_ATTRIBUTION_SETTING: {"repos": [_policy().model_dump(mode="json")]}}
    assert repo_policy(settings, REPO.upper()) == _policy()
    assert repo_policy(settings, "example-org/other-repo") is None
    assert repo_policy({}, REPO) is None


@pytest.mark.parametrize("stored", ["oops", {"repos": "x"}, {"repos": [{"repo": "bad"}]}])
def test_an_invalid_stored_document_reads_as_unset(stored: object) -> None:
    settings = {REPO_ATTRIBUTION_SETTING: stored}
    assert repo_policies(settings) == ()
    assert repo_policy(settings, REPO) is None


def test_an_invalid_stored_document_is_logged_once_and_never_breaks_a_read(
    caplog: pytest.LogCaptureFixture,
) -> None:
    stored = {"repos": [], "unexpected": uuid.uuid4().hex}
    with caplog.at_level(logging.WARNING):
        assert repo_policies({REPO_ATTRIBUTION_SETTING: stored}) == ()
    assert "Ignoring invalid repo_attribution setting" in caplog.text


@pytest.mark.parametrize(
    "entry",
    [
        {"repo": "no-slash", "public": True},
        {"repo": "-leading/owner", "public": True},
        {"repo": "example-org/example repo", "public": True},
        {"repo": REPO, "public": "yes"},
        {"repo": REPO, "public": True, "signoff": "Jane Example"},
        {"repo": REPO, "public": True, "signoff": " Jane <jane@example.com>"},
        {"repo": REPO, "public": True, "signoff": "Jane <jane@example.com> extra"},
        {"repo": REPO, "public": True, "allowed_trailers": ["not a trailer"]},
        {"repo": REPO, "public": True, "allowed_trailers": ["Key: value\nKey2: v"]},
        {"repo": REPO, "public": True, "forbidden_text": [""]},
        {"repo": REPO, "public": True, "forbidden_text": ["x" * 101]},
        {"repo": REPO, "public": True, "forbidden_text": ["line\nbreak"]},
        {"repo": REPO, "public": True, "forbidden_text": ["term"] * 11},
        {"repo": REPO, "public": True, "unknown": 1},
    ],
)
def test_a_bad_entry_is_refused_on_write(entry: dict[str, Any]) -> None:
    with pytest.raises(OmnigentError) as refused:
        validate_repo_attribution({"repos": [entry]})
    assert refused.value.code == ErrorCode.INVALID_INPUT


def test_a_well_formed_document_is_stored_in_full() -> None:
    document = validate_repo_attribution(
        {
            "repos": [
                {
                    "repo": REPO,
                    "public": True,
                    "signoff": SIGNOFF,
                    "allowed_trailers": ["Reviewed-by: Sam Example <sam@example.com>"],
                    "forbidden_text": FORBIDDEN,
                },
                {"repo": "example-org/private-repo", "public": False},
            ]
        }
    ).document()
    assert document["repos"][1] == {
        "repo": "example-org/private-repo",
        "public": False,
        "signoff": None,
        "allowed_trailers": [],
        "forbidden_text": [],
    }


def test_a_repo_is_listed_once_whatever_its_case() -> None:
    with pytest.raises(OmnigentError):
        validate_repo_attribution(
            {
                "repos": [
                    {"repo": REPO, "public": True},
                    {"repo": REPO.upper(), "public": False},
                ]
            }
        )


def test_the_repo_count_is_bounded() -> None:
    repos = [
        {"repo": f"example-org/repo-{index}", "public": False}
        for index in range(REPO_ATTRIBUTION_MAX_REPOS + 1)
    ]
    with pytest.raises(OmnigentError):
        validate_repo_attribution({"repos": repos})
    validate_repo_attribution({"repos": repos[:REPO_ATTRIBUTION_MAX_REPOS]})


def test_the_stored_size_is_bounded() -> None:
    crowded = [
        {
            "repo": f"example-org/repo-{index}",
            "public": True,
            "signoff": SIGNOFF,
            "allowed_trailers": [f"Reviewed-by-{n}: " + "x" * 180 for n in range(5)],
            "forbidden_text": ["y" * 100] * 10,
        }
        for index in range(REPO_ATTRIBUTION_MAX_REPOS)
    ]
    with pytest.raises(OmnigentError) as refused:
        validate_repo_attribution({"repos": crowded})
    assert refused.value.code == ErrorCode.INVALID_INPUT


def test_a_public_commit_missing_the_sign_off_is_reported() -> None:
    message = "Fix the parser\n\nHandle empty input.\n"
    assert violations(_policy(), message, kind="commit") == [
        f'commit message for {REPO} lacks "Signed-off-by: {SIGNOFF}"'
    ]


def test_a_trailer_appended_with_no_blank_line_is_reported() -> None:
    message = f"Fix the parser\n\nHandle empty input.\nSigned-off-by: {SIGNOFF}\n"
    message += "Co-authored-by: Example Bot <bot@example.com>\n"
    assert violations(_policy(), message, kind="commit") == [
        f"commit message for {REPO} has a trailer the policy does not allow: "
        '"Co-authored-by: Example Bot <bot@example.com>"'
    ]


@pytest.mark.parametrize(
    "trailer",
    [
        "Co-authored-by:Example Bot <bot@example.com>",
        "Co-authored-by : Example Bot <bot@example.com>",
        "  Co-authored-by: Example Bot <bot@example.com>",
    ],
)
def test_a_loosely_spaced_trailer_is_reported(trailer: str) -> None:
    message = commit_message(_policy(), "Fix the parser", f"Body.\n\n{trailer}")
    problems = violations(_policy(), message, kind="commit")
    assert problems == [
        f"commit message for {REPO} has a trailer the policy does not allow: "
        '"Co-authored-by: Example Bot <bot@example.com>"'
    ]


def test_a_folded_trailer_is_read_whole() -> None:
    message = commit_message(_policy(), "Fix the parser", "Body.").rstrip("\n")
    message += "\nCo-authored-by: Example Bot\n <bot@example.com>\n"
    assert violations(_policy(), message, kind="commit") == [
        f"commit message for {REPO} has a trailer the policy does not allow: "
        '"Co-authored-by: Example Bot <bot@example.com>"'
    ]


def test_a_folded_sign_off_still_counts_as_the_sign_off() -> None:
    name, email = SIGNOFF.split(" <")
    message = f"Fix the parser\n\nBody.\n\nSigned-off-by: {name}\n  <{email}\n"
    assert violations(_policy(), message, kind="commit") == []


@pytest.mark.parametrize("prose", ["Testing: ran the parser suite.", "Note: see the docs."])
def test_pr_prose_that_looks_like_a_key_is_not_flagged(prose: str) -> None:
    body = pr_body(f"## Summary\n\nChanged the parser.\n\n{prose}")
    assert violations(_policy(), body, kind="pr") == []


def test_a_co_author_line_anywhere_in_a_public_pr_body_is_reported() -> None:
    body = pr_body(
        "Changed the parser.\n\nCo-authored-by: Example Bot <bot@example.com>\n\nThanks."
    )
    assert violations(_policy(), body, kind="pr") == [
        f"PR body for {REPO} has a trailer the policy does not allow: "
        '"Co-authored-by: Example Bot <bot@example.com>"'
    ]


def test_a_private_repo_gets_only_the_forbidden_text_check() -> None:
    policy = _policy(public=False)
    message = "Fix\n\nCo-authored-by: Example Bot <bot@example.com>\n"
    assert violations(policy, message, kind="commit") == []


@pytest.mark.parametrize(
    "change",
    [
        {"signoff": "Example Assistant <jane@example.com>"},
        {"allowed_trailers": ["Co-authored-by: Pat <pat@corp.example.com>"]},
    ],
)
def test_a_policy_whose_own_lines_contain_forbidden_text_is_refused(change: dict) -> None:
    stored = {"repos": [{**_policy().model_dump(mode="json"), **change}]}
    with pytest.raises(OmnigentError, match="contains forbidden text"):
        validate_repo_attribution(stored)


def test_a_public_policy_with_no_sign_off_can_be_stored() -> None:
    stored = {"repos": [_policy(signoff=None).model_dump(mode="json")]}
    assert validate_repo_attribution(stored).repos[0].signoff is None


@pytest.mark.parametrize("stored", ["oops", {"repos": [{"repo": "bad"}]}])
def test_an_invalid_stored_document_is_unreadable(stored: object) -> None:
    assert repo_attribution_unreadable({REPO_ATTRIBUTION_SETTING: stored})


def test_an_unset_or_valid_document_is_readable() -> None:
    assert not repo_attribution_unreadable({})
    stored = {"repos": [_policy().model_dump(mode="json")]}
    assert not repo_attribution_unreadable({REPO_ATTRIBUTION_SETTING: stored})


@pytest.mark.parametrize(
    "trailer", ["Assisted-by: Example Bot <bot@example.com>", "Generated-with: Example Bot"]
)
def test_an_unlisted_trailer_in_a_public_commit_trailer_block_is_reported(trailer: str) -> None:
    message = commit_message(_policy(), "Fix the parser", "Body.").rstrip("\n") + f"\n{trailer}\n"
    assert violations(_policy(), message, kind="commit") == [
        f'commit message for {REPO} has a trailer the policy does not allow: "{trailer}"'
    ]


def test_any_by_trailer_in_a_public_pr_body_is_reported() -> None:
    body = pr_body("Changed the parser.\n\nAssisted-by: Example Bot\n\nThanks.")
    assert len(violations(_policy(), body, kind="pr")) == 1


def test_a_trailer_on_a_crlf_line_is_still_read() -> None:
    message = (
        f"Fix\r\n\r\nBody.\r\n\r\nSigned-off-by: {SIGNOFF}\r\nCo-authored-by: Bot <b@x.io>\r\n"
    )
    assert violations(_policy(), message, kind="commit") == [
        f"commit message for {REPO} has a trailer the policy does not allow: "
        '"Co-authored-by: Bot <b@x.io>"'
    ]


@pytest.mark.parametrize(
    "change",
    [
        {"signoff": "Jane  Example <jane@example.com>"},
        {"signoff": "Jane\tExample <jane@example.com>"},
        {"allowed_trailers": ["Reviewed-by: A <a@b.io>\u2028Co-authored-by: Bot <c@d.io>"]},
        {"allowed_trailers": ["Reviewed-by: A  B <a@b.io>"]},
    ],
)
def test_a_sign_off_or_trailer_with_odd_whitespace_is_refused(change: dict) -> None:
    with pytest.raises(Exception, match="must"):
        _policy(**change)


def test_every_line_built_for_a_policy_passes_its_own_check() -> None:
    policy = _policy(allowed_trailers=["Reviewed-by: Pat Example <pat@example.com>"])
    message = commit_message(policy, "Fix the parser", "Body.")
    assert violations(policy, message, kind="commit") == []
