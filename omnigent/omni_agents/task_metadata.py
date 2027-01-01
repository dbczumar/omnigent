"""Task metadata: source attribution, curated deliverables, priority and target dates."""

from __future__ import annotations

import math
import time
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from urllib.parse import urlsplit

_LABEL_MAX_CHARS = 200
_URL_MAX_CHARS = 2048
_SECONDS_PER_DAY = 86_400
# 9999-12-31T23:59:59Z; larger epochs overflow downstream 64-bit or timestamp math.
_MAX_TARGET_EPOCH_SECONDS = 253_402_300_799
_SCRATCH_DIR_SEGMENTS = frozenset(
    {
        "tmp",
        "temp",
        "scratch",
        ".git",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        "node_modules",
        ".venv",
    }
)
_SCRATCH_FILE_SUFFIXES = (".tmp", ".bak", ".swp", ".pyc", ".log", ".orig", "~")
_SCRATCH_FILE_NAMES = frozenset({".ds_store", ".coverage", "tmp"})
_ALLOWED_URL_SCHEMES = frozenset({"http", "https"})
# Whitespace, controls, and invisible format characters (e.g. U+200B) have no place in a link.
_UNSAFE_URL_CATEGORIES = frozenset({"Cc", "Cf", "Zs", "Zl", "Zp"})
_UNSAFE_PATH_CATEGORIES = frozenset({"Cc", "Cf"})


class TaskSourceKind(StrEnum):
    CHAT = "chat"
    SLACK = "slack"
    GITHUB_PR = "github_pr"
    GITHUB_ISSUE = "github_issue"
    PAGERDUTY = "pagerduty"
    DOC = "doc"
    AUTOMATION = "automation"
    EMAIL = "email"
    OTHER = "other"


def _has_category(text: str, categories: frozenset[str]) -> bool:
    return any(unicodedata.category(ch) in categories for ch in text)


def _is_valid_hostname(host: str) -> bool:
    if ":" in host:
        # IPv6 literal; urlsplit has already removed the brackets.
        return all(ch in "0123456789abcdefABCDEF:." for ch in host)
    labels = host.rstrip(".").split(".")
    return all(
        label and label.isascii() and all(ch.isalnum() or ch == "-" for ch in label)
        for label in labels
    )


def _validate_http_url(url: str) -> str:
    if len(url) > _URL_MAX_CHARS:
        raise ValueError(f"Source URL must be at most {_URL_MAX_CHARS} characters")
    if _has_category(url, _UNSAFE_URL_CATEGORIES):
        raise ValueError(
            "Source URL must not contain whitespace, control, or invisible characters"
        )
    parts = urlsplit(url)
    if parts.scheme.lower() not in _ALLOWED_URL_SCHEMES:
        raise ValueError(f"Source URL must use http or https, got scheme {parts.scheme!r}")
    if parts.username is not None or parts.password is not None:
        raise ValueError("Source URL must not include credentials")
    host = parts.hostname
    if not host or not _is_valid_hostname(host):
        raise ValueError("Source URL must include a valid host")
    try:
        # The port property is what raises for out-of-range or non-numeric ports.
        _ = parts.port
    except ValueError as exc:
        raise ValueError("Source URL has an invalid port") from exc
    return url


@dataclass(frozen=True)
class TaskSourceLink:
    """Where a task came from, shown as an attribution link."""

    kind: TaskSourceKind
    label: str
    url: str | None = None
    external_id: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.label, str):
            raise ValueError("Source label must be a string")
        label = self.label.strip()
        if not 1 <= len(label) <= _LABEL_MAX_CHARS:
            raise ValueError(f"Source label must be 1..{_LABEL_MAX_CHARS} characters")
        object.__setattr__(self, "label", label)
        object.__setattr__(self, "kind", TaskSourceKind(self.kind))

        if self.url is not None:
            object.__setattr__(self, "url", _validate_http_url(self.url))

        if self.external_id is not None:
            external_id = self.external_id.strip() or None
            object.__setattr__(self, "external_id", external_id)

    def to_dict(self) -> dict[str, str | None]:
        return {
            "kind": self.kind.value,
            "label": self.label,
            "url": self.url,
            "external_id": self.external_id,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> TaskSourceLink:
        kind = data.get("kind")
        label = data.get("label")
        url = data.get("url")
        external_id = data.get("external_id")
        if not isinstance(kind, str):
            raise ValueError("Source 'kind' must be a string")
        if not isinstance(label, str):
            raise ValueError("Source 'label' must be a string")
        if url is not None and not isinstance(url, str):
            raise ValueError("Source 'url' must be a string or null")
        if external_id is not None and not isinstance(external_id, str):
            raise ValueError("Source 'external_id' must be a string or null")
        return cls(
            kind=TaskSourceKind(kind),
            label=label,
            url=url,
            external_id=external_id,
        )


class DeliverableKind(StrEnum):
    DOCUMENT = "document"
    CODE = "code"
    REPORT = "report"
    DASHBOARD = "dashboard"
    PULL_REQUEST = "pull_request"
    ARTIFACT = "artifact"
    OTHER = "other"


def _validate_deliverable_path(path: str) -> None:
    if _has_category(path, _UNSAFE_PATH_CATEGORIES) or "\r" in path or "\n" in path:
        raise ValueError("Deliverable path must not contain control or invisible characters")


@dataclass(frozen=True)
class CuratedDeliverable:
    """A user-facing output of a task, such as a document, PR, or dashboard."""

    title: str
    path_or_url: str
    kind: DeliverableKind
    summary: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.title, str):
            raise ValueError("Deliverable title must be a string")
        if not isinstance(self.path_or_url, str):
            raise ValueError("Deliverable path_or_url must be a string")
        title = self.title.strip()
        path_or_url = self.path_or_url.strip()
        if not title:
            raise ValueError("Deliverable title must not be empty")
        if not path_or_url:
            raise ValueError("Deliverable path_or_url must not be empty")

        # A scheme longer than one letter marks a URL. Single letters are Windows drive paths.
        if len(urlsplit(path_or_url).scheme) > 1:
            path_or_url = _validate_http_url(path_or_url)
        else:
            _validate_deliverable_path(path_or_url)

        object.__setattr__(self, "title", title)
        object.__setattr__(self, "path_or_url", path_or_url)
        object.__setattr__(self, "kind", DeliverableKind(self.kind))
        if self.summary is not None:
            if not isinstance(self.summary, str):
                raise ValueError("Deliverable summary must be a string or None")
            object.__setattr__(self, "summary", self.summary.strip() or None)

    def to_dict(self) -> dict[str, str | None]:
        return {
            "title": self.title,
            "path_or_url": self.path_or_url,
            "kind": self.kind.value,
            "summary": self.summary,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> CuratedDeliverable:
        title = data.get("title")
        path_or_url = data.get("path_or_url")
        kind = data.get("kind")
        summary = data.get("summary")
        if not isinstance(title, str):
            raise ValueError("Deliverable 'title' must be a string")
        if not isinstance(path_or_url, str):
            raise ValueError("Deliverable 'path_or_url' must be a string")
        if not isinstance(kind, str):
            raise ValueError("Deliverable 'kind' must be a string")
        if summary is not None and not isinstance(summary, str):
            raise ValueError("Deliverable 'summary' must be a string or null")
        return cls(
            title=title,
            path_or_url=path_or_url,
            kind=DeliverableKind(kind),
            summary=summary,
        )


def _normalize_path_or_url(path_or_url: str) -> str:
    normalized = path_or_url.strip().replace("\\", "/")
    while normalized.startswith("./"):
        normalized = normalized[2:]
    return normalized.rstrip("/") or normalized


def is_scratch_artifact(path_or_url: str) -> bool:
    """Return True for temp, cache, build, and editor noise rather than a deliverable."""
    normalized = _normalize_path_or_url(path_or_url).lower()
    if normalized.startswith(("http://", "https://")):
        # Only the path identifies a file; the host and query must not mark it as scratch.
        normalized = urlsplit(normalized).path
    segments = [segment for segment in normalized.split("/") if segment]
    if not segments:
        return False

    basename = segments[-1]
    if basename in _SCRATCH_FILE_NAMES or basename.endswith(_SCRATCH_FILE_SUFFIXES):
        return True
    directories = segments[:-1]
    return any(segment in _SCRATCH_DIR_SEGMENTS for segment in directories)


def curate_task_deliverables(
    items: Sequence[CuratedDeliverable], *, max_items: int = 20
) -> tuple[CuratedDeliverable, ...]:
    """Drop scratch files and duplicates, keep input order, and cap the count."""
    if max_items < 0:
        raise ValueError("max_items must be non-negative")

    curated: list[CuratedDeliverable] = []
    seen: set[str] = set()
    for item in items:
        if len(curated) >= max_items:
            break
        if is_scratch_artifact(item.path_or_url):
            continue
        key = _normalize_path_or_url(item.path_or_url)
        if key in seen:
            continue
        seen.add(key)
        curated.append(item)
    return tuple(curated)


class TaskPriority(StrEnum):
    URGENT = "urgent"
    HIGH = "high"
    NORMAL = "normal"
    LOW = "low"


_PRIORITY_SORT_KEYS: Mapping[TaskPriority, int] = {
    TaskPriority.URGENT: 0,
    TaskPriority.HIGH: 1,
    TaskPriority.NORMAL: 2,
    TaskPriority.LOW: 3,
}


def priority_sort_key(priority: TaskPriority) -> int:
    """Lower sorts first, so ``sorted(..., key=priority_sort_key)`` puts urgent work on top."""
    return _PRIORITY_SORT_KEYS[priority]


def _checked_epoch(epoch: int) -> int:
    if epoch < 0:
        raise ValueError("Target date must not be before 1970-01-01")
    if epoch > _MAX_TARGET_EPOCH_SECONDS:
        raise ValueError("Target date must not be after 9999-12-31T23:59:59Z")
    return epoch


def _parse_date_string(value: str) -> int:
    if not value.isascii():
        raise ValueError(f"Target date {value!r} must use ASCII digits and separators")

    if len(value) == 10 and value[4] == "-" and value[7] == "-":
        try:
            day = datetime.strptime(value, "%Y-%m-%d").replace(tzinfo=UTC)
        except ValueError as exc:
            raise ValueError(f"Invalid target date {value!r}: {exc}") from exc
        # A date-only target is due at the end of its UTC day, so it is not overdue that day.
        return _checked_epoch(math.floor(day.timestamp()) + _SECONDS_PER_DAY - 1)

    try:
        moment = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(
            f"Target date {value!r} must be YYYY-MM-DD or an ISO-8601 datetime with a timezone"
        ) from exc
    if moment.tzinfo is None:
        raise ValueError(f"Target datetime {value!r} must include a timezone offset")
    return _checked_epoch(math.floor(moment.timestamp()))


def parse_target_date(value: int | str | None) -> int | None:
    """Parse a target date into epoch seconds, or None when unset.

    Accepts epoch seconds in 0..253402300799 (9999-12-31T23:59:59Z), ``YYYY-MM-DD``
    (end of that UTC day), or a timezone-aware ISO-8601 datetime. Booleans are rejected
    even though they are ints.
    """
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError("Target date must not be a boolean")
    if isinstance(value, int):
        if value < 0:
            raise ValueError("Target date epoch seconds must be non-negative")
        if value > _MAX_TARGET_EPOCH_SECONDS:
            raise ValueError("Target date must not be after 9999-12-31T23:59:59Z")
        return value
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return None
        return _parse_date_string(stripped)
    raise ValueError(f"Unsupported target date type: {type(value).__name__}")


def is_target_date_overdue(target_date: int | None, *, now: int | None = None) -> bool:
    if target_date is None:
        return False
    current = int(time.time()) if now is None else now
    return target_date < current


def days_until_target_date(target_date: int | None, *, now: int | None = None) -> int | None:
    """Whole days until the target, floored (negative once overdue)."""
    if target_date is None:
        return None
    current = int(time.time()) if now is None else now
    return (target_date - current) // _SECONDS_PER_DAY
