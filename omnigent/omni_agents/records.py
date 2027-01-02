"""Row and record conversion, keyset cursors, and the bounded page scan for the store."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import asdict, fields
from enum import StrEnum
from typing import Any, TypeVar

from sqlalchemy import select
from sqlalchemy.orm import Session

from omnigent.db import omni_agents_models as codes
from omnigent.db.db_models import current_workspace_id
from omnigent.db.keyset import keyset_after
from omnigent.omni_agents.models import (
    ExecutionMode,
    HandoffState,
    NeedsYouItem,
    NeedsYouItemKind,
    NeedsYouStatus,
    NoticeActionKind,
    SystemicBanner,
    SystemNoticeKind,
    SystemNoticeSeverity,
    SystemNoticeStatus,
    TaskFormFactor,
    TaskLifecycleState,
    TaskPriority,
    TaskSourceKind,
    banner_action_link,
)

_T = TypeVar("_T")

MAX_PAGE_SIZE = 200
# Rows a filtered page may examine before it returns what it found and a cursor.
_SCAN_BUDGET = 5_000
_SCAN_BATCH = 200


class CapacityExceededError(ValueError):
    """A write would exceed a set the store caps so that it can read it whole."""


class Codec[E: StrEnum]:
    """Stable integer codes for one enum; refuses to load if they drift apart."""

    def __init__(self, table: dict[str, int], enum: type[E]) -> None:
        if set(table) != {member.value for member in enum}:
            raise RuntimeError(f"{enum.__name__} codes do not cover its members")
        self._encode = table
        self._decode = {code: enum(name) for name, code in table.items()}

    def encode(self, value: str) -> int:
        return self._encode[str(value)]

    def decode(self, code: int) -> E:
        return self._decode[code]

    def encode_opt(self, value: str | None) -> int | None:
        return None if value is None else self.encode(value)

    def decode_opt(self, code: int | None) -> E | None:
        return None if code is None else self.decode(code)


TASK_STATE = Codec(codes.TASK_STATE_CODES, TaskLifecycleState)
TASK_PRIORITY = Codec(codes.TASK_PRIORITY_CODES, TaskPriority)
HANDOFF_STATE = Codec(codes.HANDOFF_STATE_CODES, HandoffState)
NOTICE_STATUS = Codec(codes.SYSTEM_NOTICE_STATUS_CODES, SystemNoticeStatus)
ITEM_KIND = Codec(codes.NEEDS_YOU_ITEM_KIND_CODES, NeedsYouItemKind)
ITEM_STATUS = Codec(codes.NEEDS_YOU_STATUS_CODES, NeedsYouStatus)

# Enum-typed fields per record, so rows and records convert by field name.
TASK_CODECS: dict[str, Codec[Any]] = {
    "state": TASK_STATE,
    "priority": TASK_PRIORITY,
    "form_factor": Codec(codes.TASK_FORM_FACTOR_CODES, TaskFormFactor),
    "execution_mode": Codec(codes.EXECUTION_MODE_CODES, ExecutionMode),
    "source_kind": Codec(codes.TASK_SOURCE_KIND_CODES, TaskSourceKind),
}
HANDOFF_CODECS: dict[str, Codec[Any]] = {"state": HANDOFF_STATE}
NOTICE_CODECS: dict[str, Codec[Any]] = {
    "notice_kind": Codec(codes.SYSTEM_NOTICE_KIND_CODES, SystemNoticeKind),
    "severity": Codec(codes.SYSTEM_NOTICE_SEVERITY_CODES, SystemNoticeSeverity),
    "status": NOTICE_STATUS,
    "action_kind": Codec(codes.NOTICE_ACTION_KIND_CODES, NoticeActionKind),
}
ITEM_CODECS: dict[str, Codec[Any]] = {"item_kind": ITEM_KIND, "status": ITEM_STATUS}
# Record fields whose column has another name.
_RENAMES = {"metadata": "metadata_json", "options": "options_json", "answer": "answer_json"}
# Record fields held as hex text and stored as raw digest bytes.
_DIGEST_FIELDS = frozenset({"last_card_hash"})
# Columns a refresh of an existing row keeps.
IMMUTABLE_COLUMNS = frozenset({"workspace_id", "id", "created_at"})


def to_record(record_type: type[_T], row: Any, codecs_by_field: dict[str, Codec[Any]]) -> _T:
    """Build a typed record from an ORM row, decoding codes and digests."""
    values: dict[str, Any] = {}
    for record_field in fields(record_type):  # type: ignore[arg-type]
        value = getattr(row, _RENAMES.get(record_field.name, record_field.name))
        if record_field.name in codecs_by_field:
            value = codecs_by_field[record_field.name].decode_opt(value)
        elif record_field.name in _DIGEST_FIELDS and value is not None:
            value = bytes(value).hex()
        values[record_field.name] = value
    return record_type(**values)


def to_columns(record: Any, codecs_by_field: dict[str, Codec[Any]]) -> dict[str, Any]:
    """Map a typed record to its row's column values."""
    columns: dict[str, Any] = {}
    for name, value in asdict(record).items():
        if name in codecs_by_field:
            value = codecs_by_field[name].encode_opt(value)
        elif name in _DIGEST_FIELDS and value is not None:
            value = bytes.fromhex(value)
        columns[_RENAMES.get(name, name)] = value
    return columns


def apply_columns(row: Any, columns: dict[str, Any]) -> None:
    for column, value in columns.items():
        if column not in IMMUTABLE_COLUMNS:
            setattr(row, column, value)


def encode_cursor(sort_value: int, row_id: str) -> str:
    return f"{sort_value}:{row_id}"


def decode_cursor(cursor: str | None) -> tuple[int, str] | None:
    """Parse a cursor this module issued; anything else is a caller error."""
    if cursor is None:
        return None
    sort_value, separator, row_id = cursor.partition(":")
    if not separator or not sort_value.isdigit() or len(row_id) != 32:
        raise ValueError("invalid cursor")
    return int(sort_value), row_id


def normalized_tokens(text: str) -> set[str]:
    """The case-folded alphanumeric words of *text*."""
    return set("".join(ch if ch.isalnum() else " " for ch in text.casefold()).split())


def capped(session: Session, stmt: Any, cap: int, what: str) -> list[Any]:
    """Read a set the code caps on write, failing if it holds more than *cap* rows."""
    rows = list(session.scalars(stmt.limit(cap + 1)))
    if len(rows) > cap:
        raise CapacityExceededError(f"more than {cap} {what}")
    return rows


def scan_newest_first(
    session: Session,
    model: Any,
    sort_column: Any,
    filters: Sequence[Any],
    partitions: Sequence[Any],
    keep: Callable[[Any], bool],
    limit: int,
    cursor: str | None,
) -> tuple[list[Any], str | None]:
    """A newest-first keyset page over one index, filtered in Python within a read budget.

    Each partition is one equality filter (a state) on the same index; their
    newest rows merge into one order, so each read stays ``O(batch)``.

    :returns: The kept rows and the cursor to continue, or None when no rows remain.
    """
    if not 1 <= limit <= MAX_PAGE_SIZE:
        raise ValueError(f"limit must be between 1 and {MAX_PAGE_SIZE}")
    dialect = session.get_bind().dialect.name
    after = decode_cursor(cursor)
    batch = max(limit + 1, _SCAN_BATCH)
    key_name = sort_column.key
    found: list[Any] = []
    examined = 0
    while True:
        rows: list[Any] = []
        exhausted = True
        for partition in partitions:
            stmt = select(model).where(model.workspace_id == current_workspace_id(), *filters)
            if partition is not None:
                stmt = stmt.where(partition)
            if after is not None:
                stmt = stmt.where(
                    keyset_after(dialect, (sort_column, model.id), after, descending=True)
                )
            page = list(
                session.scalars(stmt.order_by(sort_column.desc(), model.id.desc()).limit(batch))
            )
            exhausted = exhausted and len(page) < batch
            rows.extend(page)
        rows.sort(key=lambda row: (getattr(row, key_name), row.id), reverse=True)
        for row in rows if exhausted else rows[:batch]:
            examined += 1
            after = (getattr(row, key_name), row.id)
            if keep(row):
                found.append(row)
                if len(found) > limit:
                    last = found[limit - 1]
                    return found[:limit], encode_cursor(getattr(last, key_name), last.id)
        if exhausted:
            return found, None
        if examined >= _SCAN_BUDGET and after is not None:
            return found, encode_cursor(*after)


def build_banner(group_key: str, members: list[NeedsYouItem], blocked: set[str]) -> SystemicBanner:
    """Collapse one group's open items and paused tasks into a single banner."""
    lead = next(
        (member for member in members if member.item_kind == NeedsYouItemKind.SYSTEMIC_BLOCKER),
        members[0],
    )
    affected = sorted(blocked | {m.task_id for m in members if m.task_id is not None})
    options = lead.options if isinstance(lead.options, dict) else {}
    action = options.get("action_kind")
    kind = options.get("notice_kind")
    try:
        resolved_action = NoticeActionKind(action) if action else None
    except ValueError:
        resolved_action = None
    try:
        resolved_kind = SystemNoticeKind(kind) if kind else None
    except ValueError:
        resolved_kind = None
    action_label, action_url = banner_action_link(resolved_action)
    return SystemicBanner(
        group_key=group_key,
        title=lead.title,
        message=lead.body,
        affected_task_ids=affected,
        affected_count=len(affected),
        item_ids=[member.id for member in members],
        action_kind=resolved_action,
        notice_kind=resolved_kind,
        action_label=action_label,
        action_url=action_url,
    )
