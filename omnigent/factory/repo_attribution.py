"""Per-repo attribution the project owner sets once for its agents' commits and PR bodies.

The policy only says what a commit message or PR body may carry, and checks text against
it. It never edits a harness's or organization's managed settings. A worker whose harness
adds a forbidden line raises one needs-human ask and holds.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections.abc import Mapping
from functools import lru_cache
from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    ValidationError,
    field_validator,
    model_validator,
)

from omnigent.errors import ErrorCode, OmnigentError

REPO_ATTRIBUTION_SETTING = "repo_attribution"
REPO_ATTRIBUTION_MAX_REPOS = 20
#: Largest stored document, in JSON characters. Repos at their per-entry limits would exceed it.
REPO_ATTRIBUTION_MAX_STORED = 12_000
MAX_ALLOWED_TRAILERS = 5
MAX_FORBIDDEN_TEXT = 10
SIGNOFF_MAX_CHARS = 200
TRAILER_MAX_CHARS = 200
FORBIDDEN_TEXT_MAX_CHARS = 100

_logger = logging.getLogger(__name__)
_REPO = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}")
_SIGNOFF = re.compile(r"(?P<name>[^<>\r\n]+) <(?P<email>[^\s<>@]+@[^\s<>@]+)>")
# A git trailer line: ``Key: value``, with the key a word and the value on the same line.
_TRAILER = re.compile(r"(?P<key>[A-Za-z][A-Za-z0-9-]*): (?P<value>\S.*)")
# Any line git or GitHub may read as a trailer, wherever it sits and however it's spaced.
_LOOSE_TRAILER = re.compile(r"\s*(?P<key>[A-Za-z][A-Za-z0-9-]*)\s*:\s*(?P<value>.*)")
# Trailers that credit a person or tool. Other ``Word: text`` lines are prose.
_ATTRIBUTION_KEYS = frozenset(
    {
        "co-authored-by",
        "signed-off-by",
        "acked-by",
        "helped-by",
        "reported-by",
        "reviewed-by",
        "suggested-by",
        "tested-by",
    }
)


def _single_spaced(text: str) -> bool:
    """No leading, trailing or repeated whitespace and no line breaks of any kind, so the
    stored line matches what :func:`violations` reads back from a message."""
    return text == " ".join(text.split())


def _is_attribution_key(key: str) -> bool:
    folded = key.casefold()
    return folded in _ATTRIBUTION_KEYS or folded.endswith("-by")


class RepoPolicy(BaseModel):
    """One repo's attribution rules, as its owner set them."""

    model_config = ConfigDict(extra="forbid")

    repo: str = Field(max_length=140)
    public: StrictBool
    signoff: str | None = Field(default=None, max_length=SIGNOFF_MAX_CHARS)
    allowed_trailers: list[str] = Field(default_factory=list, max_length=MAX_ALLOWED_TRAILERS)
    forbidden_text: list[str] = Field(default_factory=list, max_length=MAX_FORBIDDEN_TEXT)

    @field_validator("repo")
    @classmethod
    def _repo_shape(cls, value: str) -> str:
        if not _REPO.fullmatch(value):
            raise ValueError('must look like "owner/name"')
        return value

    @field_validator("signoff")
    @classmethod
    def _signoff_shape(cls, value: str | None) -> str | None:
        if value is None:
            return None
        match = _SIGNOFF.fullmatch(value)
        if match is None or not match["name"].strip() or not _single_spaced(value):
            raise ValueError('must look like "Name <email>"')
        return value

    @field_validator("allowed_trailers")
    @classmethod
    def _trailer_shape(cls, value: list[str]) -> list[str]:
        for trailer in value:
            if (
                len(trailer) > TRAILER_MAX_CHARS
                or not _single_spaced(trailer)
                or not _TRAILER.fullmatch(trailer)
            ):
                raise ValueError('each allowed trailer must be one "Key: value" line')
        return value

    @field_validator("forbidden_text")
    @classmethod
    def _forbidden_shape(cls, value: list[str]) -> list[str]:
        for text in value:
            if (
                not text.strip()
                or text != text.strip()
                or len(text) > FORBIDDEN_TEXT_MAX_CHARS
                or len(text.splitlines()) != 1
            ):
                raise ValueError("each forbidden text must be a short single line")
        return value


class RepoAttribution(BaseModel):
    """The stored setting: the owner's repos, each listed once."""

    model_config = ConfigDict(extra="forbid")

    repos: list[RepoPolicy] = Field(max_length=REPO_ATTRIBUTION_MAX_REPOS)

    @model_validator(mode="after")
    def _repos_are_distinct(self) -> RepoAttribution:
        names = [policy.repo.casefold() for policy in self.repos]
        if len(set(names)) != len(names):
            raise ValueError("each repo may be listed once")
        for policy in self.repos:
            # Otherwise commit_message builds text violations rejects, and workers hold forever.
            if _forbidden_text_problems(policy, "\n".join(_policy_trailers(policy)), "policy"):
                raise ValueError(
                    f"{policy.repo}: the sign-off or an allowed trailer contains forbidden text"
                )
        return self

    def document(self) -> dict[str, Any]:
        return self.model_dump(mode="json")


def validate_repo_attribution(document: object) -> RepoAttribution:
    """*document* as the stored setting, checked for shape, repo count and stored size.

    :raises OmnigentError: ``INVALID_INPUT`` otherwise. The message names the field, not the value.
    """
    try:
        checked = RepoAttribution.model_validate(document)
    except ValidationError as error:
        first = error.errors()[0]
        location = ".".join(str(part) for part in first["loc"])
        raise OmnigentError(
            f"{REPO_ATTRIBUTION_SETTING} is invalid at {location}: {first['msg']}",
            code=ErrorCode.INVALID_INPUT,
        ) from None
    if len(json.dumps(checked.document(), sort_keys=True)) > REPO_ATTRIBUTION_MAX_STORED:
        raise OmnigentError(
            f"{REPO_ATTRIBUTION_SETTING} is too large; shorten its trailers or forbidden text",
            code=ErrorCode.INVALID_INPUT,
        )
    return checked


@lru_cache(maxsize=32)
def _log_invalid(fingerprint: str) -> None:
    _logger.warning(
        "Ignoring invalid %s setting (fingerprint %s)", REPO_ATTRIBUTION_SETTING, fingerprint
    )


def repo_policies(settings: Mapping[str, Any]) -> tuple[RepoPolicy, ...]:
    """The repos the stored policy covers, or none when it is unset or invalid.

    An invalid stored value is logged and read as unset, so a bad document never breaks a
    project read.
    """
    stored = settings.get(REPO_ATTRIBUTION_SETTING)
    if stored is None:
        return ()
    try:
        return tuple(validate_repo_attribution(stored).repos)
    except OmnigentError:
        digest = hashlib.sha256(json.dumps(stored, sort_keys=True, default=str).encode())
        _log_invalid(digest.hexdigest()[:16])
        return ()


def repo_attribution_unreadable(settings: Mapping[str, Any]) -> bool:
    """Whether a stored policy exists but can't be read, so workers can't know the rules."""
    stored = settings.get(REPO_ATTRIBUTION_SETTING)
    if stored is None:
        return False
    try:
        validate_repo_attribution(stored)
    except OmnigentError:
        return True
    return False


def repo_policy(settings: Mapping[str, Any], repo: str) -> RepoPolicy | None:
    """The policy for *repo*, compared case-insensitively, or ``None`` when it has none."""
    wanted = repo.casefold()
    return next(
        (policy for policy in repo_policies(settings) if policy.repo.casefold() == wanted),
        None,
    )


def _policy_trailers(policy: RepoPolicy) -> list[str]:
    """The trailer lines a commit for *policy* carries: the sign-off, then the allowed ones."""
    signoff = [f"Signed-off-by: {policy.signoff}"] if policy.signoff else []
    return [*signoff, *policy.allowed_trailers]


def commit_message(policy: RepoPolicy, subject: str, body: str) -> str:
    """A commit message with *subject* and *body*, then exactly *policy*'s trailers."""
    paragraphs = [subject.strip()]
    if body.strip():
        paragraphs.append(body.strip())
    trailers = _policy_trailers(policy)
    if trailers:
        paragraphs.append("\n".join(trailers))
    return "\n\n".join(paragraphs) + "\n"


def pr_body(body: str) -> str:
    """A PR body as written. PR bodies carry no sign-off, so no policy trailer is added;
    :func:`violations` is what checks it."""
    return body.strip() + "\n"


def _attribution_lines(text: str, kind: Literal["commit", "pr"]) -> list[tuple[str, str]]:
    """Every attribution trailer in *text* as (key as written, value), with folded continuation
    lines joined. An attribution key (Co-authored-by, any ``*-by`` and the like) counts
    wherever it sits; in a commit, so does every line of a final paragraph git reads as a
    trailer block. A commit's subject line never counts."""
    lines = [line.rstrip("\r") for line in text.strip().split("\n")]
    if kind == "commit":
        lines = lines[1:]
    block_start = len(lines)
    if kind == "commit":
        while block_start > 0 and lines[block_start - 1].strip():
            block_start -= 1
        block = lines[block_start:]
        if not block or not all(
            _LOOSE_TRAILER.fullmatch(line) or line[:1].isspace() for line in block
        ):
            block_start = len(lines)
    found: list[tuple[str, str]] = []
    for index, line in enumerate(lines):
        if line[:1].isspace() and index >= block_start:
            continue
        match = _LOOSE_TRAILER.fullmatch(line)
        if match is None or not (index >= block_start or _is_attribution_key(match["key"])):
            continue
        value = match["value"].strip()
        for follow in lines[index + 1 :]:
            if not follow[:1].isspace() or not follow.strip():
                break
            value = f"{value} {follow.strip()}"
        found.append((match["key"], " ".join(value.split())))
    return found


def violations(policy: RepoPolicy, text: str, *, kind: Literal["commit", "pr"]) -> list[str]:
    """Plain-language problems with *text* against *policy*; none means it complies.

    Forbidden text applies to every repo. On a public repo, every attribution trailer
    (Co-authored-by, Signed-off-by and the like, anywhere in the text) must be the sign-off
    or an allowed trailer, and a commit must carry the sign-off. Private repos get no
    trailer check.
    """
    label = "commit message" if kind == "commit" else "PR body"
    problems: list[str] = []
    if policy.public:
        if kind == "commit" and not policy.signoff:
            problems.append(f"no sign-off identity is set for {policy.repo}")
        allowed = {
            (match["key"].casefold(), match["value"].strip())
            for match in map(_TRAILER.fullmatch, _policy_trailers(policy))
            if match
        }
        found = _attribution_lines(text, kind)
        for key, value in found:
            if (key.casefold(), value) not in allowed:
                problems.append(
                    f"{label} for {policy.repo} has a trailer the policy does not allow: "
                    f'"{key}: {value}"'
                )
        signed = {(key.casefold(), value) for key, value in found}
        if kind == "commit" and policy.signoff and ("signed-off-by", policy.signoff) not in signed:
            problems.append(
                f'commit message for {policy.repo} lacks "Signed-off-by: {policy.signoff}"'
            )
    return [*problems, *_forbidden_text_problems(policy, text, label)]


def _forbidden_text_problems(policy: RepoPolicy, text: str, label: str) -> list[str]:
    """One problem per forbidden term found in *text*, naming the first line it's on."""
    problems: list[str] = []
    lines = text.splitlines()
    for term in policy.forbidden_text:
        folded = term.casefold()
        hit = next((line for line in lines if folded in line.casefold()), None)
        if hit is not None:
            problems.append(
                f'{label} for {policy.repo} contains forbidden text "{term}" '
                f'in the line "{hit.strip()}"'
            )
    return problems
