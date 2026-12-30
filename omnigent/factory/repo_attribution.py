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
        if match is None or not match["name"].strip() or match["name"] != match["name"].strip():
            raise ValueError('must look like "Name <email>"')
        return value

    @field_validator("allowed_trailers")
    @classmethod
    def _trailer_shape(cls, value: list[str]) -> list[str]:
        for trailer in value:
            if (
                len(trailer) > TRAILER_MAX_CHARS
                or trailer != trailer.strip()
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


def _trailer_identity(line: str) -> tuple[str, str] | None:
    """The key (case-insensitive) and exact value of a trailer line, or ``None`` if not one."""
    match = _TRAILER.fullmatch(line.strip())
    return (match["key"].casefold(), match["value"].strip()) if match else None


def _trailer_lines(text: str, kind: Literal["commit", "pr"]) -> list[str]:
    """The trailer lines of *text*'s final paragraph, when every line in it is a trailer, as
    git reads a trailer block; prose such as "Note: ..." stays prose. A commit's first
    paragraph is its subject, so it never counts."""
    paragraphs = [part for part in re.split(r"\n\s*\n", text.strip()) if part.strip()]
    if kind == "commit":
        paragraphs = paragraphs[1:]
    if not paragraphs:
        return []
    lines = [line.strip() for line in paragraphs[-1].splitlines() if line.strip()]
    return lines if all(_trailer_identity(line) is not None for line in lines) else []


def violations(policy: RepoPolicy, text: str, *, kind: Literal["commit", "pr"]) -> list[str]:
    """Plain-language problems with *text* against *policy*; none means it complies.

    Forbidden text applies to every repo. A public repo also gets the trailer check, and a
    public commit needs a sign-off identity set at all. Private repos get no trailer check.
    """
    label = "commit message" if kind == "commit" else "PR body"
    problems: list[str] = []
    if policy.public and kind == "commit" and not policy.signoff:
        problems.append(f"no sign-off identity is set for {policy.repo}")
    if policy.public:
        allowed = {_trailer_identity(line) for line in _policy_trailers(policy)}
        for line in _trailer_lines(text, kind):
            if _trailer_identity(line) not in allowed:
                problems.append(
                    f'{label} for {policy.repo} has a trailer the policy does not allow: "{line}"'
                )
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
