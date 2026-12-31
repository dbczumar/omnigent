"""Bounded storage for a project's tickets, their activity and linked sessions.

Every read names ``(workspace, project[, ticket])`` and is bounded by a limit and a
keyset cursor over the index that serves it, except the delivery outbox, which a
privileged worker reads across workspaces through ``ix_project_ticket_events_notification``.
Deletes run in bounded batches. The store holds no Factory rules (who may do what, or
what an event means); those belong to the Factory module.
"""

from __future__ import annotations

import functools
import hashlib
import heapq
import json
import logging
import re
import time
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import nullcontext
from dataclasses import dataclass, field, replace
from typing import Any, Generic, Literal, TypeVar, cast

from sqlalchemy import (
    LargeBinary,
    String,
    Table,
    and_,
    bindparam,
    case,
    delete,
    func,
    insert,
    inspect,
    literal,
    or_,
    select,
    text,
    tuple_,
    type_coerce,
    union_all,
    update,
)
from sqlalchemy.engine import CursorResult
from sqlalchemy.exc import IntegrityError, SQLAlchemyError, StatementError
from sqlalchemy.orm import Session, defer, undefer
from sqlalchemy.orm.attributes import set_committed_value

from omnigent.db.db_models import (
    PROJECT_TICKET_CHILDREN_MAX,
    PROJECT_TICKET_EVENT_PAYLOAD_MAX_STORED_BYTES,
    PROJECT_TICKET_REF_BYTES,
    SqlProject,
    SqlProjectIdentity,
    SqlProjectTicket,
    SqlProjectTicketCounter,
    SqlProjectTicketEvent,
    SqlProjectTicketSession,
    SqlUser,
    current_workspace_id,
)
from omnigent.db.envelope import (
    FACTORY_ENVELOPE_DOMAIN,
    EnvelopeCipherUnavailableError,
    EnvelopeDecodeError,
    EnvelopedJSON,
    EnvelopedText,
    EnvelopeSizeError,
    EnvelopeWorkspaceError,
    open_json_envelope_page,
    seal_envelope_values,
)
from omnigent.db.envelope_rows import (
    envelope_row_query,
    flush_envelope_rows,
    get_envelope_row,
    open_envelope_rows,
    open_envelope_rows_with_values,
    record_unreadable_row,
    select_envelope_rows,
)
from omnigent.db.keyset import keyset_after
from omnigent.db.utils import (
    get_or_create_engine,
    make_named_managed_session_maker,
    now_epoch,
    run_write_transaction,
)
from omnigent.entities import Project
from omnigent.factory.session_ids import UUID_SESSION_IDS, SessionIdCodec, public_session_id
from omnigent.factory.stages import STAGES_MAX
from omnigent.factory.ticket_kinds import is_kind_id, project_kinds
from omnigent.stores.project_store.sqlalchemy_store import project_entity
from omnigent.util.uuid import parse_uuid as parse_id

#: Stored event kind codes. Codes are stable; add new kinds at the end.
EVENT_KINDS: dict[str, int] = {
    "created": 0,
    "updated": 1,
    "comment": 2,
    "execution": 3,
    "output": 4,
    "ask": 5,
    "ticket_approval": 6,
}
_EVENT_KIND_NAMES = {code: name for name, code in EVENT_KINDS.items()}

#: Stored delivery states of an event, owned by the notification worker.
NOTIFICATION_PENDING = 0
NOTIFICATION_QUEUED = 1
NOTIFICATION_SKIPPED = 2
NOTIFICATION_DIGEST = 3
NOTIFICATION_AWAITING_WORKER = 4
NOTIFICATION_ESCALATED = 5
# A worker may answer during delivery; keep the handoff retryable until it settles.
NOTIFICATION_HANDOFF_PENDING = 6
NOTIFICATION_DIGEST_PENDING = 7
NOTIFICATION_BATCH_PENDING = 8
NOTIFICATION_SINGLETON_PENDING = 9
NOTIFICATION_ROUTER_PENDING = 10
HANDOFF_PAYLOAD_KEY = "notification_handoff"
#: Where an event's payload stores its actor's level cap (see :attr:`EventActor.level_cap`).
#: Only the store reads and writes it, so no reader of an event's payload sees it.
ACTOR_LEVEL_CAP_PAYLOAD_KEY = "actor_level_cap"
#: Set by the store alone on a label edit that leaves needs-human and the assignee unchanged.
#: An event written without it, such as by an older server, is not treated as routine.
LABEL_ROUTINE_PAYLOAD_KEY = "label_routine"
#: Set by the store alone on a label edit that raises needs-human (see
#: :func:`~omnigent.factory.asks.raises_ask`). Editing an already-waiting ticket's assignee
#: leaves it unset, so such an edit is not a new question for a person.
NEEDS_HUMAN_RAISED_PAYLOAD_KEY = "needs_human_raised"
#: Informational owner snapshot in the public event payload, independent of its author.
TICKET_OWNER_PAYLOAD_KEY = "ticket_owner_id"
# Readers must hide this key before digest workers begin writing frozen manifests.
BATCH_PAYLOAD_KEY = "notification_batch"
AGENT_MENTIONS_KEY = "agent_mentions_v1"
NOTICE_KEY = "undelivered_v1"
BATCH_TEXT_MAX_BYTES = 8192
#: Every delivery state. The outbox reads and writes only these, so an outbox read runs
#: at most one query for each of them.
NOTIFICATION_STATES = frozenset(
    {
        NOTIFICATION_PENDING,
        NOTIFICATION_QUEUED,
        NOTIFICATION_SKIPPED,
        NOTIFICATION_DIGEST,
        NOTIFICATION_AWAITING_WORKER,
        NOTIFICATION_ESCALATED,
        NOTIFICATION_HANDOFF_PENDING,
        NOTIFICATION_DIGEST_PENDING,
        NOTIFICATION_BATCH_PENDING,
        NOTIFICATION_SINGLETON_PENDING,
        NOTIFICATION_ROUTER_PENDING,
    }
)

# The activity watermark reads at most EVENT_PAGE_MAX primary keys.
ACTIVITY_COUNTER_MAX_EXECUTION_MS = 1000
# Each notification payload page contains at most OUTBOX_PAGE_MAX rows.
NOTIFICATION_PAGE_MAX_EXECUTION_MS = 1000
# Session membership checks use at most SESSION_PAGE_MAX primary keys.
SESSION_LOOKUP_MAX_EXECUTION_MS = 1000
CARD_SESSIONS_MAX = 3
# Totals are exact through this cap; one extra key records overflow.
CARD_AGENTS_TOTAL_MAX = 500
# Distinct board page sizes whose card statements stay built.
CARD_STATEMENT_CACHE_MAX = 16

#: Largest page each listing returns.
TICKET_PAGE_MAX = 100
TICKET_NUMBER_MAX = 999_999_999_999_999
TICKET_NUMBER_BACKFILL_MAX = 100
TICKET_NUMBER_BACKFILL_MAX_SECONDS = 1.0
EVENT_PAGE_MAX = 100
SESSION_PAGE_MAX = 100
#: Most links one :meth:`SqlAlchemyProjectTicketStore.session_ticket_links` read returns.
SESSION_LINKS_MAX = 1000
OUTBOX_PAGE_MAX = 32
#: Most activity events one ticket keeps; appends past it are refused.
TICKET_EVENT_CAP = 2000
#: The last events under the cap, kept for stage moves so a busy ticket can still move.
STAGE_MOVE_RESERVE = 100
#: Most related ticket ids one ticket records.
RELATED_IDS_MAX = 32
#: Most child tickets one parent orders.
CHILDREN_MAX = PROJECT_TICKET_CHILDREN_MAX
#: Most parents a child-placement check walks up, so a cycle is refused.
FAMILY_DEPTH_MAX = 16

#: Most tickets one bulk read takes: every ticket a full page relates to.
TICKET_READ_MAX = TICKET_PAGE_MAX * RELATED_IDS_MAX
#: Rows each delete transaction removes.
DELETE_BATCH = 200
#: The fields tickets filter on, each with its own index.
FILTER_FIELDS = ("owner", "kind")
#: The filter value that selects tickets without one (SQL NULL). No owner id is empty, so
#: it can't collide with a real value.
FILTER_NULL = ""
#: Most distinct values one lane listing reports; tickets without one are reported apart.
FILTER_LANES_MAX = 50
#: Most lanes one count call reads, each across the project's stages.
FILTER_COUNT_LANES_MAX = 8
#: MySQL collations that compare owner ids exactly: by code point, without padding.
EXACT_MYSQL_COLLATIONS = frozenset({"utf8mb4_0900_bin"})
#: How long a store trusts its last look at the owner column's collation, so a change to
#: the column, either way, takes effect within this long.
OWNER_COLLATION_TTL_SECONDS = 300.0
OWNER_ID_MAX_CHARS = 256

_ItemT = TypeVar("_ItemT")
_T = TypeVar("_T")
_logger = logging.getLogger(__name__)


class TicketStoreError(ValueError):
    """A ticket write the store refuses."""


class TicketEventCapError(TicketStoreError):
    """The ticket has no room for another event of this kind.

    Other events stop :data:`STAGE_MOVE_RESERVE` short of :data:`TICKET_EVENT_CAP`;
    stage moves may use the rest.
    """


class TicketValueTooLargeError(TicketStoreError):
    """A value exceeds its column's stored-size limit."""


class TicketNumberConflictError(TicketStoreError):
    """A ticket number collided with the database uniqueness invariant."""


class TicketNumberCorruptionError(TicketStoreError):
    """Stored ticket-number state violates the application invariant."""


class TicketProjectNotFoundError(TicketStoreError):
    """The parent project disappeared before the ticket write."""


class TicketParentNotFoundError(TicketStoreError):
    """The ticket a new ticket was to be filed under isn't on the project."""


class TicketNumberExhaustedError(TicketStoreError):
    """A project's permanent ticket-number range is exhausted."""


@dataclass(frozen=True)
class Page(Generic[_ItemT]):
    """One keyset page.

    :param items: The page's rows, in the listing's order.
    :param next_cursor: Pass it back as ``after`` for the next page; ``None`` on the last.
    """

    items: list[_ItemT]
    next_cursor: str | None = None


@dataclass(frozen=True)
class BatchCleanupProgress:
    """One bounded rollback-cleanup page in the current workspace and project."""

    scanned: int
    manifests: int
    next_cursor: str | None


@dataclass(frozen=True)
class DeleteProgress:
    """Tickets deleted by this call and whether project cleanup has another page."""

    deleted: int
    has_more: bool


@dataclass(frozen=True)
class TicketNumberBackfillProgress:
    """One committed, ordered page of legacy-ticket numbering work."""

    scanned: int
    assigned: int
    next_cursor: str | None


OwnerSelection = str | tuple[str, ...] | None


@dataclass(frozen=True)
class TicketFilter:
    """One indexed filter: a field of :data:`FILTER_FIELDS` and its stored value, or
    ``None`` for tickets without one."""

    field: str
    value: str | None
    values: tuple[str | None, ...] | None = None


@dataclass(frozen=True)
class FilterLanes:
    """One page of a filter's distinct values in index order, at most :data:`FILTER_LANES_MAX`.

    :param has_none: Whether some ticket has no value; reported on the last page only.
    :param has_more: Whether more values follow the last one listed.
    """

    values: list[str]
    has_none: bool
    has_more: bool


def ticket_filter(*, owner: OwnerSelection = None, kind: str | None = None) -> TicketFilter | None:
    """One indexed filter in its stored form; an empty value selects SQL NULL."""
    if owner is not None and kind is not None:
        raise TicketStoreError("give one indexed ticket filter")
    if kind is not None:
        if kind == FILTER_NULL:
            return TicketFilter("kind", None)
        if not is_kind_id(kind):
            raise TicketStoreError("kind is not a stored kind id")
        return TicketFilter("kind", kind)
    if owner is None:
        return None
    if isinstance(owner, tuple):
        if not owner:
            return None
        values = tuple(
            selected.value
            for value in sorted(set(owner))
            if (selected := ticket_filter(owner=value)) is not None
        )
        return (
            TicketFilter("owner", values[0])
            if len(values) == 1
            else TicketFilter("owner", None, values)
        )
    if owner == FILTER_NULL:
        return TicketFilter("owner", None)
    # The writer's own projection, so a filter follows it exactly.
    stored = owner_filter_id(owner)
    if stored is None or "\x00" in stored:
        raise TicketStoreError("owner is not a user id")
    if len(stored) > OWNER_ID_MAX_CHARS:
        raise TicketStoreError(f"owner is longer than {OWNER_ID_MAX_CHARS} characters")
    return TicketFilter("owner", stored)


@dataclass(frozen=True)
class EventActor:
    """Who caused an event: a person, an agent's session, or both.

    :param level_cap: The level cap of the session the event came from, as a level
        number, or ``None``. The private event metadata preserves this provenance;
        notification routing does not currently enforce it.
    """

    user_id: str | None = None
    session_id: str | None = None
    agent_id: str | None = None
    level_cap: int | None = None


@dataclass(frozen=True)
class Ticket:
    project_id: str
    id: str
    title: str
    description: str
    stage_id: str
    labels: list[dict[str, str]]
    related_ids: list[str]
    latest_update: str
    requested_by: str | None
    comment_count: int
    next_event_position: int
    created_at: int
    updated_at: int
    owner_id: str | None = None
    number: int | None = None
    #: The stored level; see :mod:`omnigent.factory.priority`.
    priority: int = 0


@dataclass(frozen=True, order=True)
class TicketRef:
    """A ticket on any project: a parent or child link."""

    project_id: str
    ticket_id: str

    def view(self) -> dict[str, str]:
        return {"project_id": self.project_id, "ticket_id": self.ticket_id}


@dataclass(frozen=True)
class TicketFamily:
    """A ticket's parent, if any, and its children in the parent's chosen order."""

    parent: TicketRef | None
    children: list[TicketRef]


@dataclass(frozen=True)
class FamilyWrite:
    """What one child placement or removal wrote: both tickets and their events.

    *child* is ``None`` when a removed child no longer exists.
    """

    family: TicketFamily
    parent: Ticket
    parent_events: list[TicketEvent]
    child: Ticket | None
    child_events: list[TicketEvent]


@dataclass(frozen=True)
class TicketEvent:
    """One activity entry. ``workspace_id`` is set so the cross-workspace worker can act."""

    workspace_id: int
    project_id: str
    ticket_id: str
    id: str
    position: int
    kind: str
    actor: EventActor
    payload: dict[str, Any]
    created_at: int
    notification_state: int
    #: Whether the write recorded this label edit as routine
    #: (see :data:`LABEL_ROUTINE_PAYLOAD_KEY`).
    label_routine: bool = False
    #: Whether the write raised needs-human (see :data:`NEEDS_HUMAN_RAISED_PAYLOAD_KEY`), or
    #: ``None`` for an event written before the store recorded it.
    needs_human_raised: bool | None = None


def public_event_payload(event: TicketEvent) -> dict[str, Any]:
    """An activity payload without the notification worker's private metadata."""
    return {
        key: value
        for key, value in event.payload.items()
        if key
        not in (
            HANDOFF_PAYLOAD_KEY,
            BATCH_PAYLOAD_KEY,
            ACTOR_LEVEL_CAP_PAYLOAD_KEY,
        )
    }


def parent_on_another_project(event: TicketEvent | PendingNotification) -> dict[str, str] | None:
    """The parent ticket a link change put *event*'s ticket under, when it's on another project.

    Only the child's side of a placement carries it; ``None`` for every other event.
    """
    payload = getattr(event, "payload", None) or {}
    changes = payload.get("changes")
    parent = changes.get("parent") if isinstance(changes, dict) else None
    if not isinstance(parent, dict):
        return None
    project_id, ticket_id = parent.get("project_id"), parent.get("ticket_id")
    if not isinstance(project_id, str) or not isinstance(ticket_id, str):
        return None
    return parent if project_id != event.project_id else None


@dataclass(frozen=True)
class NotificationHandoffRecovery:
    """The event snapshot and destination committed by handoff recovery."""

    event: TicketEvent
    state: int


@dataclass(frozen=True)
class PendingNotification:
    """Routing metadata safe to read before entering the event's workspace."""

    workspace_id: int
    project_id: str
    ticket_id: str
    id: str
    position: int
    kind: str
    actor: EventActor
    created_at: int
    notification_state: int


@dataclass(frozen=True)
class ScanEvent(PendingNotification):
    """Activity metadata with label provenance opened inside the scan's gates."""

    payload: dict[str, Any] | None = None
    payload_unreadable: bool = False


@dataclass(frozen=True)
class NotificationBatch:
    """A frozen delivery shared by its reserved events, including its original text."""

    workspace_id: int
    project_id: str
    user_id: str | None
    session_id: str
    members: tuple[tuple[str, str], ...]
    text: str
    created_at: int
    # Retry budgets never participate in the stable delivery identity.
    capacity: dict[str, dict[str, int]] = field(default_factory=dict, compare=False)

    @property
    def metadata(self) -> dict[str, Any]:
        return {
            "version": 1,
            "workspace": self.workspace_id,
            "project": self.project_id,
            "author": self.user_id,
            "session": self.session_id,
            "members": [list(member) for member in self.members],
            "text": self.text,
            "created_at": self.created_at,
        }

    @property
    def input_id(self) -> str:
        manifest = json.dumps(self.metadata, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(manifest.encode()).hexdigest()[:32]


_DeliveryT = TypeVar("_DeliveryT", TicketEvent, NotificationBatch)


def notification_batch(event: TicketEvent) -> NotificationBatch:
    """Read a worker-owned reservation from an event opened inside its project gates."""
    try:
        manifest = event.payload[BATCH_PAYLOAD_KEY]
        members = tuple(tuple(member) for member in manifest["members"])
        if (
            manifest["version"] != 1
            or manifest["workspace"] != event.workspace_id
            or manifest["project"] != event.project_id
            or manifest["author"] != event.actor.user_id
            or not isinstance(manifest["session"], str)
            or not 0 < len(members) <= OUTBOX_PAGE_MAX
            or len(set(members)) != len(members)
            or (event.ticket_id, event.id) not in members
            or any(
                len(member) != 2 or any(parse_id(key) != key for key in member)
                for member in members
            )
            or not isinstance(manifest["text"], str)
            or len(manifest["text"].encode()) > BATCH_TEXT_MAX_BYTES
            or not isinstance(manifest["created_at"], int)
        ):
            raise ValueError("invalid batch")
        return NotificationBatch(
            event.workspace_id,
            event.project_id,
            event.actor.user_id,
            manifest["session"],
            members,
            manifest["text"],
            manifest["created_at"],
            capacity=manifest.get("immediate_route", {}).get("capacity", {}),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise EnvelopeDecodeError("invalid notification reservation") from exc


def notification_singleton_recipient(
    event: TicketEvent, *, allow_remote: bool = False
) -> str | None:
    """Read the compact recipient from the existing private reservation key."""
    metadata = event.payload.get(BATCH_PAYLOAD_KEY)
    if metadata is None:
        return None
    try:
        recipient = metadata["singleton"]
        if metadata["version"] == 2 and not allow_remote:
            return None
        if metadata["version"] not in (1, 2) or not isinstance(recipient, str) or not recipient:
            raise ValueError("invalid singleton")
        return recipient
    except (KeyError, TypeError, ValueError) as exc:
        raise EnvelopeDecodeError("invalid singleton notification reservation") from exc


@dataclass(frozen=True)
class TicketChange:
    """What one ticket write does, chosen from the ticket as locked.

    A field left ``None`` keeps its value. When any field changes, an ``updated``
    event records *payload*; *comment* is a ``comment`` event's payload, appended
    after it, and *events* are ``(kind, payload)`` pairs appended last.
    *latest_update* replaces the ticket's summary when any event is recorded.
    *comment_with_move* marks a comment that belongs to a lone stage move, such as a
    final update posted with the move into an end stage, so it may use the
    events kept for moves too. *settles_handoffs_for* names the session whose reply
    *comment* is: the earlier comments handed to that session are marked answered in
    the same write, so the reply and those marks are saved or fail together.
    """

    priority: int | None = None
    owner_id: str | None = None
    title: str | None = None
    description: str | None = None
    stage_id: str | None = None
    labels: list[dict[str, str]] | None = None
    related_ids: Sequence[str] | None = None
    latest_update: str | None = None
    payload: dict[str, Any] = field(default_factory=dict)
    comment: dict[str, Any] | None = None
    comment_with_move: bool = False
    settles_handoffs_for: str | None = None
    events: Sequence[tuple[str, dict[str, Any]]] = ()


#: Picks a new ticket's stage from its project, locked in the create's transaction
#: (``None`` when it's gone): returns the stage id and what the ``created`` event
#: records about it, or raises to refuse the create.
StageChoice = Callable[[Project | None], tuple[str, dict[str, Any]]]
#: Chooses a :class:`TicketChange` from the project (when locked), the locked ticket and
#: its latest event of the kind the edit asked for (``None`` when it has none).
TicketEdit = Callable[[Project | None, Ticket, "TicketEvent | None"], TicketChange]


@dataclass(frozen=True)
class TicketSession:
    project_id: str
    ticket_id: str
    session_id: str
    involvement: str | None
    created_at: int


def _require_id(value: str, name: str) -> str:
    parsed = parse_id(value)
    if parsed is None:
        raise TicketStoreError(f"{name} is not an id")
    return parsed


def _stored_session(session_ids: SessionIdCodec, value: str, name: str) -> str:
    stored = session_ids.to_stored(value)
    if stored is None:
        raise TicketStoreError(f"{name} is not an id")
    return stored


def _require_state(state: int) -> int:
    if state not in NOTIFICATION_STATES:
        raise TicketStoreError(f"unknown notification state {state!r}")
    return state


def _update_notifications(
    session: Session,
    changes: Sequence[tuple[TicketEvent | PendingNotification | SqlProjectTicketEvent, int]],
    payloads: Sequence[dict[str, Any]] | None = None,
) -> bool:
    """Write states and metadata. A partial match rolls back the caller's whole transaction."""
    table = cast(Table, SqlProjectTicketEvent.__table__)
    statement = (
        update(table)
        .prefix_with(
            "/* queryName=omnigent.factory.ticket_store.update_ticket_notification_state */",
            dialect="mysql",
        )
        .where(
            table.c.workspace_id == bindparam("workspace"),
            table.c.project_id == bindparam("project"),
            table.c.ticket_id == bindparam("ticket"),
            table.c.id == bindparam("event"),
            table.c.notification_state == bindparam("observed"),
        )
        .with_hint("FORCE INDEX (PRIMARY)", dialect_name="mysql")
        .values(notification_state=bindparam("destination"))
    )
    parameters: list[dict[str, Any]] = [
        {
            "workspace": event.workspace_id,
            "project": event.project_id,
            "ticket": event.ticket_id,
            "event": event.id,
            "observed": event.notification_state,
            "destination": state,
        }
        for event, state in changes
    ]
    if payloads is not None:
        # Keep envelope encryption batched even when a reply settles many handoffs.
        payload_type = table.c.payload.type
        assert isinstance(payload_type, EnvelopedJSON)
        values = [(payload, payload_type) for payload in payloads]
        try:
            sealed = seal_envelope_values(current_workspace_id(), values)
        except EnvelopeSizeError:
            # Optional notices must never prevent a route or its receipts from fitting.
            if not any(NOTICE_KEY in p.get(BATCH_PAYLOAD_KEY, {}) for p in payloads):
                raise
            from omnigent.factory.notification_outcomes import log_notice

            for (event, _), payload in zip(changes, payloads, strict=True):
                metadata = payload.get(BATCH_PAYLOAD_KEY, {})
                if NOTICE_KEY in metadata:
                    log_notice(event, "Dropping delivery notices from oversized batch")
                    payload[BATCH_PAYLOAD_KEY] = {
                        key: value for key, value in metadata.items() if key != NOTICE_KEY
                    }
            sealed = seal_envelope_values(current_workspace_id(), values)
        statement = statement.values(payload=bindparam("sealed", type_=LargeBinary))
        for params, value in zip(parameters, sealed, strict=True):
            params["sealed"] = value
    result = cast(CursorResult, session.execute(statement, parameters))
    if result.rowcount == len(changes):
        return True
    if result.rowcount != 0:
        # Never commit a partial reservation or settlement.
        session.rollback()
    return False


def _page_limit(limit: int, maximum: int) -> int:
    if limit < 1:
        raise TicketStoreError("limit must be positive")
    return min(limit, maximum)


def _pack_related(related_ids: Sequence[str]) -> bytes | None:
    if len(related_ids) > RELATED_IDS_MAX:
        raise TicketStoreError(f"at most {RELATED_IDS_MAX} related tickets")
    ids = list(dict.fromkeys(_require_id(value, "related ticket") for value in related_ids))
    return b"".join(bytes.fromhex(value) for value in ids) or None


def _pack_refs(refs: Sequence[TicketRef]) -> bytes | None:
    return (
        b"".join(bytes.fromhex(ref.project_id) + bytes.fromhex(ref.ticket_id) for ref in refs)
        or None
    )


def _unpack_refs(stored: bytes | None) -> list[TicketRef]:
    if not stored:
        return []
    size = PROJECT_TICKET_REF_BYTES
    return [
        TicketRef(stored[index : index + 16].hex(), stored[index + 16 : index + size].hex())
        for index in range(0, len(stored), size)
    ]


def _unpack_ref(stored: bytes | None) -> TicketRef | None:
    refs = _unpack_refs(stored)
    return refs[0] if refs else None


def _unpack_related(stored: bytes | None) -> list[str]:
    if not stored:
        return []
    return [stored[index : index + 16].hex() for index in range(0, len(stored), 16)]


def _labels(labels: Iterable[dict[str, str]]) -> list[dict[str, str]]:
    checked: list[dict[str, str]] = []
    for label in labels:
        key, value = label.get("key"), label.get("value", "")
        if not isinstance(key, str) or not key or not isinstance(value, str):
            raise TicketStoreError("a label needs a string key and value")
        checked.append({"key": key, "value": value})
    return checked


def _ticket(row: SqlProjectTicket) -> Ticket:
    unloaded = inspect(row).unloaded
    number = None if "number" in unloaded else row.number
    priority = 0 if "priority" in unloaded else row.priority
    return Ticket(
        project_id=row.project_id,
        id=row.id,
        title=row.title,
        description=row.description,
        stage_id=row.stage_id,
        priority=priority,
        labels=list(row.labels or []),
        related_ids=_unpack_related(row.related_ids),
        latest_update=row.latest_update,
        requested_by=row.requested_by,
        owner_id=row.owner_id,
        comment_count=row.comment_count,
        next_event_position=row.next_event_position,
        created_at=row.created_at,
        updated_at=row.updated_at,
        number=number,
    )


def _ticket_select(*, include_number: bool) -> Any:
    """Select tickets with their priority and rollout-safe optional number loaded."""
    statement = select(SqlProjectTicket).options(undefer(SqlProjectTicket.priority))
    return statement.options(undefer(SqlProjectTicket.number)) if include_number else statement


def _ticket_row(
    session: Session,
    key: tuple[int, str, str],
    *,
    include_number: bool,
    with_for_update: bool = False,
) -> SqlProjectTicket | None:
    statement = _ticket_select(include_number=include_number).where(
        SqlProjectTicket.workspace_id == key[0],
        SqlProjectTicket.project_id == key[1],
        SqlProjectTicket.id == key[2],
    )
    if with_for_update:
        statement = statement.with_for_update()
    rows = select_envelope_rows(session, statement, SqlProjectTicket)
    return rows[0] if rows else None


def _family_row(
    session: Session, ref: TicketRef, *, include_number: bool, lock: bool
) -> SqlProjectTicket | None:
    """A ticket's row with its parent and child links loaded, optionally locked."""
    statement = (
        _ticket_select(include_number=include_number)
        .options(undefer(SqlProjectTicket.child_refs), undefer(SqlProjectTicket.parent_ref))
        .where(
            SqlProjectTicket.workspace_id == current_workspace_id(),
            SqlProjectTicket.project_id == ref.project_id,
            SqlProjectTicket.id == ref.ticket_id,
        )
    )
    if lock:
        statement = statement.with_for_update()
    rows = select_envelope_rows(session, statement, SqlProjectTicket)
    return rows[0] if rows else None


def _link_column(session: Session, ref: TicketRef, column: Any, *, lock: bool) -> Any:
    """One link column of *ref*'s row, read without decoding the ticket's content."""
    statement = select(column).where(
        SqlProjectTicket.workspace_id == current_workspace_id(),
        SqlProjectTicket.project_id == ref.project_id,
        SqlProjectTicket.id == ref.ticket_id,
    )
    if lock:
        statement = statement.with_for_update()
    return session.execute(statement).scalar_one_or_none()


def _parent_of(session: Session, ref: TicketRef) -> TicketRef | None:
    """*ref*'s parent link, locked so a concurrent placement can't close a cycle past it."""
    return _unpack_ref(_link_column(session, ref, SqlProjectTicket.parent_ref, lock=True))


def _claims_child(session: Session, parent: TicketRef, child: TicketRef) -> bool:
    """Whether *parent* still exists and lists *child*; a back-link without that is stale."""
    stored = _link_column(session, parent, SqlProjectTicket.child_refs, lock=False)
    return child in _unpack_refs(stored)


def _note_link(
    session: Session,
    row: SqlProjectTicket,
    payload: dict[str, Any],
    actor: EventActor,
    *,
    session_ids: SessionIdCodec,
) -> list[SqlProjectTicketEvent]:
    """Record a link change on *row* if its activity has room.

    A full activity log mustn't strand a link, so the link still changes without it.
    """
    if not _has_room(row, stage_move=False):
        return []
    return [_append(session, row, "updated", payload, actor, session_ids=session_ids)]


def _link_child_rows(
    session: Session,
    parent: TicketRef,
    child: TicketRef,
    parent_row: SqlProjectTicket,
    child_row: SqlProjectTicket,
    *,
    position: int | None,
    actor: EventActor,
    session_ids: SessionIdCodec,
) -> FamilyWrite:
    """Insert *child* into *parent*'s children at *position*, or move it there, in *session*.

    The caller has locked both rows, in one order for every writer, and commits the link
    with whatever else its transaction writes, so a link is never half made. Checks and
    events are :meth:`SqlAlchemyProjectTicketStore.place_child`'s.
    """
    current = _unpack_ref(child_row.parent_ref)
    if current is not None and current != parent and _claims_child(session, current, child):
        raise TicketStoreError(
            "That ticket already has a parent; remove it from that parent first"
        )
    ancestor = _unpack_ref(parent_row.parent_ref)
    for _depth in range(FAMILY_DEPTH_MAX):
        if ancestor is None:
            break
        if ancestor == child:
            raise TicketStoreError("A ticket can't be a child of its own descendant")
        ancestor = _parent_of(session, ancestor)
    else:
        if ancestor is not None:
            raise TicketStoreError(f"Tickets nest at most {FAMILY_DEPTH_MAX} levels deep")
    children = _unpack_refs(parent_row.child_refs)
    existing = child in children
    if not existing and len(children) >= CHILDREN_MAX:
        raise TicketStoreError(f"A ticket can have at most {CHILDREN_MAX} children")
    before = children.index(child) if existing else None
    if existing:
        children.remove(child)
    index = len(children) if position is None else min(position, len(children))
    children.insert(index, child)
    if before == index:
        return FamilyWrite(_family(parent_row), _ticket(parent_row), [], _ticket(child_row), [])
    parent_row.child_refs = _pack_refs(children)
    parent_events = [
        _append(
            session,
            parent_row,
            "updated",
            {
                "changes": {
                    "children": {
                        "action": "moved" if existing else "added",
                        **child.view(),
                        "position": index,
                    }
                }
            },
            actor,
            session_ids=session_ids,
        )
    ]
    child_events = []
    if not existing:
        child_row.parent_ref = _pack_refs([parent])
        child_events = _note_link(
            session,
            child_row,
            {"changes": {"parent": parent.view()}},
            actor,
            session_ids=session_ids,
        )
    flush_envelope_rows(session)
    return FamilyWrite(
        _family(parent_row),
        _ticket(parent_row),
        [_event(event, session_ids) for event in parent_events],
        _ticket(child_row),
        [_event(event, session_ids) for event in child_events],
    )


def _family(row: SqlProjectTicket) -> TicketFamily:
    return TicketFamily(_unpack_ref(row.parent_ref), _unpack_refs(row.child_refs))


def _lock_ticket_counter(session: Session, project_id: str) -> SqlProjectTicketCounter:
    """Lock or provision a project's permanent counter after its project lock."""
    key = (current_workspace_id(), project_id)
    counter = session.get(SqlProjectTicketCounter, key, with_for_update=True)
    if counter is not None:
        return counter
    number_query = (
        select(SqlProjectTicket.number)
        .with_hint(
            SqlProjectTicket,
            "FORCE INDEX (uq_project_tickets_number)",
            dialect_name="mysql",
        )
        .where(
            SqlProjectTicket.workspace_id == key[0],
            SqlProjectTicket.project_id == key[1],
            SqlProjectTicket.number.is_not(None),
        )
    )
    lowest = session.scalar(number_query.order_by(SqlProjectTicket.number).limit(1))
    highest = session.scalar(number_query.order_by(SqlProjectTicket.number.desc()).limit(1))
    if lowest is not None and (
        type(lowest) is not int
        or type(highest) is not int
        or lowest < 1
        or highest > TICKET_NUMBER_MAX
    ):
        raise TicketNumberCorruptionError("an existing ticket number is invalid")
    counter = SqlProjectTicketCounter(
        workspace_id=key[0], project_id=project_id, last_number=highest or 0
    )
    session.add(counter)
    session.flush([counter])
    return counter


def _check_ticket_number_capacity(counter: SqlProjectTicketCounter, count: int) -> None:
    """Validate a requested reservation before any ticket write."""
    current = counter.last_number
    if type(current) is not int or current < 0 or current > TICKET_NUMBER_MAX:
        raise TicketNumberCorruptionError("ticket number counter is invalid")
    if count < 1 or current > TICKET_NUMBER_MAX - count:
        raise TicketNumberExhaustedError("ticket number range is exhausted")


def _reserve_ticket_numbers(
    session: Session, counter: SqlProjectTicketCounter, count: int
) -> range:
    """Reserve *count* numbers on an already locked counter, failing before ticket writes."""
    _check_ticket_number_capacity(counter, count)
    current = counter.last_number
    counter.last_number = current + count
    session.flush([counter])
    return range(current + 1, current + count + 1)


def _constraint_name(error: IntegrityError) -> str | None:
    constraint = getattr(getattr(error.orig, "diag", None), "constraint_name", None)
    if constraint is not None:
        return constraint
    args = getattr(error.orig, "args", ())
    if len(args) > 1 and args[0] == 1062:
        return str(args[1]).rsplit("for key ", 1)[-1].strip("'`").rsplit(".", 1)[-1]
    return None


def _is_ticket_number_conflict(error: IntegrityError) -> bool:
    return _constraint_name(error) == "uq_project_tickets_number" or str(error.orig) == (
        "UNIQUE constraint failed: project_tickets.workspace_id, "
        "project_tickets.project_id, project_tickets.number"
    )


def _duplicate_event_id(error: IntegrityError) -> bool:
    """Only a collision on the event primary key proves the append already succeeded."""
    return _constraint_name(error) in ("project_ticket_events_pkey", "PRIMARY") or str(
        error.orig
    ) == (
        "UNIQUE constraint failed: project_ticket_events.workspace_id, "
        "project_ticket_events.project_id, project_ticket_events.ticket_id, "
        "project_ticket_events.id"
    )


def _event(row: SqlProjectTicketEvent, session_ids: SessionIdCodec) -> TicketEvent:
    if not isinstance(row.payload, Mapping):
        raise EnvelopeDecodeError("ticket event payload is not an object")
    payload = dict(row.payload)
    written_cap = payload.pop(ACTOR_LEVEL_CAP_PAYLOAD_KEY, None)
    label_routine = payload.pop(LABEL_ROUTINE_PAYLOAD_KEY, None) is True
    raised = payload.pop(NEEDS_HUMAN_RAISED_PAYLOAD_KEY, None)
    needs_human_raised = raised if isinstance(raised, bool) else None
    return TicketEvent(
        workspace_id=row.workspace_id,
        project_id=row.project_id,
        ticket_id=row.ticket_id,
        id=row.id,
        position=row.position,
        kind=_EVENT_KIND_NAMES.get(row.kind, "unknown"),
        actor=EventActor(
            user_id=row.user_id,
            session_id=public_session_id(session_ids, row.session_id),
            agent_id=row.agent_id,
            # A damaged cap still marks the event as capped, at no level at all.
            level_cap=(
                None if written_cap is None else written_cap if type(written_cap) is int else 0
            ),
        ),
        payload=payload,
        created_at=row.created_at,
        notification_state=row.notification_state,
        label_routine=label_routine,
        needs_human_raised=needs_human_raised,
    )


def _pending_event(row: SqlProjectTicketEvent, session_ids: SessionIdCodec) -> PendingNotification:
    return PendingNotification(
        workspace_id=row.workspace_id,
        project_id=row.project_id,
        ticket_id=row.ticket_id,
        id=row.id,
        position=row.position,
        kind=_EVENT_KIND_NAMES.get(row.kind, "unknown"),
        actor=EventActor(
            user_id=row.user_id,
            session_id=public_session_id(session_ids, row.session_id),
            agent_id=row.agent_id,
        ),
        created_at=row.created_at,
        notification_state=row.notification_state,
    )


def _ticket_session(row: SqlProjectTicketSession, session_ids: SessionIdCodec) -> TicketSession:
    return TicketSession(
        project_id=row.project_id,
        ticket_id=row.ticket_id,
        session_id=session_ids.to_public(row.session_id),
        involvement=row.involvement,
        created_at=row.created_at,
    )


def _sized(write: Callable[[], _T]) -> _T:
    """Run *write*, turning a stored-size overflow into :class:`TicketValueTooLargeError`."""
    try:
        return write()
    except EnvelopeSizeError as exc:
        raise TicketValueTooLargeError(str(exc)) from exc
    except StatementError as exc:
        if isinstance(exc.orig, ValueError) and re.fullmatch(
            r"(?:stored value|text|value) exceeds \d+ bytes(?: of JSON)?", str(exc.orig)
        ):
            raise TicketValueTooLargeError(str(exc.orig)) from exc
        raise


def ticket_cursor(ticket: Ticket) -> str:
    """The :meth:`SqlAlchemyProjectTicketStore.list_tickets` cursor that resumes after *ticket*."""
    return f"{ticket.created_at}:{ticket.id}"


def _cursor_int(value: str, *, bits: int = 64) -> int:
    try:
        parsed = int(value)
    except ValueError as exc:
        raise TicketStoreError("malformed cursor") from exc
    if not -(1 << (bits - 1)) <= parsed < (1 << (bits - 1)):
        raise TicketStoreError("malformed cursor")
    return parsed


def _split_cursor(cursor: str, parts: int) -> list[str]:
    values = cursor.split(":")
    if len(values) != parts:
        raise TicketStoreError("malformed cursor")
    return values


class SqlAlchemyProjectTicketStore:
    """Tickets, their activity and linked sessions, on the shared Omnigent database.

    :param storage_location: SQLAlchemy database URI, e.g. ``"sqlite:///omnigent.db"``.
    :param session_ids: How the deployment's session ids are stored.
    """

    def __init__(
        self,
        storage_location: str,
        *,
        session_ids: SessionIdCodec = UUID_SESSION_IDS,
        ticket_numbers_ready: Callable[[], bool] | None = None,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._session_ids = session_ids
        self._engine = get_or_create_engine(storage_location)
        self._session = make_named_managed_session_maker(
            self._engine, query_name_prefix="omnigent.factory.ticket_store"
        )
        self._session_immediate = make_named_managed_session_maker(
            self._engine, query_name_prefix="omnigent.factory.ticket_store", immediate=True
        )
        self._owner_exact: tuple[bool, float] | None = None
        self._ticket_numbers_ready = ticket_numbers_ready or (lambda: True)
        self._monotonic = monotonic

    @property
    def _dialect(self) -> str:
        return self._engine.dialect.name

    def owner_comparisons_exact(self) -> bool:
        """Whether owner filters compare canonical ids exactly on this database.

        MySQL's default collation folds case and accents, so there it depends on the
        ``owner_id`` column's collation, looked up again after
        :data:`OWNER_COLLATION_TTL_SECONDS`. A failed or empty lookup counts as inexact.
        """
        if self._dialect != "mysql":
            return True
        now = time.monotonic()
        if self._owner_exact is not None and now < self._owner_exact[1]:
            return self._owner_exact[0]
        try:
            with self._session("select_owner_filter_collation") as session:
                collation = session.scalar(
                    text(
                        "SELECT COLLATION_NAME FROM information_schema.COLUMNS "
                        "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'project_tickets' "
                        "AND COLUMN_NAME = 'owner_id'"
                    )
                )
        except SQLAlchemyError:
            _logger.warning("Couldn't read the owner filter column's collation", exc_info=True)
            collation = None
        else:
            if collation is None:
                _logger.warning("Owner filters stay off: project_tickets.owner_id wasn't found")
        exact = collation in EXACT_MYSQL_COLLATIONS
        self._owner_exact = (exact, now + OWNER_COLLATION_TTL_SECONDS)
        return exact

    def filter_groups(self) -> tuple[str, ...]:
        """Exact indexed groups; Kind ids are constrained to canonical lowercase ASCII."""
        return FILTER_FIELDS if self.owner_comparisons_exact() else ("kind",)

    # ── Tickets ─────────────────────────────────────────────────────────────

    def create_ticket(self, project_id: str, **fields: Any) -> Ticket:
        """Create a ticket; see :meth:`create_ticket_recording`, which also returns its events."""
        ticket, _, _ = self.create_ticket_recording(project_id, **fields)
        return ticket

    def create_ticket_recording(
        self,
        project_id: str,
        *,
        title: str,
        description: str,
        actor: EventActor,
        priority: int = 0,
        stage_id: str | None = None,
        choose_stage: StageChoice | None = None,
        check_project: Callable[[Session, Project], None] | None = None,
        labels: Iterable[dict[str, str]] = (),
        related_ids: Sequence[str] = (),
        requested_by: str | None = None,
        choose_requester: Callable[
            [Session], tuple[str | None, Sequence[tuple[str, dict[str, Any]]], dict[str, Any]]
        ]
        | None = None,
        payload: dict[str, Any] | None = None,
        events: Sequence[tuple[str, dict[str, Any]]] = (),
        parent: TicketRef | None = None,
    ) -> tuple[Ticket, list[TicketEvent], FamilyWrite | None]:
        """Create a ticket with its ``created`` event at position 0, in one transaction.

        Returns the ticket, the events it recorded, and with *parent* what linking it
        wrote: the parent's events and the child's link events, which the child's own
        list doesn't hold. Everything is read from the committed rows, so no later read
        is needed to know it.

        *parent* makes the new ticket its parent's last child in the same transaction, with
        :meth:`place_child`'s checks. A missing parent refuses the whole create.

        Give its stage as *stage_id*, or *choose_stage* to pick it with the project row
        locked first, the order a stage edit locks in, so the stage can't be removed
        before the ticket commits. *events* are ``(kind, payload)`` pairs recorded
        after the ``created`` event. *check_project* runs under the project lock
        using the write session, before the ticket is created.
        *choose_requester* returns attribution, its events and creation audit fields in
        that session after the project check, replacing *requested_by* and *events*.
        """
        project_id = _require_id(project_id, "project")
        if (stage_id is None) == (choose_stage is None):
            raise TicketStoreError("give stage_id or choose_stage")
        parent_ref = None
        if parent is not None:
            parent_ref = self._ref(parent.project_id, parent.ticket_id)
            if parent_ref is None:
                raise TicketParentNotFoundError("parent ticket not found")
        ticket_id = uuid.uuid4().hex
        checked_labels = _labels(labels)
        packed_related = _pack_related(related_ids)
        _check_actor(actor, self._session_ids)
        numbers_ready = self._ticket_numbers_ready()

        # Rows are built per attempt: a retried transaction must add fresh objects.
        def write(session: Session) -> tuple[Ticket, list[TicketEvent], FamilyWrite | None]:
            project = _lock_project(session, project_id)
            if project is None:
                raise TicketProjectNotFoundError("project not found")
            if check_project is not None:
                check_project(session, project)
            requester, recorded_events, attribution = (
                choose_requester(session) if choose_requester else (requested_by, events, {})
            )
            _check_kinds(kind for kind, _ in recorded_events)
            stage, recorded = (
                choose_stage(project) if choose_stage is not None else (stage_id or "", {})
            )
            number = (
                next(
                    iter(
                        _reserve_ticket_numbers(
                            session, _lock_ticket_counter(session, project_id), 1
                        )
                    )
                )
                if numbers_ready
                else None
            )
            now = now_epoch()
            row = SqlProjectTicket(
                project_id=project_id,
                id=ticket_id,
                number=number,
                title=title,
                description=description,
                stage_id=stage,
                priority=priority,
                labels=checked_labels,
                related_ids=packed_related,
                latest_update="",
                requested_by=requester,
                comment_count=0,
                next_event_position=1,
                created_at=now,
                updated_at=now,
                # Deferred link columns raise when read unset, and a new ticket has no links yet.
                child_refs=None,
                parent_ref=None,
            )
            _keep_filter_columns(session, row)
            if numbers_ready:
                session.add(row)
            created = {**(payload or {}), **attribution, **recorded}
            if priority:
                created["priority"] = priority
            event_rows = [_event_row(row, 0, "created", created, actor, now, self._session_ids)]
            session.add(event_rows[0])
            for kind, event_payload in recorded_events:
                event_rows.append(
                    _append(
                        session, row, kind, event_payload, actor, session_ids=self._session_ids
                    )
                )
            family = None
            if parent_ref is not None:
                parent_row = _family_row(
                    session, parent_ref, include_number=numbers_ready, lock=True
                )
                if parent_row is None:
                    raise TicketParentNotFoundError("parent ticket not found")
                family = _link_child_rows(
                    session,
                    parent_ref,
                    TicketRef(project_id, ticket_id),
                    parent_row,
                    row,
                    position=None,
                    actor=actor,
                    session_ids=self._session_ids,
                )
            if not numbers_ready:
                values = {
                    "workspace_id": current_workspace_id(),
                    "project_id": row.project_id,
                    "id": row.id,
                    "title": row.title,
                    "description": row.description,
                    "stage_id": row.stage_id,
                    "priority": row.priority,
                    "tags": row.labels,
                    "related_ids": row.related_ids,
                    "latest_update": row.latest_update,
                    "requested_by": row.requested_by,
                    "comment_count": row.comment_count,
                    "next_event_position": row.next_event_position,
                    "created_at": row.created_at,
                    "updated_at": row.updated_at,
                    "owner_id": row.owner_id,
                    "assignee_id": row.assignee_id,
                    "kind": row.kind,
                }
                # Only a filed-under-parent write has link columns to store; leaving them
                # out keeps the plain insert valid on schemas that predate those columns.
                if family is not None:
                    values["parent_ref"] = row.parent_ref
                    values["child_refs"] = row.child_refs
                with session.no_autoflush:
                    session.execute(insert(SqlProjectTicket).values(**values))
            flush_envelope_rows(session)
            return (
                _ticket(row),
                [_event(event, self._session_ids) for event in event_rows],
                family,
            )

        try:
            return _sized(
                lambda: run_write_transaction(self._session_immediate, "insert_ticket", write)
            )
        except IntegrityError as exc:
            if _is_ticket_number_conflict(exc):
                raise TicketNumberConflictError("ticket number allocation conflicted") from exc
            raise

    def get_ticket(
        self,
        project_id: str,
        ticket_id: str,
        *,
        session: Session | None = None,
    ) -> Ticket | None:
        """The ticket by primary key, or ``None``; lock it in a supplied write session."""
        key = self._ticket_key(project_id, ticket_id)
        if key is None:
            return None
        numbers_ready = self._ticket_numbers_ready()
        if session is not None:
            row = _ticket_row(session, key, include_number=numbers_ready, with_for_update=True)
            return _ticket(row) if row is not None else None
        with self._session("select_ticket") as session:
            row = _ticket_row(
                session,
                key,
                include_number=numbers_ready,
            )
            return _ticket(row) if row is not None else None

    def get_tickets(self, project_id: str, ticket_ids: Sequence[str]) -> dict[str, Ticket]:
        """The project's tickets among *ticket_ids*, by id, in one read; unknown ids are
        left out. At most :data:`TICKET_READ_MAX` ids."""
        if len(ticket_ids) > TICKET_READ_MAX:
            raise TicketStoreError(f"read at most {TICKET_READ_MAX} tickets at once")
        project = parse_id(project_id)
        ids = sorted({parsed for value in ticket_ids if (parsed := parse_id(value)) is not None})
        if project is None or not ids:
            return {}
        statement = _ticket_select(include_number=self._ticket_numbers_ready()).where(
            SqlProjectTicket.workspace_id == current_workspace_id(),
            SqlProjectTicket.project_id == project,
            SqlProjectTicket.id.in_(ids),
        )
        with self._session("select_tickets") as session:
            rows = select_envelope_rows(session, statement, SqlProjectTicket)
            return {ticket.id: ticket for ticket in map(_ticket, rows)}

    def get_tickets_across(
        self, project_ids: Sequence[str], ticket_ids: Sequence[str]
    ) -> dict[str, Ticket]:
        """The tickets among *ticket_ids* on any of *project_ids*, by id, in one primary-key
        read; unknown ids are left out. At most :data:`TICKET_READ_MAX` ids."""
        if len(ticket_ids) > TICKET_READ_MAX:
            raise TicketStoreError(f"read at most {TICKET_READ_MAX} tickets at once")
        projects = sorted(
            {parsed for value in project_ids if (parsed := parse_id(value)) is not None}
        )
        ids = sorted({parsed for value in ticket_ids if (parsed := parse_id(value)) is not None})
        if not projects or not ids:
            return {}
        statement = _ticket_select(include_number=self._ticket_numbers_ready()).where(
            SqlProjectTicket.workspace_id == current_workspace_id(),
            SqlProjectTicket.project_id.in_(projects),
            SqlProjectTicket.id.in_(ids),
        )
        with self._session("select_tickets_across") as session:
            rows = select_envelope_rows(session, statement, SqlProjectTicket)
            return {ticket.id: ticket for ticket in map(_ticket, rows)}

    def get_families_across(
        self, project_ids: Sequence[str], ticket_ids: Sequence[str]
    ) -> dict[tuple[str, str], tuple[Ticket, TicketFamily]]:
        """:meth:`get_tickets_across` with each ticket's parent and children, by
        ``(board id, ticket id)``, from the same statement."""
        if len(ticket_ids) > TICKET_READ_MAX:
            raise TicketStoreError(f"read at most {TICKET_READ_MAX} tickets at once")
        projects = sorted(
            {parsed for value in project_ids if (parsed := parse_id(value)) is not None}
        )
        ids = sorted({parsed for value in ticket_ids if (parsed := parse_id(value)) is not None})
        if not projects or not ids:
            return {}
        statement = (
            _ticket_select(include_number=self._ticket_numbers_ready())
            .options(undefer(SqlProjectTicket.parent_ref), undefer(SqlProjectTicket.child_refs))
            .where(
                SqlProjectTicket.workspace_id == current_workspace_id(),
                SqlProjectTicket.project_id.in_(projects),
                SqlProjectTicket.id.in_(ids),
            )
        )
        with self._session("select_families_across") as session:
            rows = select_envelope_rows(session, statement, SqlProjectTicket)
        found: dict[tuple[str, str], tuple[Ticket, TicketFamily]] = {}
        for row in rows:
            ticket = _ticket(row)
            family = TicketFamily(_unpack_ref(row.parent_ref), _unpack_refs(row.child_refs))
            found[(ticket.project_id, ticket.id)] = (ticket, family)
        return found

    def ticket_numbers_ready(self) -> bool:
        """Whether tickets have stable numbers yet, so a number names one ticket for good."""
        return self._ticket_numbers_ready()

    def get_ticket_by_number(self, project_id: str, number: int) -> Ticket | None:
        """A project's ticket by its alternate number, or ``None``."""
        project_id = _require_id(project_id, "project")
        if (
            not self._ticket_numbers_ready()
            or type(number) is not int
            or not 1 <= number <= TICKET_NUMBER_MAX
        ):
            return None
        statement = (
            _ticket_select(include_number=True)
            .with_hint(
                SqlProjectTicket,
                "FORCE INDEX (uq_project_tickets_number)",
                dialect_name="mysql",
            )
            .where(
                SqlProjectTicket.workspace_id == current_workspace_id(),
                SqlProjectTicket.project_id == project_id,
                SqlProjectTicket.number == number,
            )
            .limit(1)
        )
        with self._session("select_ticket_by_number") as session:
            rows = select_envelope_rows(session, statement, SqlProjectTicket)
        return _ticket(rows[0]) if rows else None

    def backfill_ticket_numbers(
        self, project_id: str, *, after: str | None = None, limit: int = 100
    ) -> TicketNumberBackfillProgress:
        """Assign numbers to one ordered legacy page in one transaction.

        A full page returns a cursor even when it was the final page; the bounded
        follow-up call proves the pass is drained. A final rollout pass starts again
        without a cursor after old creation writers have been removed.
        """
        project_id = _require_id(project_id, "project")
        limit = _page_limit(limit, TICKET_NUMBER_BACKFILL_MAX)
        if not self._ticket_numbers_ready():
            raise TicketStoreError("ticket number schema is not ready")
        cursor = None
        if after is not None:
            created_at, ticket_id = _split_cursor(after, 2)
            cursor = (_cursor_int(created_at), _require_id(ticket_id, "cursor"))

        def write(session: Session) -> TicketNumberBackfillProgress:
            deadline = self._monotonic() + TICKET_NUMBER_BACKFILL_MAX_SECONDS
            if _lock_project(session, project_id) is None:
                raise TicketStoreError("project not found")
            order = (SqlProjectTicket.created_at, SqlProjectTicket.id)
            page_statement = (
                select(*order, SqlProjectTicket.number)
                .with_hint(
                    SqlProjectTicket,
                    "FORCE INDEX (ix_project_tickets_created)",
                    dialect_name="mysql",
                )
                .where(*_project_scope(project_id))
                .order_by(*order)
                .limit(limit)
            )
            if cursor is not None:
                page_statement = page_statement.where(keyset_after(self._dialect, order, cursor))
            page = list(session.execute(page_statement))
            if any(
                row.number is not None
                and (type(row.number) is not int or not 1 <= row.number <= TICKET_NUMBER_MAX)
                for row in page
            ):
                raise TicketNumberCorruptionError("an existing ticket number is invalid")
            if not page:
                return TicketNumberBackfillProgress(0, 0, None)
            candidates = [row.id for row in page if row.number is None]
            if not candidates:
                processed = []
                for row in page:
                    if processed and self._monotonic() >= deadline:
                        break
                    processed.append(row)
                next_cursor = (
                    f"{processed[-1].created_at}:{processed[-1].id}"
                    if len(processed) < len(page) or len(page) == limit
                    else None
                )
                return TicketNumberBackfillProgress(len(processed), 0, next_cursor)

            counter = _lock_ticket_counter(session, project_id)
            locked = list(
                session.execute(
                    select(
                        SqlProjectTicket.created_at,
                        SqlProjectTicket.id,
                        SqlProjectTicket.number,
                    )
                    .with_hint(SqlProjectTicket, "FORCE INDEX (PRIMARY)", dialect_name="mysql")
                    .where(*_project_scope(project_id), SqlProjectTicket.id.in_(candidates))
                    .order_by(*order)
                    .with_for_update()
                )
            )
            locked_by_id = {row.id: row for row in locked}
            selected = []
            unnumbered = []
            for row in page:
                if selected and self._monotonic() >= deadline:
                    break
                selected.append(row)
                locked_row = locked_by_id.get(row.id)
                if locked_row is not None and locked_row.number is None:
                    unnumbered.append(locked_row)
            if not unnumbered:
                next_cursor = (
                    f"{selected[-1].created_at}:{selected[-1].id}"
                    if len(selected) < len(page) or len(page) == limit
                    else None
                )
                return TicketNumberBackfillProgress(len(selected), 0, next_cursor)
            _check_ticket_number_capacity(counter, len(unnumbered))
            unnumbered_ids = {row.id for row in unnumbered}
            processed = []
            assigned = 0
            for row in selected:
                if processed and self._monotonic() >= deadline:
                    break
                if row.id in unnumbered_ids:
                    number = _reserve_ticket_numbers(session, counter, 1).start
                    session.execute(
                        update(SqlProjectTicket)
                        .where(*_project_scope(project_id), SqlProjectTicket.id == row.id)
                        .values(number=number)
                    )
                    assigned += 1
                processed.append(row)
            next_cursor = (
                f"{processed[-1].created_at}:{processed[-1].id}"
                if len(processed) < len(page) or len(page) == limit
                else None
            )
            return TicketNumberBackfillProgress(len(processed), assigned, next_cursor)

        try:
            return run_write_transaction(self._session_immediate, "backfill_ticket_numbers", write)
        except IntegrityError as exc:
            if _is_ticket_number_conflict(exc):
                raise TicketNumberConflictError("ticket number backfill conflicted") from exc
            raise

    def newest_position(self, project_id: str, ticket_id: str) -> int | None:
        """The committed activity watermark, using only the ticket's primary key."""
        return self.newest_positions(project_id, [ticket_id]).get(parse_id(ticket_id) or "")

    def newest_positions(self, project_id: str, ticket_ids: Sequence[str]) -> dict[str, int]:
        """Bounded primary-key reads of activity counters, without ticket text or events."""
        if len(ticket_ids) > EVENT_PAGE_MAX:
            raise ValueError("Too many watched tickets")
        project = parse_id(project_id)
        ids = [parsed for value in ticket_ids if (parsed := parse_id(value)) is not None]
        if project is None or not ids:
            return {}
        with self._session("watch_ticket_activity") as session:
            rows = session.execute(
                select(SqlProjectTicket.id, SqlProjectTicket.next_event_position)
                .prefix_with(
                    f"/*+ MAX_EXECUTION_TIME({ACTIVITY_COUNTER_MAX_EXECUTION_MS}) */",
                    dialect="mysql",
                )
                .prefix_with(
                    "/* queryName=omnigent.factory.ticket_store.watch_ticket_activity */",
                    dialect="mysql",
                )
                .with_hint(SqlProjectTicket, "FORCE INDEX (PRIMARY)", dialect_name="mysql")
                .where(
                    SqlProjectTicket.workspace_id == current_workspace_id(),
                    SqlProjectTicket.project_id == project,
                    SqlProjectTicket.id.in_(ids),
                )
            )
            return {ticket_id: position - 1 for ticket_id, position in rows}

    def get_ticket_with_context(
        self,
        project_id: str,
        ticket_id: str,
    ) -> tuple[
        Ticket | None,
        dict[str, str | EnvelopeDecodeError],
        TicketEvent | EnvelopeDecodeError | None,
    ]:
        """Read a ticket, role names and its latest ask through one cipher batch."""
        key = self._ticket_key(project_id, ticket_id)
        if key is None:
            return None, {}, None
        query = _ticket_select(include_number=self._ticket_numbers_ready()).where(
            SqlProjectTicket.workspace_id == key[0],
            SqlProjectTicket.project_id == key[1],
            SqlProjectTicket.id == key[2],
        )
        with self._session("select_ticket_view") as session:
            rows, names, latest = self._open_project_page(session, query, key[1], ask_key=key)
            return (_ticket(rows[0]) if rows else None), names, latest

    def _open_project_page(
        self,
        session: Session,
        query: Any,
        project_id: str,
        *,
        ask_key: tuple[int, str, str] | None = None,
    ) -> tuple[
        list[SqlProjectTicket],
        dict[str, str | EnvelopeDecodeError],
        TicketEvent | EnvelopeDecodeError | None,
    ]:
        from omnigent.factory.identity_store import IDENTITY_MAX_COUNT

        raw = list(session.execute(envelope_row_query(query, SqlProjectTicket)))
        if not raw:
            return [], {}, None
        identity = SqlProjectIdentity
        names = list(
            session.execute(
                select(identity.id, type_coerce(identity.name, LargeBinary))
                .with_hint(identity, "FORCE INDEX (PRIMARY)", dialect_name="mysql")
                .where(
                    identity.workspace_id == current_workspace_id(),
                    identity.project_id == project_id,
                )
                .order_by(identity.id)
                .limit(IDENTITY_MAX_COUNT + 1)
            )
        )
        name_type = identity.__table__.c.name.type
        payload_type = SqlProjectTicketEvent.__table__.c.payload.type
        assert isinstance(name_type, EnvelopedText) and isinstance(payload_type, EnvelopedJSON)
        extras: list[tuple[bytes | memoryview, EnvelopedJSON | EnvelopedText]] = [
            (row[1], name_type) for row in names
        ]
        ask_rows = (
            list(
                session.execute(
                    envelope_row_query(
                        _latest_event_query(ask_key, "ask"),
                        SqlProjectTicketEvent,
                    )
                )
            )
            if ask_key is not None
            else []
        )
        extras.extend((row[1], payload_type) for row in ask_rows)
        rows, opened = open_envelope_rows_with_values(raw, SqlProjectTicket, extras)
        role_names: dict[str, str | EnvelopeDecodeError] = {}
        for row, name in zip(names, opened[: len(names)], strict=True):
            assert isinstance(name, str | EnvelopeDecodeError)
            role_names[row[0]] = name
        latest: TicketEvent | EnvelopeDecodeError | None = None
        if ask_rows and isinstance(opened[-1], EnvelopeDecodeError):
            latest = opened[-1]
        elif ask_rows and not isinstance(opened[-1], dict):
            latest = EnvelopeDecodeError("ask payload must be an object")
        elif ask_rows:
            event = ask_rows[0][0]
            set_committed_value(event, "payload", opened[-1])
            latest = _event(event, self._session_ids)
        return rows, role_names, latest

    def list_tickets(
        self,
        project_id: str,
        *,
        stage_id: str | None = None,
        order: Literal["newest", "priority"] = "newest",
        owner: OwnerSelection = None,
        kind: str | None = None,
        stage_ids: Sequence[str] = (),
        after: str | None = None,
        limit: int = 50,
    ) -> Page[Ticket]:
        """A bounded ticket page, optionally in one stage and with an indexed value (see
        :meth:`_list_tickets`), without the role names a user-facing view needs."""
        return self._list_tickets(
            project_id,
            stage_id=stage_id,
            order=order,
            owner=owner,
            kind=kind,
            stage_ids=stage_ids,
            after=after,
            limit=limit,
        )[0]

    def project_changed_since(self, project_id: str, since: int) -> bool:
        """Whether any ticket on *project_id* was updated at or after *since* (epoch seconds).
        One bounded probe within the project's ticket key range."""
        with self._session("select_project_ticket_changed_since") as session:
            found = session.execute(
                select(SqlProjectTicket.id)
                .where(
                    SqlProjectTicket.workspace_id == current_workspace_id(),
                    SqlProjectTicket.project_id == project_id,
                    SqlProjectTicket.updated_at >= since,
                )
                .limit(1)
            ).first()
        return found is not None

    def scan_project_keys(
        self, after: tuple[int, str] | None, limit: int = 5
    ) -> list[tuple[int, str]]:
        """*limit* keys of projects with tickets, without opening their content.

        Read off the tickets' primary key, so the rotation skips the many projects that have
        no board instead of spending a scan slot on each.
        """
        ticket = SqlProjectTicket
        key = (ticket.workspace_id, ticket.project_id)
        stmt = select(*key)
        if after is not None:
            stmt = stmt.where(keyset_after(self._dialect, key, after))
        with self._session("scan_project_keys") as session:
            return [
                (workspace, project)
                for workspace, project in session.execute(
                    stmt.group_by(*key).order_by(*key).limit(limit)
                )
            ]

    def scan_ticket_page(
        self, project_id: str, stages: Sequence[str], *, after: str | None = None
    ) -> Page[Ticket]:
        """Merge bounded column seeks, then open only the next hundred tickets."""
        if not stages or len(stages) > STAGES_MAX:
            raise TicketStoreError("invalid scan stages")
        cursor = None
        if after is not None:
            created, last_id = _split_cursor(after, 2)
            cursor = (_cursor_int(created), _require_id(last_id, "cursor"))
        ticket = SqlProjectTicket
        ranges = [
            select(
                select(ticket.created_at, ticket.id)
                .with_hint(ticket, "FORCE INDEX (ix_project_tickets_stage)", dialect_name="mysql")
                .where(
                    *_project_scope(project_id),
                    ticket.stage_id == stage,
                    *self._newest_after(cursor),
                )
                .order_by(ticket.created_at.desc(), ticket.id.desc())
                .limit(101)
                .subquery()
            )
            for stage in stages
        ]
        merged = (union_all(*ranges) if len(ranges) > 1 else ranges[0]).subquery()
        with self._session("scan_ticket_page") as session:
            keys = list(
                session.execute(
                    select(merged)
                    .order_by(merged.c.created_at.desc(), merged.c.id.desc())
                    .limit(101)
                )
            )
            ids = [row.id for row in keys[:100]]
            rows = (
                select_envelope_rows(
                    session,
                    _ticket_select(include_number=self._ticket_numbers_ready()).where(
                        *_project_scope(project_id), ticket.id.in_(ids)
                    ),
                    ticket,
                )
                if ids
                else []
            )
        found = {row.id: _ticket(row) for row in rows}
        items = [found[key.id] for key in keys[:100] if key.id in found]
        next_cursor = f"{keys[99].created_at}:{keys[99].id}" if len(keys) > 100 else None
        return Page(items, next_cursor)

    def scan_ticket_activity(
        self, project_id: str, ticket_ids: Sequence[str], *, payload_ticket_ids: Sequence[str] = ()
    ) -> dict[str, list[ScanEvent]]:
        """Read twenty indexed rows per ticket, opening payloads only for due waits."""
        if not ticket_ids or len(ticket_ids) > 100:
            raise TicketStoreError("scan activity needs one to a hundred tickets")
        if not set(payload_ticket_ids).issubset(ticket_ids):
            raise TicketStoreError("scan payloads must belong to its activity page")
        event = SqlProjectTicketEvent
        columns = [
            event.workspace_id,
            event.project_id,
            event.ticket_id,
            event.id,
            event.position,
            event.kind,
            event.user_id,
            event.session_id,
            event.agent_id,
            event.created_at,
            event.notification_state,
            case(
                (event.ticket_id.in_(payload_ticket_ids), type_coerce(event.payload, LargeBinary)),
                else_=None,
            ).label("stored_payload"),
        ]
        ranges = [
            select(
                select(*columns)
                .with_hint(
                    event, "FORCE INDEX (ix_project_ticket_events_position)", dialect_name="mysql"
                )
                .where(
                    event.workspace_id == current_workspace_id(),
                    event.project_id == project_id,
                    event.ticket_id == ticket_id,
                )
                .order_by(event.position.desc(), event.id.desc())
                .limit(20)
                .subquery()
            )
            for ticket_id in ticket_ids
        ]
        stmt = union_all(*ranges) if len(ranges) > 1 else ranges[0]
        result: dict[str, list[ScanEvent]] = {}
        with self._session("scan_ticket_activity") as session:
            rows = list(session.execute(stmt))
            opened = iter(
                open_json_envelope_page(
                    current_workspace_id(),
                    [row.stored_payload for row in rows if row.stored_payload is not None],
                    max_stored_bytes=PROJECT_TICKET_EVENT_PAYLOAD_MAX_STORED_BYTES,
                    domain=FACTORY_ENVELOPE_DOMAIN,
                )
            )
            for row in rows:
                payload = next(opened) if row.stored_payload is not None else None
                result.setdefault(row.ticket_id, []).append(
                    ScanEvent(
                        row.workspace_id,
                        row.project_id,
                        row.ticket_id,
                        row.id,
                        row.position,
                        _EVENT_KIND_NAMES.get(row.kind, "unknown"),
                        EventActor(
                            row.user_id,
                            public_session_id(self._session_ids, row.session_id),
                            row.agent_id,
                        ),
                        row.created_at,
                        row.notification_state,
                        payload if isinstance(payload, dict) else None,
                        isinstance(payload, EnvelopeDecodeError),
                    )
                )
        return result

    def append_scan_reminder(
        self,
        snapshot: Ticket,
        *,
        event_id: str,
        actor: EventActor,
        text: str,
        waiting: str | None = None,
        recipient: str | None = None,
        remote: bool = False,
        clear_ask: Callable[[TicketEvent], bool] | None = None,
    ) -> bool:
        """Append once under the ticket lock, only while its snapshot is current.

        A *recipient* delivers the reminder to that one session instead of the digest;
        *waiting* also clears that label, and needs a recipient.
        *clear_ask* can settle the latest ask under the same ticket lock.
        """
        _check_actor(actor, self._session_ids)
        if waiting is not None and recipient is None:
            raise TicketStoreError("a waiting wake requires both its label and recipient")
        if recipient is not None:
            recipient = self._session_ids.to_public(
                _stored_session(self._session_ids, recipient, "singleton recipient")
            )
        key = (current_workspace_id(), snapshot.project_id, snapshot.id)

        def write(session: Session) -> bool:
            row = get_envelope_row(session, SqlProjectTicket, key, with_for_update=True)
            if row is None or row.stage_id != snapshot.stage_id or row.labels != snapshot.labels:
                return False
            if row.next_event_position != snapshot.next_event_position:
                return False
            if session.get(SqlProjectTicketEvent, (*key, event_id)) is not None:
                return False
            if not _has_room(row, stage_move=False):
                return False
            payload: dict[str, Any] = {"text": text, "system_actor": "board-stall-scanner"}
            if waiting is not None:
                if not any(label == {"key": "waiting", "value": waiting} for label in row.labels):
                    return False
                row.labels = [label for label in row.labels if label["key"] != "waiting"]
                payload["changes"] = {"labels": row.labels}
            if clear_ask is not None and any(
                label["key"] == "needs-human" for label in row.labels
            ):
                try:
                    latest = select_envelope_rows(
                        session, _latest_event_query(key, "ask"), SqlProjectTicketEvent
                    )
                    latest_ask = _event(latest[0], self._session_ids) if latest else None
                except (EnvelopeDecodeError, EnvelopeCipherUnavailableError):
                    _logger.warning("Board scan skipped unreadable ask on T-%s", snapshot.number)
                    latest_ask = None
                if latest_ask is not None and clear_ask(latest_ask):
                    from omnigent.factory.asks import without_needs_human

                    row.labels = without_needs_human(row.labels)
                    payload["changes"] = {"labels": row.labels}
                    payload["cleared_needs_human"] = True
                    payload["cleared_by"] = "merge"
                    payload["text"] += " The merge ask was cleared because this PR has merged."
            if recipient is not None:
                # Version 1 readers defer unknown versions until the normal retry window ends.
                payload[BATCH_PAYLOAD_KEY] = {
                    "version": 2 if remote else 1,
                    "singleton": recipient,
                }
            event = _append(
                session,
                row,
                "execution",
                payload,
                actor,
                NOTIFICATION_SINGLETON_PENDING
                if recipient is not None
                else NOTIFICATION_DIGEST_PENDING,
                session_ids=self._session_ids,
            )
            event.id = _require_id(event_id, "event")
            flush_envelope_rows(session)
            return True

        return _sized(
            lambda: run_write_transaction(self._session_immediate, "append_scan_reminder", write)
        )

    def list_tickets_with_roles(
        self,
        project_id: str,
        *,
        stage_id: str | None = None,
        order: Literal["newest", "priority"] = "newest",
        owner: OwnerSelection = None,
        kind: str | None = None,
        stage_ids: Sequence[str] = (),
        after: str | None = None,
        limit: int = 50,
    ) -> tuple[Page[Ticket], dict[str, str | EnvelopeDecodeError]]:
        """Open a board page and role names through one cipher batch."""
        return self._list_tickets(
            project_id,
            stage_id=stage_id,
            order=order,
            owner=owner,
            kind=kind,
            stage_ids=stage_ids,
            after=after,
            limit=limit,
            include_roles=True,
        )

    def _list_tickets(
        self,
        project_id: str,
        *,
        stage_id: str | None = None,
        order: Literal["newest", "priority"] = "newest",
        owner: OwnerSelection = None,
        kind: str | None = None,
        stage_ids: Sequence[str] = (),
        after: str | None = None,
        limit: int = 50,
        include_roles: bool = False,
    ) -> tuple[Page[Ticket], dict[str, str | EnvelopeDecodeError]]:
        """A project's tickets, optionally in one stage and one indexed lane.

        Newest first by default; priority order requires a stage and no lane, and merges
        bounded ranges of ``ix_project_tickets_stage_priority`` in work order.
        Unfiltered, served by ``ix_project_tickets_stage`` or ``ix_project_tickets_created``.
        With *owner* or *kind* (see :func:`ticket_filter`), each stage is one range of
        the corresponding filter index: *stage_id*, or else each of the project's
        *stage_ids* (at most :data:`~omnigent.factory.stages.STAGES_MAX`), whose keys are
        merged before the page's rows are read. A row that leaves the listing between those
        reads is left out, so a page can be short, even empty: follow ``next_cursor``.

        :raises TicketStoreError: For a malformed filter or cursor, or a filter across
            stages without the project's *stage_ids*.
        """
        project_id = _require_id(project_id, "project")
        limit = _page_limit(limit, TICKET_PAGE_MAX)
        if order not in ("newest", "priority"):
            raise TicketStoreError("Choose newest or priority order")
        if order == "priority":
            if stage_id is None or owner is not None or kind is not None:
                raise TicketStoreError(
                    "priority order requires stage_id and no owner or kind filter"
                )
            return self._list_by_priority(
                project_id, stage_id, after, limit, include_roles=include_roles
            )
        lane = ticket_filter(owner=owner, kind=kind)
        cursor = None
        if after is not None:
            created_at, last_id = _split_cursor(after, 2)
            cursor = (_cursor_int(created_at), _require_id(last_id, "cursor"))
        if lane is not None and lane.values is not None and stage_id is not None:
            return self._list_across_stages(
                project_id, lane, [stage_id], cursor, limit, include_roles=include_roles
            )
        if lane is not None and stage_id is None:
            stages = list(dict.fromkeys(stage_ids))
            if not stages or len(stages) > STAGES_MAX:
                raise TicketStoreError(f"an owner filter reads 1 to {STAGES_MAX} stages")
            return self._list_across_stages(
                project_id, lane, stages, cursor, limit, include_roles=include_roles
            )
        if lane is not None and stage_id is not None:
            name = "list_filtered_tickets"
            stmt = (
                _cell(
                    _ticket_select(include_number=self._ticket_numbers_ready()),
                    project_id,
                    lane,
                    stage_id,
                )
                .where(*self._newest_after(cursor))
                .order_by(*_newest_in_cell(lane, self._dialect))
                .limit(limit + 1)
            )
        else:
            name = "list_tickets"
            stmt = _ticket_select(include_number=self._ticket_numbers_ready()).where(
                SqlProjectTicket.workspace_id == current_workspace_id(),
                SqlProjectTicket.project_id == project_id,
            )
            index = (
                "ix_project_tickets_created" if stage_id is None else "ix_project_tickets_stage"
            )
            stmt = stmt.with_hint(SqlProjectTicket, f"FORCE INDEX ({index})", dialect_name="mysql")
            if stage_id is not None:
                stmt = stmt.where(SqlProjectTicket.stage_id == stage_id)
            stmt = (
                stmt.where(*self._newest_after(cursor))
                .order_by(SqlProjectTicket.created_at.desc(), SqlProjectTicket.id.desc())
                .limit(limit + 1)
            )
        with self._session(name) as session:
            rows, names = self._open_page(session, stmt, project_id, include_roles=include_roles)
        tickets = [_ticket(row) for row in rows[:limit]]
        next_cursor = ticket_cursor(tickets[-1]) if len(rows) > limit and tickets else None
        return Page(tickets, next_cursor), names

    def _list_by_priority(
        self,
        project_id: str,
        stage_id: str,
        after: str | None,
        limit: int,
        *,
        include_roles: bool,
    ) -> tuple[Page[Ticket], dict[str, str | EnvelopeDecodeError]]:
        """Merge five bounded index ranges, then open only the requested page in one query."""
        levels = (1, 2, 3, 4, 0)
        cursor = None
        first = 0
        if after is not None:
            prefix, level, created_at, last_id = _split_cursor(after, 4)
            priority = _cursor_int(level, bits=32)
            if prefix != "p" or priority not in levels:
                raise TicketStoreError("malformed priority cursor")
            first = levels.index(priority)
            cursor = (_cursor_int(created_at), _require_id(last_id, "cursor"))
        ranges = []
        for index, priority in enumerate(levels[first:]):
            statement = (
                select(SqlProjectTicket.priority, SqlProjectTicket.created_at, SqlProjectTicket.id)
                .where(
                    SqlProjectTicket.workspace_id == current_workspace_id(),
                    SqlProjectTicket.project_id == project_id,
                    SqlProjectTicket.stage_id == stage_id,
                    SqlProjectTicket.priority == priority,
                    *(self._newest_after(cursor) if index == 0 else ()),
                )
                .with_hint(
                    SqlProjectTicket,
                    "FORCE INDEX (ix_project_tickets_stage_priority)",
                    dialect_name="mysql",
                )
                .order_by(SqlProjectTicket.created_at.desc(), SqlProjectTicket.id.desc())
                .limit(limit + 1)
            )
            ranges.append(select(statement.subquery()))
        candidates = (union_all(*ranges) if len(ranges) > 1 else ranges[0]).subquery()

        def ordering(columns: Any) -> tuple[Any, ...]:
            return (
                case((columns.priority == 0, 5), else_=columns.priority),
                columns.created_at.desc(),
                columns.id.desc(),
            )

        page = select(candidates).order_by(*ordering(candidates.c)).limit(limit + 1).subquery()
        statement = (
            _ticket_select(include_number=self._ticket_numbers_ready())
            .with_hint(SqlProjectTicket, "FORCE INDEX (PRIMARY)", dialect_name="mysql")
            .where(
                *_project_scope(project_id),
                SqlProjectTicket.id.in_(select(page.c.id)),
            )
            .order_by(*ordering(SqlProjectTicket))
        )
        with self._session("list_priority_tickets") as session:
            rows, names = self._open_page(
                session, statement, project_id, include_roles=include_roles
            )
        tickets = [_ticket(row) for row in rows[:limit]]
        next_cursor = None
        if len(rows) > limit and tickets:
            last = tickets[-1]
            next_cursor = f"p:{last.priority}:{ticket_cursor(last)}"
        return Page(tickets, next_cursor), names

    def _open_page(
        self, session: Session, stmt: Any, project_id: str, *, include_roles: bool
    ) -> tuple[list[SqlProjectTicket], dict[str, str | EnvelopeDecodeError]]:
        """A page's ticket rows, with the project's role names in the same cipher batch
        when *include_roles*."""
        if include_roles:
            rows, names, _ = self._open_project_page(session, stmt, project_id)
            return rows, names
        return select_envelope_rows(session, stmt, SqlProjectTicket), {}

    def _list_across_stages(
        self,
        project_id: str,
        lane: TicketFilter,
        stages: Sequence[str],
        cursor: tuple[int, str] | None,
        limit: int,
        *,
        include_roles: bool = False,
    ) -> tuple[Page[Ticket], dict[str, str | EnvelopeDecodeError]]:
        """One filter's page across *stages*: each stage's next keys from the filter's
        index, read in one statement so a ticket moving between stages is seen once, merged
        newest first, then only the rows the page returns, by primary key."""
        lanes = (
            [lane]
            if lane.values is None
            else [TicketFilter(lane.field, value) for value in lane.values]
        )
        ranges = [
            select(
                _cell(
                    select(SqlProjectTicket.created_at, SqlProjectTicket.id),
                    project_id,
                    selected,
                    stage,
                )
                .where(*self._newest_after(cursor))
                .order_by(*_newest_in_cell(selected, self._dialect))
                .limit(limit + 1)
                .subquery()
            )
            for stage in stages
            for selected in lanes
        ]
        statement = (
            (union_all(*ranges) if len(ranges) > 1 else ranges[0])
            if lane.values is None
            else _merge_key_ranges(ranges, limit)
        )
        rows: list[SqlProjectTicket] = []
        names: dict[str, str | EnvelopeDecodeError] = {}
        numbers_ready = self._ticket_numbers_ready()
        with self._session("list_filtered_tickets") as session:
            keys = session.execute(statement)
            newest = sorted({(created_at, ticket_id) for created_at, ticket_id in keys})
            newest = newest[::-1][: limit + 1]
            chosen = [ticket_id for _created_at, ticket_id in newest[:limit]]
            # A row may change after its key was read, where statements don't share one
            # snapshot; only rows still in the listing are returned.
            by_id = _hinted(
                _ticket_select(include_number=numbers_ready).where(
                    *_project_scope(project_id),
                    SqlProjectTicket.id.in_(chosen),
                    _matches(lane),
                    SqlProjectTicket.stage_id.in_(stages),
                ),
                "PRIMARY",
            )
            if chosen:
                rows, names = self._open_page(
                    session, by_id, project_id, include_roles=include_roles
                )
            found = {row.id: _ticket(row) for row in rows}
        tickets = [found[ticket_id] for ticket_id in chosen if ticket_id in found]
        if len(newest) <= limit:
            return Page(tickets), names
        created_at, last_id = newest[limit - 1]
        return Page(tickets, f"{created_at}:{last_id}"), names

    def filter_lanes(
        self, project_id: str, field: str, *, after: str | None = None
    ) -> FilterLanes:
        """One page of the distinct values of filter *field* among a project's tickets, in
        index order, resuming past *after*, the last value of the previous page.

        A skip scan of the filter's index: one seek for each value, at most
        :data:`FILTER_LANES_MAX` + 1 of them. The last page also probes once for tickets
        without a value, so it alone reports them.
        """
        project_id = _require_id(project_id, "project")
        column, index = _filter_index(field)
        last = None
        if after is not None:
            start = ticket_filter(**{field: after})
            if start is None or start.value is None:
                raise TicketStoreError("malformed lane cursor")
            last = start.value
        values: list[str] = []
        # Order by the index's whole key, not just its first column: the plan and the next
        # value are the same, and keyset query checks refuse a partial key.
        index_key = (
            column,
            SqlProjectTicket.stage_id,
            SqlProjectTicket.created_at,
            SqlProjectTicket.id,
        )
        with self._session("list_ticket_filter_values") as session:
            while len(values) <= FILTER_LANES_MAX:
                past = column.is_not(None) if last is None else column > last
                seek = select(column).where(*_project_scope(project_id), past)
                last = session.scalar(_hinted(seek, index).order_by(*index_key).limit(1))
                if last is None:
                    break
                values.append(last)
            has_more = len(values) > FILTER_LANES_MAX
            has_none = False
            if not has_more:
                probe = select(SqlProjectTicket.id).where(
                    *_project_scope(project_id), column.is_(None)
                )
                has_none = session.scalar(_hinted(probe, index).limit(1)) is not None
        return FilterLanes(values[:FILTER_LANES_MAX], has_none, has_more)

    def filter_counts(
        self,
        project_id: str,
        field: str,
        values: Sequence[str],
        stage_ids: Sequence[str],
        *,
        cap: int,
    ) -> dict[tuple[str, str], int]:
        """How many tickets each ``(value, stage)`` cell holds, counting at most ``cap + 1``,
        so a count above *cap* means "more than *cap*".

        *values* are filter values as :func:`ticket_filter` takes them, at most
        :data:`FILTER_COUNT_LANES_MAX`, and *stage_ids* at most
        :data:`~omnigent.factory.stages.STAGES_MAX`. Each count is one bounded range of the
        filter's index.
        """
        project_id = _require_id(project_id, "project")
        _filter_index(field)
        values, stage_ids = list(dict.fromkeys(values)), list(dict.fromkeys(stage_ids))
        if len(values) > FILTER_COUNT_LANES_MAX or len(stage_ids) > STAGES_MAX:
            raise TicketStoreError(
                f"count at most {FILTER_COUNT_LANES_MAX} values across {STAGES_MAX} stages"
            )
        lanes = {value: _field_filter(field, value) for value in values}
        counts: dict[tuple[str, str], int] = {}
        with self._session("count_tickets_by_filter") as session:
            for value, lane in lanes.items():
                for stage_id in stage_ids:
                    cell = _cell(select(SqlProjectTicket.id), project_id, lane, stage_id)
                    in_cell = cell.limit(cap + 1).subquery()
                    counts[value, stage_id] = (
                        session.scalar(select(func.count()).select_from(in_cell)) or 0
                    )
        return counts

    def stage_counts(
        self, project_id: str, stage_ids: Sequence[str], *, cap: int
    ) -> dict[str, int]:
        """How many of a project's tickets are in each of *stage_ids*, counting at most
        ``cap + 1`` in each, so a count above *cap* means "more than *cap*".

        Each count is one bounded range of ``ix_project_tickets_stage``.
        """
        project_id = _require_id(project_id, "project")
        counts: dict[str, int] = {}
        with self._session("count_tickets_by_stage") as session:
            for stage_id in dict.fromkeys(stage_ids):
                in_stage = (
                    select(SqlProjectTicket.id)
                    .with_hint(
                        SqlProjectTicket,
                        "FORCE INDEX (ix_project_tickets_stage)",
                        dialect_name="mysql",
                    )
                    .where(
                        SqlProjectTicket.workspace_id == current_workspace_id(),
                        SqlProjectTicket.project_id == project_id,
                        SqlProjectTicket.stage_id == stage_id,
                    )
                    .limit(cap + 1)
                    .subquery()
                )
                counts[stage_id] = session.scalar(select(func.count()).select_from(in_stage)) or 0
        return counts

    def update_ticket(
        self,
        project_id: str,
        ticket_id: str,
        *,
        actor: EventActor,
        title: str | None = None,
        description: str | None = None,
        stage_id: str | None = None,
        labels: Iterable[dict[str, str]] | None = None,
        related_ids: Sequence[str] | None = None,
        payload: dict[str, Any] | None = None,
    ) -> Ticket | None:
        """Change the given fields and record an ``updated`` event; ``None`` when missing.

        A stage move on its own may use the events :data:`STAGE_MOVE_RESERVE` keeps.
        """
        key = self._ticket_key(project_id, ticket_id)
        if key is None:
            return None
        _check_actor(actor, self._session_ids)
        changes: dict[str, Any] = {}
        if title is not None:
            changes["title"] = title
        if description is not None:
            changes["description"] = description
        if stage_id is not None:
            changes["stage_id"] = stage_id
        if labels is not None:
            changes["labels"] = _labels(labels)
        if related_ids is not None:
            changes["related_ids"] = _pack_related(related_ids)
        numbers_ready = self._ticket_numbers_ready()

        def write(session: Session) -> Ticket | None:
            row = _ticket_row(
                session,
                key,
                include_number=numbers_ready,
                with_for_update=True,
            )
            if row is None:
                return None
            moves = stage_id != row.stage_id and _moves_alone(row.labels, changes)
            routine = "labels" in changes and _label_edit_routine(row.labels, changes["labels"])
            raised = "labels" in changes and _raises_needs_human(row.labels, changes["labels"])
            for name, value in changes.items():
                setattr(row, name, value)
            _keep_filter_columns(session, row)
            _append(
                session,
                row,
                "updated",
                payload or {},
                actor,
                stage_move=moves,
                session_ids=self._session_ids,
                label_routine=routine,
                needs_human_raised=raised,
            )
            flush_envelope_rows(session)
            return _ticket(row)

        return _sized(
            lambda: run_write_transaction(self._session_immediate, "update_ticket", write)
        )

    # ── Parent and child links ──────────────────────────────────────────────

    def _ref(self, project_id: str, ticket_id: str) -> TicketRef | None:
        key = self._ticket_key(project_id, ticket_id)
        return TicketRef(key[1], key[2]) if key is not None else None

    def get_family(self, project_id: str, ticket_id: str) -> TicketFamily | None:
        """A ticket's parent and ordered children; ``None`` when the ticket is missing."""
        ref = self._ref(project_id, ticket_id)
        if ref is None:
            return None
        with self._session("select_ticket_family") as session:
            row = session.execute(
                select(SqlProjectTicket.parent_ref, SqlProjectTicket.child_refs).where(
                    SqlProjectTicket.workspace_id == current_workspace_id(),
                    SqlProjectTicket.project_id == ref.project_id,
                    SqlProjectTicket.id == ref.ticket_id,
                )
            ).one_or_none()
        if row is None:
            return None
        return TicketFamily(_unpack_ref(row[0]), _unpack_refs(row[1]))

    def place_child(
        self,
        parent: TicketRef,
        child: TicketRef,
        *,
        position: int | None,
        actor: EventActor,
    ) -> FamilyWrite | None:
        """Insert *child* into *parent*'s ordered children at *position*, or move it there.

        *position* counts from 0 and is clamped to the list; ``None`` puts the child
        last. Both tickets are locked, in a fixed order, so concurrent placements
        can't interleave. A child has one parent: one placed elsewhere must be removed
        there first, though a back-link its parent no longer backs is overwritten. A
        placement that would make a ticket its own ancestor is refused; the depth limit
        counts only the parent's ancestors, so it bounds lookups rather than total depth.
        The child's side of the link is recorded in its activity only while that has
        room, so a full log can't strand it.

        :returns: What was written, or ``None`` when either ticket is missing. Moving a
            child to where it already is writes nothing and records no events.
        :raises TicketStoreError: For a refused placement.
        """
        found_parent = self._ref(parent.project_id, parent.ticket_id)
        found_child = self._ref(child.project_id, child.ticket_id)
        if found_parent is None or found_child is None:
            return None
        parent, child = found_parent, found_child
        if parent == child:
            raise TicketStoreError("A ticket can't be its own child")
        if position is not None and position < 0:
            raise TicketStoreError("position must be 0 or more")
        _check_actor(actor, self._session_ids)
        numbers_ready = self._ticket_numbers_ready()

        def write(session: Session) -> FamilyWrite | None:
            rows: dict[TicketRef, SqlProjectTicket] = {}
            for ref in sorted((parent, child)):
                row = _family_row(session, ref, include_number=numbers_ready, lock=True)
                if row is None:
                    return None
                rows[ref] = row
            return _link_child_rows(
                session,
                parent,
                child,
                rows[parent],
                rows[child],
                position=position,
                actor=actor,
                session_ids=self._session_ids,
            )

        return _sized(lambda: run_write_transaction(self._session_immediate, "place_child", write))

    def remove_child(
        self, parent: TicketRef, child: TicketRef, *, actor: EventActor
    ) -> FamilyWrite | None:
        """Take *child* out of *parent*'s children and clear its back-link.

        A child that no longer exists is still taken out of the list, and removal works
        on tickets whose activity is full; it's recorded where there's room.

        :returns: What was written, or ``None`` when the parent is missing.
        :raises TicketStoreError: When *child* isn't one of *parent*'s children.
        """
        found_parent = self._ref(parent.project_id, parent.ticket_id)
        found_child = self._ref(child.project_id, child.ticket_id)
        if found_parent is None or found_child is None:
            return None
        parent, child = found_parent, found_child
        _check_actor(actor, self._session_ids)
        numbers_ready = self._ticket_numbers_ready()

        def write(session: Session) -> FamilyWrite | None:
            rows: dict[TicketRef, SqlProjectTicket | None] = {}
            for ref in sorted({parent, child}):
                rows[ref] = _family_row(session, ref, include_number=numbers_ready, lock=True)
            parent_row, child_row = rows[parent], rows[child]
            if parent_row is None:
                return None
            children = _unpack_refs(parent_row.child_refs)
            if child not in children:
                raise TicketStoreError("That ticket isn't one of this ticket's children")
            index = children.index(child)
            children.remove(child)
            parent_row.child_refs = _pack_refs(children)
            parent_events = _note_link(
                session,
                parent_row,
                {
                    "changes": {
                        "children": {"action": "removed", **child.view(), "position": index}
                    }
                },
                actor,
                session_ids=self._session_ids,
            )
            child_events = []
            if child_row is not None and _unpack_ref(child_row.parent_ref) == parent:
                child_row.parent_ref = None
                child_events = _note_link(
                    session,
                    child_row,
                    {"changes": {"parent": None}},
                    actor,
                    session_ids=self._session_ids,
                )
            flush_envelope_rows(session)
            return FamilyWrite(
                _family(parent_row),
                _ticket(parent_row),
                [_event(event, self._session_ids) for event in parent_events],
                _ticket(child_row) if child_row is not None else None,
                [_event(event, self._session_ids) for event in child_events],
            )

        return _sized(
            lambda: run_write_transaction(self._session_immediate, "remove_child", write)
        )

    def replace_child(
        self, parent: TicketRef, old: TicketRef, new: TicketRef, *, actor: EventActor
    ) -> tuple[FamilyWrite, FamilyWrite] | None:
        """Put *new* in *old*'s place among *parent*'s children, in one transaction.

        *old* loses its back-link. The count never grows, so a full list still swaps, and
        a failure leaves both as they were. Checks are :meth:`place_child`'s.

        :returns: What was written for *new*, with all of *parent*'s events, and for *old*;
            or ``None`` when any ticket is missing.
        :raises TicketStoreError: When *old* isn't one of *parent*'s children, or for a
            refused placement.
        """
        refs = [self._ref(ref.project_id, ref.ticket_id) for ref in (parent, old, new)]
        if any(ref is None for ref in refs):
            return None
        parent, old, new = cast("list[TicketRef]", refs)
        if len({parent, old, new}) < 3:
            raise TicketStoreError("A ticket can't take its own place")
        _check_actor(actor, self._session_ids)
        numbers_ready = self._ticket_numbers_ready()

        def write(session: Session) -> tuple[FamilyWrite, FamilyWrite] | None:
            rows: dict[TicketRef, SqlProjectTicket] = {}
            for ref in sorted((parent, old, new)):
                row = _family_row(session, ref, include_number=numbers_ready, lock=True)
                if row is None:
                    return None
                rows[ref] = row
            parent_row, old_row = rows[parent], rows[old]
            children = _unpack_refs(parent_row.child_refs)
            if old not in children:
                raise TicketStoreError("That ticket isn't one of this ticket's children")
            index = children.index(old)
            children.remove(old)
            parent_row.child_refs = _pack_refs(children)
            removed = _note_link(
                session,
                parent_row,
                {"changes": {"children": {"action": "removed", **old.view(), "position": index}}},
                actor,
                session_ids=self._session_ids,
            )
            detached: list[SqlProjectTicketEvent] = []
            if _unpack_ref(old_row.parent_ref) == parent:
                old_row.parent_ref = None
                detached = _note_link(
                    session,
                    old_row,
                    {"changes": {"parent": None}},
                    actor,
                    session_ids=self._session_ids,
                )
            added = _link_child_rows(
                session,
                parent,
                new,
                parent_row,
                rows[new],
                position=index,
                actor=actor,
                session_ids=self._session_ids,
            )
            events = [_event(event, self._session_ids) for event in removed]
            gone = FamilyWrite(
                added.family,
                added.parent,
                [],
                _ticket(old_row),
                [_event(event, self._session_ids) for event in detached],
            )
            return replace(added, parent_events=[*events, *added.parent_events]), gone

        return _sized(
            lambda: run_write_transaction(self._session_immediate, "replace_child", write)
        )

    def edit_ticket(
        self,
        project_id: str,
        ticket_id: str,
        *,
        actor: EventActor,
        edit: TicketEdit,
        lock_project: bool = False,
        check_project: Callable[[Session, Project], None] | None = None,
        latest_kind: str | None = None,
    ) -> tuple[Ticket, list[TicketEvent]] | None:
        """Apply the change *edit* chooses from the locked ticket, with its events, at once.

        With *lock_project*, the project row is locked first and passed to *edit*, the
        order a stage edit locks in, so what *edit* checks against the project holds
        until this commits. With *latest_kind*, the ticket's latest event of that kind
        is read under the ticket's lock and passed too. A stage move on its own, and a
        comment that belongs to it, may use the events :data:`STAGE_MOVE_RESERVE` keeps.
        A comment that settles a session's handoffs settles them in this transaction.
        *check_project* runs under both locks using the write session.

        :returns: The ticket and the events recorded, or ``None`` when the ticket (or,
            with *lock_project*, its project) is missing.
        :raises TicketEventCapError: When the ticket has no room for the events.
        """
        if check_project is not None and not lock_project:
            raise ValueError("A transactional project check requires the project lock")
        key = self._ticket_key(project_id, ticket_id)
        if key is None:
            return None
        _check_actor(actor, self._session_ids)
        if latest_kind is not None:
            _check_kinds([latest_kind])
        numbers_ready = self._ticket_numbers_ready()

        def write(session: Session) -> tuple[Ticket, list[TicketEvent]] | None:
            project = _lock_project(session, key[1]) if lock_project else None
            if lock_project and project is None:
                return None
            row = _ticket_row(
                session,
                key,
                include_number=numbers_ready,
                with_for_update=True,
            )
            if row is None:
                return None
            if check_project is not None and project is not None:
                check_project(session, project)
            latest = (
                session.execute(_latest_event_query(key, latest_kind)).scalars().first()
                if latest_kind is not None
                else None
            )
            change = edit(
                project,
                _ticket(row),
                _event(latest, self._session_ids) if latest is not None else None,
            )
            _check_kinds(kind for kind, _ in change.events)
            changed = _changed_fields(row, change)
            events: list[SqlProjectTicketEvent] = []
            stage_move = _moves_alone(row.labels, changed)
            if changed:
                routine = "labels" in changed and _label_edit_routine(
                    row.labels, changed["labels"]
                )
                raised = "labels" in changed and _raises_needs_human(row.labels, changed["labels"])
                for name, value in changed.items():
                    setattr(row, name, value)
                events.append(
                    _append(
                        session,
                        row,
                        "updated",
                        change.payload,
                        actor,
                        stage_move=stage_move,
                        session_ids=self._session_ids,
                        label_routine=routine,
                        needs_human_raised=raised,
                    )
                )
            if change.comment is not None:
                with_move = stage_move and change.comment_with_move
                comment = _append(
                    session,
                    row,
                    "comment",
                    change.comment,
                    actor,
                    stage_move=with_move,
                    session_ids=self._session_ids,
                )
                events.append(comment)
                if change.settles_handoffs_for is not None:
                    _settle_handoffs(
                        session,
                        key,
                        session_id=change.settles_handoffs_for,
                        before=comment.position,
                    )
            events += [
                _append(session, row, kind, payload, actor, session_ids=self._session_ids)
                for kind, payload in change.events
            ]
            if events and change.latest_update is not None:
                row.latest_update = change.latest_update
            if changed or events:
                _keep_filter_columns(session, row)
            flush_envelope_rows(session)
            return _ticket(row), [_event(event, self._session_ids) for event in events]

        return _sized(lambda: run_write_transaction(self._session_immediate, "edit_ticket", write))

    # ── Events ──────────────────────────────────────────────────────────────

    def append_event(
        self,
        project_id: str,
        ticket_id: str,
        *,
        kind: str,
        payload: dict[str, Any],
        actor: EventActor,
        latest_update: str | None = None,
        notification_state: int = NOTIFICATION_PENDING,
        event_id: str | None = None,
        ordinary_reserve: int = 0,
    ) -> TicketEvent | None:
        """Append at the next position. A missing ticket or repeated event ID returns ``None``.

        A ``comment`` also counts toward the ticket's comment count. The ticket row
        is locked for the append, so positions stay unique and gap-free.
        A positive ``ordinary_reserve`` returns ``None`` if appending would leave
        fewer ordinary positions than requested.

        :raises TicketEventCapError: When the ticket has no room left for it.
        """
        if kind not in EVENT_KINDS:
            raise TicketStoreError(f"unknown event kind {kind!r}")
        _require_state(notification_state)
        key = self._ticket_key(project_id, ticket_id)
        if key is None:
            return None
        _check_actor(actor, self._session_ids)

        def write(session: Session) -> TicketEvent | None:
            row = get_envelope_row(session, SqlProjectTicket, key, with_for_update=True)
            if row is None:
                return None
            if ordinary_reserve > 0 and not _has_room(
                row, stage_move=False, reserve=ordinary_reserve
            ):
                return None
            if latest_update is not None:
                row.latest_update = latest_update
            event = _append(
                session,
                row,
                kind,
                payload,
                actor,
                notification_state,
                session_ids=self._session_ids,
                event_id=event_id,
            )
            flush_envelope_rows(session)
            return _event(event, self._session_ids)

        try:
            return _sized(
                lambda: run_write_transaction(
                    self._session_immediate, "append_ticket_event", write
                )
            )
        except IntegrityError as exc:
            # Let the transaction roll back the position increment before accepting a duplicate.
            if event_id is not None and _duplicate_event_id(exc):
                return None
            raise

    def list_events(
        self,
        project_id: str,
        ticket_id: str,
        *,
        after: str | None = None,
        since_position: int | None = None,
        limit: int = 50,
        newest_first: bool = False,
        before_position: int | None = None,
    ) -> Page[TicketEvent]:
        """Page events by position, optionally below a ticket snapshot's watermark."""
        key = self._ticket_key(project_id, ticket_id)
        if key is None:
            return Page([])
        limit = _page_limit(limit, EVENT_PAGE_MAX)
        workspace_id, project, ticket = key
        stmt = select(SqlProjectTicketEvent).where(
            SqlProjectTicketEvent.workspace_id == workspace_id,
            SqlProjectTicketEvent.project_id == project,
            SqlProjectTicketEvent.ticket_id == ticket,
        )
        stmt = stmt.with_hint(
            SqlProjectTicketEvent,
            "FORCE INDEX (ix_project_ticket_events_position)",
            dialect_name="mysql",
        )
        cursor = None
        if after is not None:
            position, last_id = _split_cursor(after, 2)
            cursor = (_cursor_int(position, bits=32), _require_id(last_id, "cursor"))
        # Ascending pages use the stronger lower bound; reverse pages need both bounds.
        use_cursor = cursor is not None and (
            newest_first or since_position is None or since_position < cursor[0]
        )
        if use_cursor and cursor is not None:
            stmt = stmt.where(
                keyset_after(
                    self._dialect,
                    (SqlProjectTicketEvent.position, SqlProjectTicketEvent.id),
                    cursor,
                    descending=newest_first,
                )
            )
        if since_position is not None and (newest_first or not use_cursor):
            stmt = stmt.where(SqlProjectTicketEvent.position > since_position)
        if before_position is not None:
            stmt = stmt.where(SqlProjectTicketEvent.position < before_position)
        order = (SqlProjectTicketEvent.position, SqlProjectTicketEvent.id)
        stmt = stmt.order_by(
            *(column.desc() if newest_first else column for column in order)
        ).limit(limit + 1)
        with self._session("list_ticket_events") as session:
            rows = select_envelope_rows(session, stmt, SqlProjectTicketEvent)
        page = rows[:limit]
        next_cursor = f"{page[-1].position}:{page[-1].id}" if len(rows) > limit and page else None
        return Page([_event(row, self._session_ids) for row in page], next_cursor)

    def list_events_of_kind(
        self,
        project_id: str,
        ticket_id: str,
        kind: str,
        *,
        after: str | None = None,
        limit: int = 50,
    ) -> Page[TicketEvent]:
        """A ticket's events of *kind*, newest first.

        Served by ``ix_project_ticket_events_kind``.
        """
        _check_kinds([kind])
        key = self._ticket_key(project_id, ticket_id)
        if key is None:
            return Page([])
        limit = _page_limit(limit, EVENT_PAGE_MAX)
        workspace_id, project, ticket = key
        stmt = select(SqlProjectTicketEvent).where(
            SqlProjectTicketEvent.workspace_id == workspace_id,
            SqlProjectTicketEvent.project_id == project,
            SqlProjectTicketEvent.ticket_id == ticket,
            SqlProjectTicketEvent.kind == EVENT_KINDS[kind],
        )
        if after is not None:
            position, last_id = _split_cursor(after, 2)
            stmt = stmt.where(
                keyset_after(
                    self._dialect,
                    (SqlProjectTicketEvent.position, SqlProjectTicketEvent.id),
                    (_cursor_int(position, bits=32), _require_id(last_id, "cursor")),
                    descending=True,
                )
            )
        stmt = stmt.order_by(
            SqlProjectTicketEvent.position.desc(), SqlProjectTicketEvent.id.desc()
        ).limit(limit + 1)
        with self._session("list_ticket_events_of_kind") as session:
            rows = select_envelope_rows(session, stmt, SqlProjectTicketEvent)
        page = rows[:limit]
        next_cursor = f"{page[-1].position}:{page[-1].id}" if len(rows) > limit and page else None
        return Page([_event(row, self._session_ids) for row in page], next_cursor)

    def first_event(
        self, project_id: str, ticket_id: str, kind: str
    ) -> PendingNotification | None:
        """Read the real first event's metadata before deciding whether to open its payload."""
        key = self._ticket_key(project_id, ticket_id)
        if key is None or kind not in EVENT_KINDS:
            return None
        query = _first_event_query(key, kind).options(
            defer(SqlProjectTicketEvent.payload, raiseload=True)
        )
        with self._session("select_first_ticket_event") as session:
            row = session.execute(query).scalars().first()
            return _pending_event(row, self._session_ids) if row is not None else None

    def board_asks(self, project_id: str, tickets: Sequence[Ticket]) -> dict[str, TicketEvent]:
        """Read a bounded candidate page's latest asks.

        Every event is one full-key index seek; envelopes open together so encrypted
        responders do not require one external decryption request per ticket.
        """
        project_id = _require_id(project_id, "project")
        if len(tickets) > TICKET_PAGE_MAX:
            raise TicketStoreError("board context exceeds the ticket page limit")
        if any(ticket.project_id != project_id for ticket in tickets):
            raise TicketStoreError("board context is outside the project")
        latest: dict[str, TicketEvent] = {}
        if not tickets:
            return latest
        with self._session("select_board_filter_context") as session:
            raw = []
            for ticket in tickets:
                if not any(label["key"] == "needs-human" for label in ticket.labels):
                    continue
                key = (current_workspace_id(), project_id, ticket.id)
                raw.extend(
                    session.execute(
                        envelope_row_query(_latest_event_query(key, "ask"), SqlProjectTicketEvent)
                    )
                )
            for row in open_envelope_rows(raw, SqlProjectTicketEvent):
                latest[row.ticket_id] = _event(row, self._session_ids)
        return latest

    def latest_event(
        self, project_id: str, ticket_id: str, kind: str, *, session: Session | None = None
    ) -> TicketEvent | None:
        """The ticket's latest event of *kind*, served by ``ix_project_ticket_events_kind``."""
        key = self._ticket_key(project_id, ticket_id)
        if key is None or kind not in EVENT_KINDS:
            return None
        with (
            nullcontext(session)
            if session is not None
            else self._session("select_latest_ticket_event")
        ) as read:
            row = read.execute(_latest_event_query(key, kind)).scalars().first()
            return _event(row, self._session_ids) if row is not None else None

    def recent_events(
        self, project_id: str, ticket_id: str, kind: str, *, before: int, limit: int = 20
    ) -> list[TicketEvent]:
        """Up to *limit* of the ticket's latest events of *kind* at positions below
        *before*, newest first, served by ``ix_project_ticket_events_kind``."""
        key = self._ticket_key(project_id, ticket_id)
        if key is None or kind not in EVENT_KINDS:
            return []
        stmt = (
            _latest_event_query(key, kind)
            .where(SqlProjectTicketEvent.position < before)
            .limit(_page_limit(limit, EVENT_PAGE_MAX))
        )
        with self._session("list_recent_ticket_events") as session:
            return [
                _event(row, self._session_ids)
                for row in select_envelope_rows(session, stmt, SqlProjectTicketEvent)
            ]

    def awaiting_worker(
        self, project_id: str, ticket_id: str, *, session_id: str | None = None
    ) -> bool:
        """Whether a handed-off comment awaits this session (or any worker when omitted).

        Reads the same newest pages a reply settles, so it agrees with what the
        session's next reply would answer.
        """
        key = self._ticket_key(project_id, ticket_id)
        if key is None:
            return False
        with self._session("select_ticket_awaiting_worker") as session:
            return any(
                session_id is None
                or session_id in row.payload.get(HANDOFF_PAYLOAD_KEY, {}).get("pending", [])
                for row in _awaiting_events(session, key)
            )

    def pending_notifications(
        self,
        states: Sequence[int],
        *,
        after: str | None = None,
        limit: int = OUTBOX_PAGE_MAX,
    ) -> Page[PendingNotification]:
        """Payload-free events in *states*, across workspaces, for the delivery worker.

        Each state is one bounded range scan of ``ix_project_ticket_events_notification``
        in index order; the scans merge into one page ordered by
        ``(workspace, project, ticket, position, id)``.

        :raises TicketStoreError: When a state is not in :data:`NOTIFICATION_STATES`.
        """
        limit = _page_limit(limit, OUTBOX_PAGE_MAX)
        wanted = list(dict.fromkeys(_require_state(state) for state in states))
        cursor: tuple[int, str, str, int, str] | None = None
        if after is not None:
            workspace, project, ticket, position, last_id = _split_cursor(after, 5)
            cursor = (
                _cursor_int(workspace),
                _require_id(project, "cursor"),
                _require_id(ticket, "cursor"),
                _cursor_int(position, bits=32),
                _require_id(last_id, "cursor"),
            )
        order = (
            SqlProjectTicketEvent.workspace_id,
            SqlProjectTicketEvent.project_id,
            SqlProjectTicketEvent.ticket_id,
            SqlProjectTicketEvent.position,
            SqlProjectTicketEvent.id,
        )
        per_state: list[list[SqlProjectTicketEvent]] = []
        with self._session("list_pending_ticket_notifications") as session:
            for state in wanted:
                stmt = (
                    select(SqlProjectTicketEvent)
                    .options(defer(SqlProjectTicketEvent.payload, raiseload=True))
                    .where(SqlProjectTicketEvent.notification_state == state)
                )
                if cursor is not None:
                    stmt = stmt.where(keyset_after(self._dialect, order, cursor))
                stmt = (
                    stmt.with_hint(
                        SqlProjectTicketEvent,
                        "FORCE INDEX (ix_project_ticket_events_notification)",
                        "mysql",
                    )
                    .order_by(*order)
                    .limit(limit + 1)
                )
                per_state.append(list(session.execute(stmt).scalars()))
        merged = list(
            heapq.merge(
                *per_state,
                key=lambda row: (
                    row.workspace_id,
                    row.project_id,
                    row.ticket_id,
                    row.position,
                    row.id,
                ),
            )
        )
        unique = {
            (row.workspace_id, row.project_id, row.ticket_id, row.position, row.id): row
            for row in merged
        }
        merged = list(unique.values())
        page = merged[:limit]
        next_cursor = None
        if len(merged) > limit and page:
            last = page[-1]
            next_cursor = (
                f"{last.workspace_id}:{last.project_id}:{last.ticket_id}:{last.position}:{last.id}"
            )
        return Page(
            [_pending_event(row, self._session_ids) for row in page],
            next_cursor,
        )

    def notification_owner_generation(self, owner_id: str) -> str | None:
        """Read the live owner's generation without a request-scoped identity lookup."""
        with self._session("read_notification_owner_generation") as session:
            return session.scalar(
                select(SqlUser.account_generation).where(
                    SqlUser.workspace_id == current_workspace_id(),
                    SqlUser.id == owner_id,
                    SqlUser.deleted_at.is_(None),
                )
            )

    def notification_event(self, event: PendingNotification | TicketEvent) -> TicketEvent | None:
        """Load an outbox event only after its workspace and project gates pass."""
        if current_workspace_id() != event.workspace_id:
            raise TicketStoreError("notification payload requires its workspace scope")
        with self._session("select_ticket_notification_event") as session:
            row = get_envelope_row(
                session,
                SqlProjectTicketEvent,
                (event.workspace_id, event.project_id, event.ticket_id, event.id),
            )
            return _event(row, self._session_ids) if row is not None else None

    def notification_events(
        self, events: Sequence[PendingNotification]
    ) -> dict[str, TicketEvent | EnvelopeDecodeError]:
        """Open one gated outbox page, retaining damage in its event's slot."""
        if len(events) > OUTBOX_PAGE_MAX:
            raise TicketStoreError("notification page exceeds its bound")
        workspace = current_workspace_id()
        if any(event.workspace_id != workspace for event in events):
            raise EnvelopeWorkspaceError("notification page requires its workspace scope")
        if not events:
            return {}
        table = SqlProjectTicketEvent
        query = (
            select(table)
            .prefix_with(
                f"/*+ MAX_EXECUTION_TIME({NOTIFICATION_PAGE_MAX_EXECUTION_MS}) */",
                dialect="mysql",
            )
            .prefix_with(
                "/* queryName=omnigent.factory.ticket_store.select_ticket_notification_page */",
                dialect="mysql",
            )
            .with_hint(table, "FORCE INDEX (PRIMARY)", dialect_name="mysql")
            .where(
                table.workspace_id == workspace,
                tuple_(table.project_id, table.ticket_id, table.id).in_(
                    [(event.project_id, event.ticket_id, event.id) for event in events]
                ),
            )
            .limit(OUTBOX_PAGE_MAX)
        )
        with self._session("select_ticket_notification_page") as session:
            rows = list(session.execute(envelope_row_query(query, table)))
            payloads = open_json_envelope_page(
                workspace,
                [row[1] for row in rows],
                max_stored_bytes=PROJECT_TICKET_EVENT_PAYLOAD_MAX_STORED_BYTES,
                domain=FACTORY_ENVELOPE_DOMAIN,
            )
            result: dict[str, TicketEvent | EnvelopeDecodeError] = {}
            for (row, _stored), payload in zip(rows, payloads, strict=True):
                if not isinstance(payload, dict | EnvelopeDecodeError):
                    payload = EnvelopeDecodeError("notification payload must be an object")
                if isinstance(payload, EnvelopeDecodeError):
                    record_unreadable_row(
                        table, (workspace, row.project_id, row.ticket_id, row.id)
                    )
                    result[row.id] = payload
                else:
                    set_committed_value(row, "payload", payload)
                    result[row.id] = _event(row, self._session_ids)
            return result

    def set_notification_state(
        self,
        event: TicketEvent | PendingNotification,
        state: int,
        *,
        expected: int | None = None,
        worker_session_ids: Sequence[str] | None = None,
    ) -> bool:
        """Move only from the event's observed state, or an explicit post-transition state."""
        _require_state(state)
        if expected is not None:
            event = replace(event, notification_state=expected)
        _require_state(event.notification_state)
        if worker_session_ids is not None or state == NOTIFICATION_AWAITING_WORKER:
            return (
                self._set_notification_handoff(event, state, worker_session_ids=worker_session_ids)
                is not None
            )

        def write(session: Session) -> bool:
            return _update_notifications(session, [(event, state)])

        return run_write_transaction(
            self._session_immediate, "update_ticket_notification_state", write
        )

    def reserve_notification_route(
        self,
        event: TicketEvent,
        candidate: dict[str, Any],
        *,
        notices: Sequence[tuple[str, str, str]] = (),
    ) -> TicketEvent | None:
        """Freeze the next tier, or reuse the tier another owner already chose."""

        def reserve(route: dict[str, Any], session: Session) -> dict[str, Any]:
            if route.get("current"):
                return route
            recipients = {item["session"] for item in candidate["deliveries"]}
            if not candidate["hold"] and any(
                saved and session_id not in recipients
                for session_id, saved in route.get("done", {}).items()
            ):
                return route
            if route.get("after") and not candidate.get("after"):
                router = candidate.get("router", route.get("router"))
                if any(
                    item["worker"] or item["session"] != router for item in candidate["deliveries"]
                ):
                    return route
                route = {**route, "router": router}
            if candidate.get("after") and route.get("after"):
                proposed_time, proposed_id = _split_cursor(candidate["after"], 2)
                saved_time, saved_id = _split_cursor(route["after"], 2)
                if (_cursor_int(proposed_time), proposed_id) >= (
                    _cursor_int(saved_time),
                    saved_id,
                ):
                    return route
            deliveries = [
                item
                for item in candidate["deliveries"]
                if item["session"] not in route.get("done", {})
            ]
            if deliveries:
                # Completed peers still belong to a partially delivered fanout.
                deliveries = [
                    item
                    for item in candidate["deliveries"]
                    if route.get("done", {}).get(item["session"]) is not False
                ]
            if candidate.get("after") and not route.get("after"):
                created_at, session_id = _split_cursor(candidate["after"], 2)
                position = (_cursor_int(created_at), session_id)
                done = dict(route.get("done", {}))
                refused = [session_id for session_id, accepted in done.items() if not accepted]
                retained = {candidate.get("router")}
                for start in range(0, len(refused), SESSION_PAGE_MAX):
                    ids = [
                        _stored_session(self._session_ids, value, "session")
                        for value in refused[start : start + SESSION_PAGE_MAX]
                    ]
                    rows = session.execute(
                        select(
                            SqlProjectTicketSession.session_id, SqlProjectTicketSession.created_at
                        ).where(
                            SqlProjectTicketSession.workspace_id == event.workspace_id,
                            SqlProjectTicketSession.project_id == event.project_id,
                            SqlProjectTicketSession.ticket_id == event.ticket_id,
                            SqlProjectTicketSession.session_id.in_(ids),
                        )
                    )
                    for saved_id, saved_at in rows:
                        public_id = self._session_ids.to_public(saved_id)
                        if (saved_at, public_id) < position:
                            retained.add(public_id)
                done = {
                    session_id: value
                    for session_id, value in done.items()
                    if value is True or session_id in retained
                }
                route = {
                    **route,
                    "done": done,
                    "after": candidate["after"],
                    "router": candidate.get("router"),
                }
            if candidate.get("after") and not deliveries:
                completed = {item["session"] for item in candidate["deliveries"]}
                return {
                    **route,
                    "after": candidate["after"],
                    "done": {
                        session_id: value
                        for session_id, value in route.get("done", {}).items()
                        if value is True or session_id not in completed
                    },
                }
            return (
                {**route, "current": {**candidate, "deliveries": deliveries}}
                if deliveries
                else route
            )

        return self._change_notification_route(event, reserve, proposed=candidate, notices=notices)

    def defer_notification_capacity(
        self, event: _DeliveryT, deferrals: Mapping[str, tuple[int, int]]
    ) -> _DeliveryT | None:
        """Advance recipient admission budgets in at most one transaction per tier."""
        route = (
            {"capacity": event.capacity}
            if isinstance(event, NotificationBatch)
            else event.payload.get(BATCH_PAYLOAD_KEY, {}).get("immediate_route", {})
        )
        saved = route.get("capacity", {})
        if all(
            session_id in saved
            and min(retry_at, saved[session_id]["until"]) <= saved[session_id]["retry_at"]
            for session_id, (retry_at, _until) in deferrals.items()
        ):
            return event

        def defer(route: dict[str, Any], _session: Session) -> dict[str, Any]:
            if isinstance(event, NotificationBatch):
                recipients = {event.session_id}
            elif event.notification_state == NOTIFICATION_SINGLETON_PENDING:
                recipients = {notification_singleton_recipient(event, allow_remote=True)}
            else:
                recipients = {
                    item["session"] for item in (route.get("current") or {}).get("deliveries", [])
                }
            capacity = {
                recipient: budget
                for recipient, budget in route.get("capacity", {}).items()
                if recipient in recipients
            }
            for session_id, (retry_at, until) in deferrals.items():
                if session_id not in recipients or session_id in route.get("done", {}):
                    continue
                # Never renew the window: a later ambiguous attempt may already have saved.
                budget = capacity.get(session_id, {})
                deadline = budget.get("until", until)
                capacity[session_id] = {
                    "retry_at": min(deadline, max(budget.get("retry_at", 0), retry_at)),
                    "until": deadline,
                }
            return {
                **{
                    key: value
                    for key, value in route.items()
                    if key not in ("capacity_until", "capacity_retry_at")
                },
                "capacity": capacity,
            }

        if isinstance(event, NotificationBatch):
            if current_workspace_id() != event.workspace_id:
                raise EnvelopeWorkspaceError("notification batch requires its workspace scope")

            def write(session: Session) -> NotificationBatch | None:
                rows = select_envelope_rows(
                    session, self._batch_rows(event).with_for_update(), SqlProjectTicketEvent
                )
                rows = [
                    row for row in rows if row.notification_state == NOTIFICATION_BATCH_PENDING
                ]
                if not rows or any(
                    notification_batch(_event(row, self._session_ids)).input_id != event.input_id
                    for row in rows
                ):
                    return None
                current = rows[0].payload[BATCH_PAYLOAD_KEY].get("immediate_route", {})
                updated = defer(current, session)
                if updated != current and not _update_notifications(
                    session,
                    [(row, NOTIFICATION_BATCH_PENDING) for row in rows],
                    [
                        {
                            **row.payload,
                            BATCH_PAYLOAD_KEY: {
                                **row.payload[BATCH_PAYLOAD_KEY],
                                "immediate_route": updated,
                            },
                        }
                        for row in rows
                    ],
                ):
                    return None
                return replace(event, capacity=updated.get("capacity", {}))

            return cast(
                _DeliveryT | None,
                run_write_transaction(
                    self._session_immediate, "update_ticket_notification_route", write
                ),
            )
        return cast(_DeliveryT | None, self._change_notification_route(event, defer))

    def record_notification_route_outcomes(
        self,
        event: TicketEvent,
        current: dict[str, Any],
        outcomes: Mapping[str, bool],
    ) -> TicketEvent | None:
        """Remember definitive outcomes so refused ids are never attempted again."""
        # Tier completion follows durable results, including other owners' acknowledgements.

        def record(route: dict[str, Any], _session: Session) -> dict[str, Any]:
            if route.get("current") != current:
                accepted_ids = {
                    item["session"]
                    for item in current["deliveries"]
                    if outcomes.get(item["session"]) is True
                }
                if not accepted_ids:
                    return route
                done = {**route.get("done", {}), **dict.fromkeys(accepted_ids, True)}
                return {**route, "current": route.get("current") or current, "done": done}
            done = dict(route.get("done", {}))
            for session_id, outcome in outcomes.items():
                done[session_id] = done.get(session_id) is True or outcome
            accepted = any(done.get(item["session"]) is True for item in current["deliveries"])
            unresolved = any(item["session"] not in done for item in current["deliveries"])
            updated = {
                **route,
                "done": done,
                "current": current if unresolved or (accepted and not current["hold"]) else None,
            }
            if route.get("capacity"):
                updated["capacity"] = {
                    recipient: budget
                    for recipient, budget in route["capacity"].items()
                    if done.get(recipient) is not False
                }
            if current.get("after") and not unresolved and not accepted:
                updated["after"] = current["after"]
                updated["router"] = route.get("router", current.get("router"))
                updated["done"] = {
                    session_id: value
                    for session_id, value in done.items()
                    if session_id not in {item["session"] for item in current["deliveries"]}
                }
            return updated

        return self._change_notification_route(
            event,
            record,
            accepted_workers=[
                item["session"]
                for item in current["deliveries"]
                if item["worker"] and outcomes.get(item["session"]) is True
            ],
        )

    def _change_notification_route(
        self,
        event: TicketEvent,
        change: Callable[[dict[str, Any], Session], dict[str, Any]],
        *,
        accepted_workers: Sequence[str] = (),
        proposed: dict[str, Any] | None = None,
        notices: Sequence[tuple[str, str, str]] = (),
    ) -> TicketEvent | None:
        if current_workspace_id() != event.workspace_id:
            raise TicketStoreError("notification route requires its workspace scope")

        def write(session: Session) -> TicketEvent | None:
            row = get_envelope_row(
                session,
                SqlProjectTicketEvent,
                (event.workspace_id, event.project_id, event.ticket_id, event.id),
                with_for_update=True,
            )
            if row is None or (
                row.notification_state != event.notification_state
                and not (
                    accepted_workers
                    and row.notification_state
                    in (
                        NOTIFICATION_PENDING,
                        NOTIFICATION_HANDOFF_PENDING,
                        NOTIFICATION_ROUTER_PENDING,
                    )
                )
            ):
                return None
            metadata = row.payload.get(BATCH_PAYLOAD_KEY, {})
            route = metadata.get("immediate_route", {})
            updated = change(route, session)
            # A second planner may discover a miss after reservation but before handoff.
            save_notices = bool(notices) and NOTICE_KEY not in metadata
            if updated != route or (
                save_notices
                and row.notification_state == NOTIFICATION_PENDING
                and proposed is not None
                and route.get("current") == proposed
            ):
                if save_notices:
                    metadata = {**metadata, NOTICE_KEY: notices}
                payload = {
                    **row.payload,
                    BATCH_PAYLOAD_KEY: {**metadata, "immediate_route": updated},
                }
                if accepted_workers and event.kind == "comment" and event.actor.session_id is None:
                    handoff = payload.get(HANDOFF_PAYLOAD_KEY, {})
                    answered = handoff.get("answered", [])
                    workers = dict.fromkeys([*handoff.get("pending", []), *accepted_workers])
                    payload[HANDOFF_PAYLOAD_KEY] = {
                        "pending": [worker for worker in workers if worker not in answered],
                        "answered": answered,
                    }
                if not _update_notifications(session, [(row, row.notification_state)], [payload]):
                    return None
                set_committed_value(row, "payload", payload)
            return _event(row, self._session_ids)

        return run_write_transaction(
            self._session_immediate, "update_ticket_notification_route", write
        )

    def save_agent_mentions(
        self,
        event: TicketEvent,
        mention_ids: Sequence[str],
        *,
        enabled: Callable[[], bool],
        accepted: bool = False,
        notices: Sequence[tuple[str, str, str]] = (),
    ) -> TicketEvent | None:
        """Claim one fan-out, or acknowledge a standalone claim, without advancing its route."""
        if current_workspace_id() != event.workspace_id:
            raise TicketStoreError("mention delivery requires its workspace scope")

        # SQLite locks at transaction entry. Recheck before writing in case the lock waited.
        if not enabled():
            return None

        def write(session: Session) -> TicketEvent | None:
            row = get_envelope_row(
                session,
                SqlProjectTicketEvent,
                (event.workspace_id, event.project_id, event.ticket_id, event.id),
                with_for_update=True,
            )
            if row is None or row.notification_state != NOTIFICATION_PENDING:
                return None
            metadata = row.payload.get(BATCH_PAYLOAD_KEY, {})
            route = metadata.get("immediate_route")
            # A changed route invalidates recipient exclusions. An empty claim sends nothing.
            if mention_ids and route != event.payload.get(BATCH_PAYLOAD_KEY, {}).get(
                "immediate_route"
            ):
                return None
            if accepted:
                saved = metadata.get(AGENT_MENTIONS_KEY, {})
                if route or not all(key in saved for key in mention_ids):
                    return None
                claims = {**saved, **dict.fromkeys(mention_ids, "accepted")}
            else:
                if AGENT_MENTIONS_KEY in metadata:
                    return None
                claims = dict.fromkeys(mention_ids, "spent")
                if notices and NOTICE_KEY not in metadata:
                    metadata = {**metadata, NOTICE_KEY: notices}
            payload = {
                **row.payload,
                BATCH_PAYLOAD_KEY: {**metadata, AGENT_MENTIONS_KEY: claims},
            }
            if not enabled() or not _update_notifications(
                session, [(row, NOTIFICATION_PENDING)], [payload]
            ):
                return None
            set_committed_value(row, "payload", payload)
            return _event(row, self._session_ids)

        return run_write_transaction(self._session_immediate, "save_ticket_agent_mentions", write)

    def reserve_notification_batch(
        self,
        events: Sequence[TicketEvent],
        *,
        session_id: str,
        text: str,
        creation_comment: bool = False,
        creation_comments: Mapping[str, str | None] | None = None,
    ) -> NotificationBatch | None:
        """Reserve a bounded, single-author batch atomically, or lose an overlapping claim.

        Every member holds the same encrypted manifest. Deleting one ticket cannot
        strand the other members, and a retry never adds newly arrived events.
        A deleted member's snapshot remains in surviving manifests until those
        tickets are deleted or an explicit rollback cleanup removes the metadata.
        With *creation_comment*, claim a creation and its first comment before either
        lane delivers; ordinary digest reservations still require digest-pending rows.
        *creation_comments* records the first comment observed for each creation;
        a changed identity under the append lock makes this reservation lose.
        """
        if not events or len(events) > OUTBOX_PAGE_MAX:
            raise TicketStoreError("notification batch exceeds its bound")
        first = events[0]
        if current_workspace_id() != first.workspace_id:
            raise EnvelopeWorkspaceError("notification batch requires its workspace scope")
        if any(
            (event.workspace_id, event.project_id, event.actor.user_id)
            != (first.workspace_id, first.project_id, first.actor.user_id)
            for event in events
        ):
            raise TicketStoreError("notification batch requires one project and author")
        if len(text.encode()) > BATCH_TEXT_MAX_BYTES:
            raise TicketValueTooLargeError("notification batch text exceeds its bound")
        if creation_comment and (
            len(events) != 2
            or [event.kind for event in events] != ["created", "comment"]
            or events[0].ticket_id != events[1].ticket_id
            or any(event.actor.session_id or event.actor.agent_id for event in events)
        ):
            raise TicketStoreError("creation handoff requires a person's creation and comment")
        members = tuple(sorted({(event.ticket_id, event.id) for event in events}))
        batch = NotificationBatch(
            first.workspace_id,
            first.project_id,
            first.actor.user_id,
            session_id,
            members,
            text,
            min(event.created_at for event in events),
        )

        if creation_comment:
            if (
                first.notification_state not in (NOTIFICATION_PENDING, NOTIFICATION_DIGEST_PENDING)
                or events[1].notification_state != NOTIFICATION_PENDING
            ):
                return None
        elif any(event.notification_state != NOTIFICATION_DIGEST_PENDING for event in events):
            return None
        observed = {(event.ticket_id, event.id): event.notification_state for event in events}

        observed_comments = dict(creation_comments or {})
        if creation_comment:
            observed_comments[events[0].id] = events[1].id

        def write(session: Session) -> NotificationBatch | None:
            if not self._lock_creation_comments(session, events, observed_comments):
                return None
            rows = select_envelope_rows(
                session, self._batch_rows(batch).with_for_update(), SqlProjectTicketEvent
            )
            if len(rows) != len(members) or any(
                row.notification_state != observed[row.ticket_id, row.id]
                or row.user_id != batch.user_id
                for row in rows
            ):
                return None
            reserved = _update_notifications(
                session,
                [(row, NOTIFICATION_BATCH_PENDING) for row in rows],
                [{**row.payload, BATCH_PAYLOAD_KEY: batch.metadata} for row in rows],
            )
            return batch if reserved else None

        return _sized(
            lambda: run_write_transaction(
                self._session_immediate, "reserve_ticket_notification_batch", write
            )
        )

    def reserve_notification_singleton(
        self, event: TicketEvent, *, session_id: str, first_comment_id: str | None = None
    ) -> TicketEvent | None:
        """Freeze one recipient and its pending state under the core event's row lock.

        The compact manifest copies no event text. If it cannot fit, the write
        rolls back and the worker retries only until the original event expires.
        A creation also holds the append lock and rechecks *first_comment_id*.
        """
        if current_workspace_id() != event.workspace_id:
            raise EnvelopeWorkspaceError("notification reservation requires its workspace scope")
        session_id = self._session_ids.to_public(
            _stored_session(self._session_ids, session_id, "singleton recipient")
        )

        def write(session: Session) -> TicketEvent | None:
            if not self._lock_creation_comments(session, [event], {event.id: first_comment_id}):
                return None
            row = get_envelope_row(
                session,
                SqlProjectTicketEvent,
                (event.workspace_id, event.project_id, event.ticket_id, event.id),
                with_for_update=True,
            )
            if row is None or row.user_id != event.actor.user_id:
                return None
            if row.notification_state == NOTIFICATION_SINGLETON_PENDING:
                reserved = _event(row, self._session_ids)
                notification_singleton_recipient(reserved)
                return reserved
            if (
                row.notification_state != NOTIFICATION_DIGEST_PENDING
                or row.notification_state != event.notification_state
            ):
                return None
            payload = {
                **row.payload,
                BATCH_PAYLOAD_KEY: {"version": 1, "singleton": session_id},
            }
            if not _update_notifications(
                session, [(row, NOTIFICATION_SINGLETON_PENDING)], [payload]
            ):
                return None
            set_committed_value(row, "payload", payload)
            set_committed_value(row, "notification_state", NOTIFICATION_SINGLETON_PENDING)
            return _event(row, self._session_ids)

        return _sized(
            lambda: run_write_transaction(
                self._session_immediate, "reserve_ticket_notification_singleton", write
            )
        )

    @staticmethod
    def _lock_creation_comments(
        session: Session,
        events: Sequence[TicketEvent],
        observed: Mapping[str, str | None],
    ) -> bool:
        """Recheck first-comment identity under the ticket lock used by event insertion."""
        for event in sorted(events, key=lambda item: (item.ticket_id, item.id)):
            if (
                event.kind != "created"
                or event.position != 0
                or event.actor.session_id
                or event.actor.agent_id
            ):
                continue
            key = (event.workspace_id, event.project_id, event.ticket_id)
            ticket = session.execute(
                select(SqlProjectTicket.id)
                .where(
                    SqlProjectTicket.workspace_id == event.workspace_id,
                    SqlProjectTicket.project_id == event.project_id,
                    SqlProjectTicket.id == event.ticket_id,
                )
                .with_for_update()
            ).first()
            if ticket is None:
                return False
            first_comment = session.execute(
                _first_event_query(key, "comment")
                .with_only_columns(SqlProjectTicketEvent.id)
                .with_for_update()
            ).scalar_one_or_none()
            if first_comment != observed.get(event.id):
                return False
        return True

    @staticmethod
    def _batch_rows(batch: NotificationBatch) -> Any:
        table = SqlProjectTicketEvent
        return (
            select(table)
            .where(
                table.workspace_id == batch.workspace_id,
                table.project_id == batch.project_id,
                tuple_(table.ticket_id, table.id).in_(batch.members),
            )
            .with_hint(table, "FORCE INDEX (PRIMARY)", "mysql")
            .order_by(table.workspace_id, table.project_id, table.ticket_id, table.id)
            .limit(OUTBOX_PAGE_MAX)
        )

    def settle_notification_batch(self, batch: NotificationBatch, state: int) -> bool:
        """Settle all surviving members together; stale replicas cannot settle them twice."""
        if state not in (NOTIFICATION_QUEUED, NOTIFICATION_SKIPPED):
            raise TicketStoreError("invalid batch settlement")
        if current_workspace_id() != batch.workspace_id:
            raise EnvelopeWorkspaceError("notification batch requires its workspace scope")
        if not 0 < len(batch.members) <= OUTBOX_PAGE_MAX:
            raise TicketStoreError("notification batch exceeds its bound")

        def write(session: Session) -> bool:
            rows = list(
                session.execute(
                    self._batch_rows(batch)
                    .options(defer(SqlProjectTicketEvent.payload, raiseload=True))
                    .with_for_update()
                ).scalars()
            )
            pending = [row for row in rows if row.notification_state == NOTIFICATION_BATCH_PENDING]
            if not pending:
                return False
            # An unreadable or expired member may already be skipped. Do not strand
            # the rest of its reservation, or overwrite an earlier terminal state.
            return _update_notifications(session, [(row, state) for row in pending])

        return run_write_transaction(
            self._session_immediate, "settle_ticket_notification_batch", write
        )

    def cleanup_notification_batches(
        self,
        project_id: str,
        *,
        writers_fenced: bool = False,
        after: str | None = None,
        limit: int = OUTBOX_PAGE_MAX,
        dry_run: bool = False,
    ) -> BatchCleanupProgress:
        """Remove private manifests before rolling back below compatible readers.

        The operator must fence all metadata writers, including API-side handoff
        settlement, finish in-flight writes, and settle pending batches first.
        This acknowledgement does not fence another server. Read every page
        again with ``dry_run=True`` before admitting an older reader; every
        manifest count must then be zero.
        """
        if writers_fenced is not True:
            raise TicketStoreError("notification writers must be fenced before cleanup")
        project = _require_id(project_id, "project")
        if type(limit) is not int or not 1 <= limit <= OUTBOX_PAGE_MAX:
            raise TicketStoreError("invalid notification cleanup page size")
        cursor = None
        if after is not None:
            ticket, event = _split_cursor(after, 2)
            cursor = (_require_id(ticket, "ticket"), _require_id(event, "event"))
        table = SqlProjectTicketEvent
        order = (table.ticket_id, table.id)
        statement = (
            select(table)
            .where(table.workspace_id == current_workspace_id(), table.project_id == project)
            .order_by(table.workspace_id, table.project_id, *order)
            .with_hint(table, "FORCE INDEX (PRIMARY)", "mysql")
            .limit(limit + 1)
            .with_for_update()
        )
        if cursor is not None:
            statement = statement.where(keyset_after(self._dialect, order, cursor))

        def write(session: Session) -> BatchCleanupProgress:
            rows = select_envelope_rows(session, statement, table)
            more = len(rows) > limit
            rows = rows[:limit]
            if any(
                row.notification_state
                in (NOTIFICATION_BATCH_PENDING, NOTIFICATION_SINGLETON_PENDING)
                for row in rows
            ):
                raise TicketStoreError("settle pending digest reservations before cleanup")
            manifests = sum(BATCH_PAYLOAD_KEY in row.payload for row in rows)
            if not dry_run:
                for row in rows:
                    if BATCH_PAYLOAD_KEY in row.payload:
                        row.payload = {
                            key: value
                            for key, value in row.payload.items()
                            if key != BATCH_PAYLOAD_KEY
                        }
                flush_envelope_rows(session)
            return BatchCleanupProgress(
                len(rows), manifests, f"{rows[-1].ticket_id}:{rows[-1].id}" if more else None
            )

        return run_write_transaction(
            self._session_immediate, "cleanup_ticket_notification_batches", write
        )

    def recover_notification_handoff(
        self,
        event: TicketEvent | PendingNotification,
        recover_state: Callable[[TicketEvent], int],
        *,
        record_retry_reason: bool = True,
    ) -> NotificationHandoffRecovery | None:
        """Return the committed snapshot and destination, or None if nothing changed."""
        if event.notification_state != NOTIFICATION_HANDOFF_PENDING:
            return None
        snapshot: list[TicketEvent] = []
        state = self._set_notification_handoff(
            event,
            NOTIFICATION_HANDOFF_PENDING,
            worker_session_ids=None,
            recover_state=recover_state,
            record_retry_reason=record_retry_reason,
            snapshot=snapshot,
        )
        if state is None:
            return None
        return NotificationHandoffRecovery(snapshot[-1], state)

    def _set_notification_handoff(
        self,
        event: TicketEvent | PendingNotification,
        state: int,
        *,
        worker_session_ids: Sequence[str] | None,
        recover_state: Callable[[TicketEvent], int] | None = None,
        record_retry_reason: bool = True,
        snapshot: list[TicketEvent] | None = None,
    ) -> int | None:
        if current_workspace_id() != event.workspace_id:
            raise TicketStoreError("notification handoff requires its workspace scope")

        def write(session: Session) -> int | None:
            row = get_envelope_row(
                session,
                SqlProjectTicketEvent,
                (event.workspace_id, event.project_id, event.ticket_id, event.id),
                with_for_update=True,
            )
            if row is None or row.notification_state != event.notification_state:
                return None
            next_state = recover_state(_event(row, self._session_ids)) if recover_state else state
            _require_state(next_state)
            payload = row.payload
            if (
                record_retry_reason
                and recover_state is not None
                and next_state == NOTIFICATION_SKIPPED
            ):
                metadata = payload.get(BATCH_PAYLOAD_KEY, {})
                route = {
                    **metadata.get("immediate_route", {}),
                    "reason": "retry_window_expired_delivery_unconfirmed",
                }
                payload = {**payload, BATCH_PAYLOAD_KEY: {**metadata, "immediate_route": route}}
            if worker_session_ids is not None:
                if state != NOTIFICATION_HANDOFF_PENDING:
                    raise TicketStoreError("worker sessions require a pending handoff")
                answered = row.payload.get(HANDOFF_PAYLOAD_KEY, {}).get("answered", [])
                # Replies made during delivery survive a retry or a change of responder.
                payload = {
                    **row.payload,
                    HANDOFF_PAYLOAD_KEY: {
                        "pending": [item for item in worker_session_ids if item not in answered],
                        "answered": answered,
                    },
                }
            handoff = payload.get(HANDOFF_PAYLOAD_KEY)
            if next_state == NOTIFICATION_AWAITING_WORKER and (
                handoff is not None and not handoff.get("pending")
            ):
                next_state = NOTIFICATION_QUEUED
            if next_state == row.notification_state and payload == row.payload:
                return None if recover_state is not None else next_state
            payloads = [payload] if payload != row.payload else None
            if not _update_notifications(session, [(row, next_state)], payloads):
                return None
            if snapshot is not None:
                set_committed_value(row, "payload", payload)
                set_committed_value(row, "notification_state", next_state)
                snapshot.append(_event(row, self._session_ids))
            return next_state

        return run_write_transaction(
            self._session_immediate, "update_ticket_notification_handoff", write
        )

    # ── Linked sessions ─────────────────────────────────────────────────────

    def card_session_ids(self, project_id: str, ticket_ids: Sequence[str]) -> dict[str, list[str]]:
        """The three newest links per card, in one indexed batch with explicit ordering."""
        project_id = _require_id(project_id, "project")
        ids = list(dict.fromkeys(_require_id(value, "ticket") for value in ticket_ids))
        if len(ids) > TICKET_PAGE_MAX:
            raise ValueError("Too many ticket cards")
        if not ids:
            return {}
        found: dict[str, list[str]] = {ticket_id: [] for ticket_id in ids}
        statement = _card_session_ids_statement(len(ids))
        with self._session("read_card_session_links") as session:
            for ticket_id, session_id in session.execute(statement, _card_params(project_id, ids)):
                found[ticket_id].append(self._session_ids.to_public(session_id))
        return found

    def card_session_totals(self, project_id: str, ticket_ids: Sequence[str]) -> dict[str, int]:
        """Count at most 501 link keys per ticket in one batch; 501 means more than 500."""
        project_id = _require_id(project_id, "project")
        ids = list(dict.fromkeys(_require_id(value, "ticket") for value in ticket_ids))
        if len(ids) > TICKET_PAGE_MAX:
            raise ValueError("Too many ticket cards")
        if not ids:
            return {}
        statement = _card_session_totals_statement(len(ids))
        with self._session("count_card_session_links") as session:
            return dict(session.execute(statement, _card_params(project_id, ids)).tuples().all())

    def card_session_ids_across(
        self, cards: Sequence[tuple[str, str]]
    ) -> dict[tuple[str, str], list[str]]:
        """:meth:`card_session_ids` for cards on any boards, as ``(board id, ticket id)``, in
        one batch: a list over many boards reads its links once, not once a board."""
        keys = _card_keys(cards)
        if not keys:
            return {}
        found: dict[tuple[str, str], list[str]] = {key: [] for key in keys}
        statement = _card_pairs_session_ids_statement(len(keys))
        with self._session("read_card_session_links_across") as session:
            for card, session_id in session.execute(statement, _card_pairs_params(keys)):
                found[keys[card]].append(self._session_ids.to_public(session_id))
        return found

    def card_session_totals_across(
        self, cards: Sequence[tuple[str, str]]
    ) -> dict[tuple[str, str], int]:
        """:meth:`card_session_totals` for cards on any boards, as ``(board id, ticket id)``."""
        keys = _card_keys(cards)
        if not keys:
            return {}
        statement = _card_pairs_session_totals_statement(len(keys))
        with self._session("count_card_session_links_across") as session:
            counted = dict(session.execute(statement, _card_pairs_params(keys)).tuples().all())
        return {key: counted.get(index, 0) for index, key in enumerate(keys)}

    def card_asks(self, project_id: str, ticket_ids: Sequence[str]) -> dict[str, TicketEvent]:
        """The latest ask per requested card, using bounded index seeks in one statement."""
        project_id = _require_id(project_id, "project")
        ids = list(dict.fromkeys(_require_id(value, "ticket") for value in ticket_ids))
        if len(ids) > TICKET_PAGE_MAX:
            raise ValueError("Too many ticket cards")
        if not ids:
            return {}
        statement = _card_asks_statement(len(ids))
        with self._session("read_card_asks") as session:
            rows = session.execute(statement, _card_params(project_id, ids))
            return {
                row.ticket_id: _event(row, self._session_ids)
                for row in open_envelope_rows(list(rows), SqlProjectTicketEvent)
            }

    def card_asks_across(
        self, cards: Sequence[tuple[str, str]]
    ) -> dict[tuple[str, str], TicketEvent]:
        """:meth:`card_asks` for cards on any boards, as ``(board id, ticket id)``, in one
        statement; a card without an ask is left out."""
        keys = _card_keys(cards)
        if not keys:
            return {}
        statement = _card_pairs_asks_statement(len(keys))
        with self._session("read_card_asks_across") as session:
            rows = session.execute(statement, _card_pairs_params(keys))
            return {
                (row.project_id, row.ticket_id): _event(row, self._session_ids)
                for row in open_envelope_rows(list(rows), SqlProjectTicketEvent)
            }

    def ticket_sessions_across(
        self, cards: Sequence[tuple[str, str]], *, limit: int = SESSION_PAGE_MAX
    ) -> dict[tuple[str, str], list[TicketSession]]:
        """Each card's first page of :meth:`ticket_sessions` newest first, for cards on any
        boards as ``(board id, ticket id)``, in one statement."""
        keys = _card_keys(cards)
        if not keys:
            return {}
        found: dict[tuple[str, str], list[TicketSession]] = {key: [] for key in keys}
        statement = _card_pairs_links_statement(len(keys), _page_limit(limit, SESSION_PAGE_MAX))
        with self._session("list_ticket_sessions_across") as session:
            rows = open_envelope_rows(
                list(session.execute(statement, _card_pairs_params(keys))),
                SqlProjectTicketSession,
            )
        for row in rows:
            found[(row.project_id, row.ticket_id)].append(_ticket_session(row, self._session_ids))
        return found

    def link_session(
        self,
        project_id: str,
        ticket_id: str,
        session_id: str,
        *,
        involvement: str | None = None,
    ) -> TicketSession | None:
        """Link a session to the ticket, or update its involvement; ``None`` when missing."""
        key = self._ticket_key(project_id, ticket_id)
        if key is None:
            return None
        session_id = _stored_session(self._session_ids, session_id, "session")

        def write(session: Session) -> TicketSession | None:
            # The ticket's lock orders this after a delete's final pass, which then wins.
            # Two first links to one session also run in turn, so the second finds the row.
            if get_envelope_row(session, SqlProjectTicket, key, with_for_update=True) is None:
                return None
            row = get_envelope_row(
                session, SqlProjectTicketSession, (*key, session_id), with_for_update=True
            )
            if row is None:
                row = SqlProjectTicketSession(
                    project_id=key[1],
                    ticket_id=key[2],
                    session_id=session_id,
                    involvement=involvement,
                    created_at=now_epoch(),
                )
                session.add(row)
            elif involvement is not None:
                row.involvement = involvement
            flush_envelope_rows(session)
            return _ticket_session(row, self._session_ids)

        return _sized(
            lambda: run_write_transaction(self._session_immediate, "link_ticket_session", write)
        )

    def unlink_session(self, project_id: str, ticket_id: str, session_id: str) -> bool:
        """Remove a session link; returns whether one was removed."""
        key = self._ticket_key(project_id, ticket_id)
        normalized = self._session_ids.to_stored(session_id)
        if key is None or normalized is None:
            return False

        def write(session: Session) -> bool:
            row = get_envelope_row(session, SqlProjectTicketSession, (*key, normalized))
            if row is None:
                return False
            session.delete(row)
            return True

        return run_write_transaction(self._session_immediate, "unlink_ticket_session", write)

    def ticket_sessions(
        self,
        project_id: str,
        ticket_id: str,
        *,
        after: str | None = None,
        limit: int = 50,
        newest_first: bool = False,
    ) -> Page[TicketSession]:
        """Page links by session id, or newest first through the creation-order index."""
        key = self._ticket_key(project_id, ticket_id)
        if key is None:
            return Page([])
        limit = _page_limit(limit, SESSION_PAGE_MAX)
        workspace_id, project, ticket = key
        stmt = select(SqlProjectTicketSession).where(
            SqlProjectTicketSession.workspace_id == workspace_id,
            SqlProjectTicketSession.project_id == project,
            SqlProjectTicketSession.ticket_id == ticket,
        )
        index = "ix_project_ticket_sessions_created" if newest_first else "PRIMARY"
        stmt = stmt.with_hint(
            SqlProjectTicketSession, f"FORCE INDEX ({index})", dialect_name="mysql"
        )
        if newest_first:
            if after is not None:
                created_at, session_id = _split_cursor(after, 2)
                stmt = stmt.where(
                    keyset_after(
                        self._dialect,
                        (SqlProjectTicketSession.created_at, SqlProjectTicketSession.session_id),
                        (
                            _cursor_int(created_at),
                            _stored_session(self._session_ids, session_id, "cursor"),
                        ),
                        descending=True,
                    )
                )
            stmt = stmt.order_by(
                SqlProjectTicketSession.created_at.desc(),
                SqlProjectTicketSession.session_id.desc(),
            )
        else:
            if after is not None:
                stmt = stmt.where(
                    SqlProjectTicketSession.session_id
                    > _stored_session(self._session_ids, after, "cursor")
                )
            stmt = stmt.order_by(SqlProjectTicketSession.session_id)
        stmt = stmt.limit(limit + 1)
        with self._session("list_ticket_sessions") as session:
            rows = select_envelope_rows(session, stmt, SqlProjectTicketSession)
        page = rows[:limit]
        next_cursor = (
            self._session_ids.to_public(page[-1].session_id)
            if len(rows) > limit and page
            else None
        )
        if next_cursor is not None and newest_first:
            next_cursor = f"{page[-1].created_at}:{next_cursor}"
        return Page([_ticket_session(row, self._session_ids) for row in page], next_cursor)

    def linked_ticket_sessions(
        self,
        project_id: str,
        ticket_id: str,
        session_ids: Sequence[str],
    ) -> set[str]:
        """Return the linked IDs from a bounded set of candidates, using complete keys."""
        if len(session_ids) > SESSION_PAGE_MAX:
            raise ValueError("Too many candidate sessions")
        key = self._ticket_key(project_id, ticket_id)
        if key is None or not session_ids:
            return set()
        ids = {_stored_session(self._session_ids, value, "session") for value in session_ids}
        with self._session("select_linked_ticket_sessions") as read:
            return set(
                map(
                    self._session_ids.to_public,
                    read.scalars(
                        select(SqlProjectTicketSession.session_id)
                        .prefix_with(
                            f"/*+ MAX_EXECUTION_TIME({SESSION_LOOKUP_MAX_EXECUTION_MS}) */",
                            dialect="mysql",
                        )
                        .prefix_with(
                            "/* queryName=omnigent.factory.ticket_store."
                            "select_linked_ticket_sessions */",
                            dialect="mysql",
                        )
                        .with_hint(
                            SqlProjectTicketSession, "FORCE INDEX (PRIMARY)", dialect_name="mysql"
                        )
                        .where(
                            SqlProjectTicketSession.workspace_id == key[0],
                            SqlProjectTicketSession.project_id == key[1],
                            SqlProjectTicketSession.ticket_id == key[2],
                            SqlProjectTicketSession.session_id.in_(ids),
                        )
                    ),
                )
            )

    def tickets_linked_to_sessions(
        self,
        project_id: str,
        session_ids: Sequence[str],
        *,
        after: str | None = None,
        limit: int = SESSION_PAGE_MAX,
    ) -> list[str]:
        """A page of the project's ticket ids linked to any of *session_ids*, in id order.

        There's no session-first index, so this walks the project's primary-key prefix
        under the session-lookup time limit; it serves bounded, per-message checks, not
        listings. Pass the last id as *after* for the next page.
        """
        project = parse_id(project_id)
        stored = [
            normalized
            for value in session_ids
            if (normalized := self._session_ids.to_stored(value)) is not None
        ]
        if project is None or not stored or limit <= 0:
            return []
        link = SqlProjectTicketSession
        stmt = (
            select(link.ticket_id)
            .prefix_with(
                f"/*+ MAX_EXECUTION_TIME({SESSION_LOOKUP_MAX_EXECUTION_MS}) */", dialect="mysql"
            )
            .prefix_with(
                "/* queryName=omnigent.factory.ticket_store.select_tickets_linked_to_sessions */",
                dialect="mysql",
            )
            .with_hint(link, "FORCE INDEX (PRIMARY)", dialect_name="mysql")
            .where(
                link.workspace_id == current_workspace_id(),
                link.project_id == project,
                link.session_id.in_(stored),
            )
            .distinct()
            .order_by(link.ticket_id)
            .limit(limit)
        )
        if after is not None:
            start = parse_id(after)
            if start is None:
                return []
            stmt = stmt.where(link.ticket_id > start)
        with self._session("select_tickets_linked_to_sessions") as session:
            return [str(found) for found in session.scalars(stmt)]

    def session_ticket_links(
        self, project_id: str, session_ids: Sequence[str], *, limit: int = SESSION_LINKS_MAX
    ) -> tuple[dict[str, list[str]], set[str]]:
        """The project's ticket ids each of *session_ids* is linked to, in id order, and the
        sessions whose links were all read.

        One bounded walk of the project's primary-key prefix, as
        :meth:`tickets_linked_to_sessions` makes, reading at most *limit* links, a
        session's at a time. A session the read stopped inside, and the ones after it,
        aren't in the second set, so ask again for those. A session with more than
        *limit* links on its own keeps its first *limit*. A session with no link is in
        the second set alone.
        """
        project = parse_id(project_id)
        stored = sorted(
            {
                normalized
                for value in session_ids
                if (normalized := self._session_ids.to_stored(value)) is not None
            }
        )
        if project is None or not stored or limit <= 0:
            return {}, set()
        link = SqlProjectTicketSession
        stmt = (
            select(link.session_id, link.ticket_id)
            .prefix_with(
                f"/*+ MAX_EXECUTION_TIME({SESSION_LOOKUP_MAX_EXECUTION_MS}) */", dialect="mysql"
            )
            .prefix_with(
                "/* queryName=omnigent.factory.ticket_store.select_session_ticket_links */",
                dialect="mysql",
            )
            .with_hint(link, "FORCE INDEX (PRIMARY)", dialect_name="mysql")
            .where(
                link.workspace_id == current_workspace_id(),
                link.project_id == project,
                link.session_id.in_(stored),
            )
            .order_by(link.session_id, link.ticket_id)
            .limit(limit + 1)
        )
        with self._session("select_session_ticket_links") as session:
            rows = [(str(saved), str(ticket)) for saved, ticket in session.execute(stmt)]
        stopped = None
        if len(rows) > limit:
            stopped = rows[limit][0]
            rows = rows[:limit]
            if rows[0][0] != stopped:
                # The session the read stopped inside is read again from its first link.
                rows = [row for row in rows if row[0] != stopped]
            else:
                # One session holds more than *limit* links on its own: it keeps those.
                after = stored.index(rows[0][0]) + 1
                stopped = stored[after] if after < len(stored) else None
        found: dict[str, list[str]] = {}
        for saved, ticket in rows:
            found.setdefault(self._session_ids.to_public(saved), []).append(ticket)
        done = {
            self._session_ids.to_public(saved)
            for saved in stored
            if stopped is None or saved < stopped
        }
        return found, done

    def scan_linked_tickets(self, project_id: str, ticket_ids: Sequence[str]) -> set[str]:
        """Return which of up to a hundred tickets have at least one linked session."""
        if len(ticket_ids) > 100:
            raise TicketStoreError("linked-ticket scan takes at most a hundred tickets")
        project = parse_id(project_id)
        keys = {parse_id(ticket_id): ticket_id for ticket_id in ticket_ids}
        if project is None or not keys or None in keys:
            return set()
        link = SqlProjectTicketSession
        # One primary-key probe per ticket, each stopping at its first link.
        ranges = [
            select(
                select(link.ticket_id)
                .with_hint(link, "FORCE INDEX (PRIMARY)", dialect_name="mysql")
                .where(
                    link.workspace_id == current_workspace_id(),
                    link.project_id == project,
                    link.ticket_id == ticket,
                )
                .limit(1)
                .subquery()
            )
            for ticket in keys
        ]
        stmt = union_all(*ranges) if len(ranges) > 1 else ranges[0]
        with self._session("scan_linked_tickets") as session:
            return {keys[found] for found in session.scalars(stmt) if found in keys}

    def scan_parent_refs(self, project_id: str, ticket_ids: Sequence[str]) -> dict[str, TicketRef]:
        """The parent of each of up to a hundred tickets that has one, by ticket id."""
        if len(ticket_ids) > 100:
            raise TicketStoreError("parent scan takes at most a hundred tickets")
        project = parse_id(project_id)
        keys = {parsed: ticket_id for ticket_id in ticket_ids if (parsed := parse_id(ticket_id))}
        if project is None or not keys:
            return {}
        stmt = select(SqlProjectTicket.id, SqlProjectTicket.parent_ref).where(
            SqlProjectTicket.workspace_id == current_workspace_id(),
            SqlProjectTicket.project_id == project,
            SqlProjectTicket.id.in_(list(keys)),
            SqlProjectTicket.parent_ref.is_not(None),
        )
        with self._session("scan_parent_refs") as session:
            return {
                keys[ticket]: parent
                for ticket, stored in session.execute(stmt)
                if ticket in keys and (parent := _unpack_ref(stored)) is not None
            }

    def has_event(self, project_id: str, ticket_id: str, event_id: str) -> bool:
        """Whether the ticket holds an event with *event_id*, by primary key."""
        key = self._ticket_key(project_id, ticket_id)
        if key is None:
            return False
        stored = _require_id(event_id, "event")
        with self._session("select_ticket_event_exists") as session:
            return session.get(SqlProjectTicketEvent, (*key, stored)) is not None

    def scan_output_tickets(self, project_id: str, ticket_ids: Sequence[str]) -> set[str]:
        """Return which of up to a hundred tickets have at least one output event."""
        if len(ticket_ids) > 100:
            raise TicketStoreError("output-ticket scan takes at most a hundred tickets")
        project = parse_id(project_id)
        keys = {parse_id(ticket_id): ticket_id for ticket_id in ticket_ids}
        if project is None or not keys or None in keys:
            return set()
        event = SqlProjectTicketEvent
        # One probe of ix_project_ticket_events_kind per ticket, each stopping at its first output.
        ranges = [
            select(
                select(event.ticket_id)
                .with_hint(
                    event, "FORCE INDEX (ix_project_ticket_events_kind)", dialect_name="mysql"
                )
                .where(
                    event.workspace_id == current_workspace_id(),
                    event.project_id == project,
                    event.ticket_id == ticket,
                    event.kind == EVENT_KINDS["output"],
                )
                .limit(1)
                .subquery()
            )
            for ticket in keys
        ]
        stmt = union_all(*ranges) if len(ranges) > 1 else ranges[0]
        with self._session("scan_output_tickets") as session:
            return {keys[found] for found in session.scalars(stmt) if found in keys}

    # ── Deletes ─────────────────────────────────────────────────────────────

    def delete_ticket(self, project_id: str, ticket_id: str) -> bool:
        """Delete a ticket, its events and its links, in bounded batches.

        The ticket row goes last, so an interrupted delete leaves a ticket that a
        retry finishes rather than orphaned children. The last transaction holds the
        ticket's lock and removes whatever was added meanwhile, so an append or link
        racing the delete either lands before it and is removed, or finds no ticket.
        That transaction removes at most a batch of each kind, and runs again until the
        ticket has none left.

        :returns: Whether the ticket existed.
        """
        key = self._ticket_key(project_id, ticket_id)
        if key is None:
            return False
        for model, order in _CHILDREN:
            self._delete_children(model, order, key)

        def write(session: Session) -> bool | None:
            row = get_envelope_row(session, SqlProjectTicket, key, with_for_update=True)
            if row is None:
                return False
            removed = [
                _delete_child_batch(session, model, order, key) for model, order in _CHILDREN
            ]
            if max(removed) >= DELETE_BATCH:
                # A full batch may have left rows behind; keep the ticket until they're gone.
                return None
            session.delete(row)
            return True

        while True:
            existed = run_write_transaction(self._session_immediate, "delete_ticket", write)
            if existed is not None:
                return existed

    def delete_project_tickets(
        self, project_id: str, *, max_tickets: int = DELETE_BATCH
    ) -> DeleteProgress:
        """Delete up to *max_tickets* of a project's tickets with their activity.

        Bounded per call; callers continue while ``has_more`` is true, even if
        another deleter removed every candidate and ``deleted`` is zero.

        :returns: The number deleted by this call and whether another page remains.
        """
        page = self.list_tickets(project_id, limit=min(max_tickets, TICKET_PAGE_MAX))
        deleted = 0
        for ticket in page.items:
            deleted += self.delete_ticket(project_id, ticket.id)
        return DeleteProgress(deleted=deleted, has_more=page.next_cursor is not None)

    def list_recent_tickets_across(
        self, project_ids: Sequence[str], *, limit: int = TICKET_PAGE_MAX
    ) -> list[Ticket]:
        """The most recently updated tickets across *project_ids*, in one statement.

        Serves the global Tasks list, which would otherwise read one board page per
        project. Bounded by *limit*, newest update first.
        """
        return [
            ticket
            for ticket, _family in self.list_recent_families_across(project_ids, limit=limit)
        ]

    def list_recent_families_across(
        self, project_ids: Sequence[str], *, limit: int = TICKET_PAGE_MAX
    ) -> list[tuple[Ticket, TicketFamily]]:
        """:meth:`list_recent_tickets_across`, with each ticket's parent and children
        from the same statement."""
        ids = list(dict.fromkeys(_require_id(value, "project") for value in project_ids))
        if not ids:
            return []
        statement = (
            _ticket_select(include_number=self._ticket_numbers_ready())
            .options(undefer(SqlProjectTicket.parent_ref), undefer(SqlProjectTicket.child_refs))
            .where(
                SqlProjectTicket.workspace_id == current_workspace_id(),
                SqlProjectTicket.project_id.in_(ids),
            )
            .order_by(SqlProjectTicket.updated_at.desc(), SqlProjectTicket.id.desc())
            .limit(max(1, limit))
        )
        with self._session("list_recent_tickets_across") as session:
            rows = select_envelope_rows(session, statement, SqlProjectTicket)
        return [
            (_ticket(row), TicketFamily(_unpack_ref(row.parent_ref), _unpack_refs(row.child_refs)))
            for row in rows
        ]

    def list_recent_families_per_board(
        self, project_ids: Sequence[str], *, limit: int = TICKET_PAGE_MAX
    ) -> dict[str, list[tuple[Ticket, TicketFamily]]]:
        """:meth:`list_recent_families_across` for each board on its own: every board keeps its
        *limit* newest tickets, as its own read would, in one statement. A window ranks each
        board's tickets by the same order that read uses."""
        ids = list(dict.fromkeys(_require_id(value, "project") for value in project_ids))
        found: dict[str, list[tuple[Ticket, TicketFamily]]] = {value: [] for value in ids}
        if not ids:
            return found
        workspace = current_workspace_id()
        newest_first = (SqlProjectTicket.updated_at.desc(), SqlProjectTicket.id.desc())
        ranked = (
            select(
                SqlProjectTicket.workspace_id.label("workspace_id"),
                SqlProjectTicket.project_id.label("project_id"),
                SqlProjectTicket.id.label("ticket_id"),
                func.row_number()
                .over(partition_by=SqlProjectTicket.project_id, order_by=newest_first)
                .label("position"),
            )
            .where(
                SqlProjectTicket.workspace_id == workspace,
                SqlProjectTicket.project_id.in_(ids),
            )
            .subquery("ranked")
        )
        statement = (
            _ticket_select(include_number=self._ticket_numbers_ready())
            .options(undefer(SqlProjectTicket.parent_ref), undefer(SqlProjectTicket.child_refs))
            .join(
                ranked,
                and_(
                    ranked.c.workspace_id == SqlProjectTicket.workspace_id,
                    ranked.c.project_id == SqlProjectTicket.project_id,
                    ranked.c.ticket_id == SqlProjectTicket.id,
                ),
            )
            .where(
                SqlProjectTicket.workspace_id == workspace,
                ranked.c.position <= max(1, limit),
            )
            .order_by(SqlProjectTicket.project_id, *newest_first)
        )
        with self._session("list_recent_tickets_per_board") as session:
            rows = select_envelope_rows(session, statement, SqlProjectTicket)
        for row in rows:
            ticket = _ticket(row)
            family = TicketFamily(_unpack_ref(row.parent_ref), _unpack_refs(row.child_refs))
            found.setdefault(ticket.project_id, []).append((ticket, family))
        return found

    def count_project_tickets(self, project_id: str, *, limit: int = 5_000) -> int:
        """Count at most *limit* tickets without opening customer payloads."""
        with self._session("count_project_tickets") as session:
            return count_project_tickets(session, project_id, limit=limit)

    def delete_project_ticket_batch(self, project_id: str) -> dict[str, int]:
        """Remove at most :data:`DELETE_BATCH` rows, including activity, without decryption.

        Lock only the tickets this batch actually works on.
        """

        def write(session: Session) -> dict[str, int]:
            if _lock_project(session, project_id) is None:
                return {"deleted": 0, "removed_rows": 0, "remaining": 0}
            model = SqlProjectTicket
            scope = (model.workspace_id == current_workspace_id(), model.project_id == project_id)
            ids = list(
                session.scalars(
                    select(model.id)
                    .with_hint(model, "FORCE INDEX (PRIMARY)", dialect_name="mysql")
                    .where(*scope)
                    .order_by(model.id)
                    .limit(TICKET_PAGE_MAX)
                )
            )
            budget = DELETE_BATCH
            deleted = 0
            for ticket_id in ids:
                key = (current_workspace_id(), project_id, ticket_id)
                locked_id = session.scalar(
                    select(model.id).where(*scope, model.id == ticket_id).with_for_update()
                )
                if locked_id is None:
                    continue
                for child, order in _CHILDREN:
                    budget -= _delete_child_batch(session, child, order, key, limit=budget)
                    if budget == 0:
                        break
                if budget == 0:
                    break
                session.execute(delete(model).where(*scope, model.id == ticket_id))
                budget -= 1
                deleted += 1
            return {
                "deleted": deleted,
                "removed_rows": DELETE_BATCH - budget,
                "remaining": count_project_tickets(session, project_id),
            }

        return run_write_transaction(self._session_immediate, "clear_project_ticket_batch", write)

    # ── Internals ───────────────────────────────────────────────────────────

    def _newest_after(self, cursor: tuple[int, str] | None) -> tuple[Any, ...]:
        """The keyset predicate resuming a newest-first ticket listing after *cursor*."""
        if cursor is None:
            return ()
        order = (SqlProjectTicket.created_at, SqlProjectTicket.id)
        return (keyset_after(self._dialect, order, cursor, descending=True),)

    def _ticket_key(self, project_id: str, ticket_id: str) -> tuple[int, str, str] | None:
        project = parse_id(project_id)
        ticket = parse_id(ticket_id)
        if project is None or ticket is None:
            return None
        return (current_workspace_id(), project, ticket)

    def _delete_children(self, model: Any, order: Any, key: tuple[int, str, str]) -> None:
        """Delete a ticket's rows of *model* in :data:`DELETE_BATCH`-sized transactions."""
        while True:
            removed = run_write_transaction(
                self._session_immediate,
                "delete_ticket_children",
                lambda session: _delete_child_batch(session, model, order, key),
            )
            if removed < DELETE_BATCH:
                return


def count_project_tickets(session: Session, project_id: str, *, limit: int = 5_000) -> int:
    """Count a bounded page; *limit* is a lower bound when the page is full."""
    if not 1 <= limit <= 5_000:
        raise ValueError("ticket count limit must be between 1 and 5000")
    page = (
        select(SqlProjectTicket.id)
        .with_hint(SqlProjectTicket, "FORCE INDEX (PRIMARY)", dialect_name="mysql")
        .where(
            SqlProjectTicket.workspace_id == current_workspace_id(),
            SqlProjectTicket.project_id == project_id,
        )
        .limit(limit)
        .subquery()
    )
    return session.scalar(select(func.count()).select_from(page)) or 0


_CHILDREN = (
    (SqlProjectTicketEvent, SqlProjectTicketEvent.id),
    (SqlProjectTicketSession, SqlProjectTicketSession.session_id),
)


def _child_filter(model: Any, key: tuple[int, str, str]) -> tuple[Any, ...]:
    workspace_id, project, ticket = key
    return (
        model.workspace_id == workspace_id,
        model.project_id == project,
        model.ticket_id == ticket,
    )


def _delete_child_batch(
    session: Session,
    model: Any,
    order: Any,
    key: tuple[int, str, str],
    *,
    limit: int = DELETE_BATCH,
) -> int:
    """Delete up to *limit* of a ticket's child rows; return how many."""
    batch = (
        select(order)
        .with_hint(model, "FORCE INDEX (PRIMARY)", dialect_name="mysql")
        .where(*_child_filter(model, key))
        .order_by(order)
        .limit(limit)
        # Use a current read so an earlier snapshot cannot hide committed children.
        .with_for_update()
    )
    ids = list(session.execute(batch).scalars())
    if ids:
        query_name = (
            "delete_ticket_events" if model is SqlProjectTicketEvent else "delete_ticket_sessions"
        )
        session.execute(
            delete(model)
            .prefix_with(
                f"/* queryName=omnigent.factory.ticket_store.{query_name} */", dialect="mysql"
            )
            .where(*_child_filter(model, key), order.in_(ids))
        )
    return len(ids)


def owner_filter_id(requested_by: str | None) -> str | None:
    """Preserve the authenticated requester's canonical ID for its owner lane."""
    return requested_by or None


_FILTER_INDEXES: dict[str, tuple[Any, str]] = {
    "owner": (SqlProjectTicket.owner_id, "ix_project_tickets_owner"),
    "kind": (SqlProjectTicket.kind, "ix_project_tickets_kind"),
}


def _filter_index(field: str) -> tuple[Any, str]:
    """The column filter *field* reads and the index that serves it."""
    if field not in _FILTER_INDEXES:
        raise TicketStoreError(f"unknown filter {field!r}")
    return _FILTER_INDEXES[field]


def _field_filter(field: str, value: str) -> TicketFilter:
    lane = ticket_filter(**{field: value})
    if lane is None:
        raise TicketStoreError(f"no {field} value given")
    return lane


def _project_scope(project_id: str) -> tuple[Any, ...]:
    return (
        SqlProjectTicket.workspace_id == current_workspace_id(),
        SqlProjectTicket.project_id == project_id,
    )


def _hinted(stmt: Any, index: str) -> Any:
    # Stale MySQL statistics have picked the wrong index before; name it there only.
    return stmt.with_hint(SqlProjectTicket, f"FORCE INDEX ({index})", "mysql")


def _newest_in_cell(lane: TicketFilter, dialect: str) -> tuple[Any, ...]:
    """A cell's newest-first order, as a backward scan of the filter's index reads it.

    PostgreSQL treats a column as fixed for ordering after ``=`` but not ``IS NULL``, so
    its cells also order by the (constant) filter column; MySQL would sort if they did.
    """
    newest = (SqlProjectTicket.created_at.desc(), SqlProjectTicket.id.desc())
    if dialect != "postgresql":
        return newest
    column, _index = _filter_index(lane.field)
    return (column.desc(), *newest)


def _matches(lane: TicketFilter) -> Any:
    column, _index = _filter_index(lane.field)
    if lane.values is not None:
        return or_(
            *(column.is_(None) if value is None else column == value for value in lane.values)
        )
    return column.is_(None) if lane.value is None else column == lane.value


def _merge_key_ranges(ranges: list[Any], limit: int) -> Any:
    while True:
        merged: list[Any] = []
        for offset in range(0, len(ranges), 100):
            branches = ranges[offset : offset + 100]
            combined = (union_all(*branches) if len(branches) > 1 else branches[0]).subquery()
            statement = (
                select(combined.c.created_at, combined.c.id)
                .order_by(combined.c.created_at.desc(), combined.c.id.desc())
                .limit(limit + 1)
            )
            merged.append(statement)
        if len(merged) == 1:
            return merged[0]
        ranges = [select(statement.subquery()) for statement in merged]


def _cell(stmt: Any, project_id: str, lane: TicketFilter, stage_id: str) -> Any:
    """*stmt* narrowed to one stage's tickets with *lane*'s value, on the filter's index."""
    _column, index = _filter_index(lane.field)
    return _hinted(
        stmt.where(
            *_project_scope(project_id), _matches(lane), SqlProjectTicket.stage_id == stage_id
        ),
        index,
    )


def _keep_filter_columns(session: Session, row: SqlProjectTicket) -> None:
    """Derive filter values from current sources, preserving every encrypted label."""
    # Import locally: assignee encoding also uses this store's id parser.
    from omnigent.factory.assignees import assigned_identity

    labels = {label["key"]: label.get("value", "") for label in row.labels}
    if inspect(row).transient:
        row.owner_id = owner_filter_id(row.requested_by)
    row.assignee_id = assigned_identity(labels.get("assignee"))
    kind = labels.get("kind")
    config: dict[str, Any] = {}
    if kind:
        with session.no_autoflush:
            project = session.get(
                SqlProject,
                (
                    current_workspace_id() if row.workspace_id is None else row.workspace_id,
                    row.project_id,
                ),
            )
        config = project_entity(project).config if project is not None else {}
    row.kind = kind if kind and kind in project_kinds(config) else None


def _lock_project(session: Session, project_id: str) -> Project | None:
    row = session.get(SqlProject, (current_workspace_id(), project_id), with_for_update=True)
    return project_entity(row) if row is not None else None


def _raises_needs_human(
    before: Sequence[Mapping[str, Any]], after: Sequence[Mapping[str, Any]]
) -> bool:
    """Whether a label edit raises needs-human, as the ask it opens: a new or changed value."""
    # Imported here: these modules import this store.
    from omnigent.factory.asks import raises_ask

    return raises_ask(before, after)


def _moves_alone(labels: Sequence[Mapping[str, Any]], changed: Mapping[str, Any]) -> bool:
    """Whether *changed* is a stage move on its own, so it may use the reserved events.

    A close also drops the ticket's wait, since a closed ticket waits on nothing; that
    must not cost a full ticket its last move.
    """
    # Imported here: stall's imports reach this store.
    from omnigent.factory.stall import WAITING_LABEL

    if "stage_id" not in changed or not set(changed) <= {"stage_id", "labels"}:
        return False
    if "labels" not in changed:
        return True

    def pairs(items: Sequence[Mapping[str, Any]]) -> list[tuple[Any, Any]]:
        return [(label.get("key"), label.get("value")) for label in items]

    kept = [label for label in labels if label.get("key") != WAITING_LABEL]
    return len(kept) < len(labels) and pairs(changed["labels"]) == pairs(kept)


def _label_edit_routine(
    before: Sequence[Mapping[str, Any]], after: Sequence[Mapping[str, Any]]
) -> bool:
    """Whether a label edit leaves needs-human and the assignee as they were."""
    # Imported here: these modules import this store.
    from omnigent.factory.asks import needs_human
    from omnigent.factory.assignees import ASSIGNEE_LABEL

    def assignee(labels: Sequence[Mapping[str, Any]]) -> object:
        return next(
            (label.get("value") for label in labels if label.get("key") == ASSIGNEE_LABEL), None
        )

    return needs_human(before) == needs_human(after) and assignee(before) == assignee(after)


def _changed_fields(row: SqlProjectTicket, change: TicketChange) -> dict[str, Any]:
    """The columns *change* sets to a new value, in their stored form."""
    changed: dict[str, Any] = {}
    for name in ("title", "description", "stage_id", "owner_id", "priority"):
        value = getattr(change, name)
        if value is not None and value != getattr(row, name):
            changed[name] = value
    if change.labels is not None and (labels := _labels(change.labels)) != row.labels:
        changed["labels"] = labels
    if change.related_ids is not None:
        related = _pack_related(change.related_ids)
        if related != row.related_ids:
            changed["related_ids"] = related
    return changed


def _card_params(project_id: str, ticket_ids: Sequence[str]) -> dict[str, Any]:
    """Bind values for a cached card statement built for ``len(ticket_ids)`` cards.

    ``card_*`` repeat the ids as plain strings for the totals' select list; ``ticket_*``
    compare with the id columns, so they bind through the columns' type.
    """
    params: dict[str, Any] = {"workspace_id": current_workspace_id(), "project_id": project_id}
    for index, ticket_id in enumerate(ticket_ids):
        params[f"ticket_{index}"] = ticket_id
        params[f"card_{index}"] = ticket_id
    return params


def _card_link_range(index: int) -> Any:
    link = SqlProjectTicketSession
    return select(link.ticket_id, link.session_id, link.created_at).where(
        link.workspace_id == bindparam("workspace_id"),
        link.project_id == bindparam("project_id"),
        link.ticket_id == bindparam(f"ticket_{index}"),
    )


# Built once per page size: a board page's per-card ranges reuse one statement and its
# compiled form instead of rebuilding up to TICKET_PAGE_MAX subqueries per read.
@functools.lru_cache(maxsize=CARD_STATEMENT_CACHE_MAX)
def _card_session_ids_statement(cards: int) -> Any:
    link = SqlProjectTicketSession
    ranges = [
        select(
            _card_link_range(index)
            .with_hint(
                link, "FORCE INDEX (ix_project_ticket_sessions_created)", dialect_name="mysql"
            )
            .order_by(link.created_at.desc(), link.session_id.desc())
            .limit(CARD_SESSIONS_MAX)
            .subquery()
        )
        for index in range(cards)
    ]
    candidates = union_all(*ranges).subquery()
    return select(candidates.c.ticket_id, candidates.c.session_id).order_by(
        candidates.c.ticket_id, candidates.c.created_at.desc(), candidates.c.session_id.desc()
    )


@functools.lru_cache(maxsize=CARD_STATEMENT_CACHE_MAX)
def _card_session_totals_statement(cards: int) -> Any:
    link = SqlProjectTicketSession
    ranges = []
    for index in range(cards):
        limited = (
            _card_link_range(index)
            .with_only_columns(link.session_id)
            .with_hint(link, "FORCE INDEX (PRIMARY)", dialect_name="mysql")
            .order_by(link.session_id)
            .limit(CARD_AGENTS_TOTAL_MAX + 1)
            .subquery()
        )
        ranges.append(
            select(bindparam(f"card_{index}", type_=String()), func.count()).select_from(limited)
        )
    return union_all(*ranges)


def _card_keys(cards: Sequence[tuple[str, str]]) -> list[tuple[str, str]]:
    """The distinct ``(board id, ticket id)`` cards of one batch, validated and in order."""
    if not cards:
        return []
    keys = list(
        dict.fromkeys(
            (_require_id(project_id, "project"), _require_id(ticket_id, "ticket"))
            for project_id, ticket_id in cards
        )
    )
    if len(keys) > TICKET_PAGE_MAX:
        raise ValueError("Too many ticket cards")
    return keys


def _card_pairs_params(cards: Sequence[tuple[str, str]]) -> dict[str, Any]:
    """Bind values for a card batch across boards, one board and ticket per card."""
    params: dict[str, Any] = {"workspace_id": current_workspace_id()}
    for index, (project_id, ticket_id) in enumerate(cards):
        params[f"project_{index}"] = project_id
        params[f"ticket_{index}"] = ticket_id
    return params


def _card_pair_range(index: int) -> Any:
    link = SqlProjectTicketSession
    return select(link.session_id, link.created_at).where(
        link.workspace_id == bindparam("workspace_id"),
        link.project_id == bindparam(f"project_{index}"),
        link.ticket_id == bindparam(f"ticket_{index}"),
    )


@functools.lru_cache(maxsize=CARD_STATEMENT_CACHE_MAX)
def _card_pairs_session_ids_statement(cards: int) -> Any:
    link = SqlProjectTicketSession
    ranges = []
    for index in range(cards):
        newest = (
            _card_pair_range(index)
            .with_hint(
                link, "FORCE INDEX (ix_project_ticket_sessions_created)", dialect_name="mysql"
            )
            .order_by(link.created_at.desc(), link.session_id.desc())
            .limit(CARD_SESSIONS_MAX)
            .subquery()
        )
        ranges.append(
            select(literal(index).label("card"), newest.c.session_id, newest.c.created_at)
        )
    candidates = union_all(*ranges).subquery()
    return select(candidates.c.card, candidates.c.session_id).order_by(
        candidates.c.card, candidates.c.created_at.desc(), candidates.c.session_id.desc()
    )


@functools.lru_cache(maxsize=CARD_STATEMENT_CACHE_MAX)
def _card_pairs_session_totals_statement(cards: int) -> Any:
    link = SqlProjectTicketSession
    ranges = []
    for index in range(cards):
        limited = (
            _card_pair_range(index)
            .with_only_columns(link.session_id)
            .with_hint(link, "FORCE INDEX (PRIMARY)", dialect_name="mysql")
            .order_by(link.session_id)
            .limit(CARD_AGENTS_TOTAL_MAX + 1)
            .subquery()
        )
        ranges.append(select(literal(index).label("card"), func.count()).select_from(limited))
    return union_all(*ranges)


@functools.lru_cache(maxsize=CARD_STATEMENT_CACHE_MAX)
def _card_asks_statement(cards: int) -> Any:
    event = SqlProjectTicketEvent
    workspace, project = bindparam("workspace_id"), bindparam("project_id")
    ranges = [
        select(
            _latest_event_query((workspace, project, bindparam(f"ticket_{index}")), "ask")
            .with_only_columns(event.ticket_id, event.id)
            .subquery()
        )
        for index in range(cards)
    ]
    keys = union_all(*ranges).subquery()
    statement = (
        select(event)
        .join(keys, (event.ticket_id == keys.c.ticket_id) & (event.id == keys.c.id))
        .where(event.workspace_id == workspace, event.project_id == project)
    )
    return envelope_row_query(statement, event)


@functools.lru_cache(maxsize=CARD_STATEMENT_CACHE_MAX)
def _card_pairs_asks_statement(cards: int) -> Any:
    event = SqlProjectTicketEvent
    workspace = bindparam("workspace_id")
    ranges = [
        select(
            _latest_event_query(
                (workspace, bindparam(f"project_{index}"), bindparam(f"ticket_{index}")), "ask"
            )
            .with_only_columns(event.project_id, event.ticket_id, event.id)
            .subquery()
        )
        for index in range(cards)
    ]
    keys = union_all(*ranges).subquery()
    statement = (
        select(event)
        .join(
            keys,
            (event.project_id == keys.c.project_id)
            & (event.ticket_id == keys.c.ticket_id)
            & (event.id == keys.c.id),
        )
        .where(event.workspace_id == workspace)
    )
    return envelope_row_query(statement, event)


@functools.lru_cache(maxsize=CARD_STATEMENT_CACHE_MAX)
def _card_pairs_links_statement(cards: int, limit: int) -> Any:
    link = SqlProjectTicketSession
    ranges = [
        select(
            _card_pair_range(index)
            .with_only_columns(link.project_id, link.ticket_id, link.session_id)
            .with_hint(
                link, "FORCE INDEX (ix_project_ticket_sessions_created)", dialect_name="mysql"
            )
            .order_by(link.created_at.desc(), link.session_id.desc())
            .limit(limit)
            .subquery()
        )
        for index in range(cards)
    ]
    keys = union_all(*ranges).subquery()
    statement = (
        select(link)
        .join(
            keys,
            (link.project_id == keys.c.project_id)
            & (link.ticket_id == keys.c.ticket_id)
            & (link.session_id == keys.c.session_id),
        )
        .where(link.workspace_id == bindparam("workspace_id"))
        .order_by(link.project_id, link.ticket_id, link.created_at.desc(), link.session_id.desc())
    )
    return envelope_row_query(statement, link)


def _latest_event_query(key: tuple[Any, Any, Any], kind: str) -> Any:
    workspace_id, project, ticket = key
    return (
        select(SqlProjectTicketEvent)
        .with_hint(
            SqlProjectTicketEvent,
            "FORCE INDEX (ix_project_ticket_events_kind)",
            dialect_name="mysql",
        )
        .where(
            SqlProjectTicketEvent.workspace_id == workspace_id,
            SqlProjectTicketEvent.project_id == project,
            SqlProjectTicketEvent.ticket_id == ticket,
            SqlProjectTicketEvent.kind == EVENT_KINDS[kind],
        )
        .order_by(SqlProjectTicketEvent.position.desc(), SqlProjectTicketEvent.id.desc())
        .limit(1)
    )


def _first_event_query(key: tuple[int, str, str], kind: str) -> Any:
    return (
        _latest_event_query(key, kind)
        .order_by(None)
        .order_by(SqlProjectTicketEvent.position, SqlProjectTicketEvent.id)
    )


def _awaiting_events(
    session: Session, key: tuple[int, str, str], *, before: int | None = None, lock: bool = False
) -> list[SqlProjectTicketEvent]:
    """The ticket's newest handed-off comments: one page of at most
    :data:`EVENT_PAGE_MAX` in each delivery state.

    Each page is one statement on its state's range of
    ``ix_project_ticket_events_notification``, read newest first, so the work doesn't
    grow with the ticket's history. Older handoffs past a page wait until newer ones
    are answered and they come into it.
    """
    rows: list[SqlProjectTicketEvent] = []
    for state in (NOTIFICATION_AWAITING_WORKER, NOTIFICATION_HANDOFF_PENDING):
        stmt = select(SqlProjectTicketEvent).where(
            *_awaiting_filter(key),
            SqlProjectTicketEvent.notification_state == state,
        )
        if before is not None:
            stmt = stmt.where(SqlProjectTicketEvent.position < before)
        # MySQL must use this state's index range, so a locked read locks only the
        # rows it returns.
        stmt = (
            stmt.with_hint(
                SqlProjectTicketEvent,
                "FORCE INDEX (ix_project_ticket_events_notification)",
                "mysql",
            )
            .order_by(SqlProjectTicketEvent.position.desc(), SqlProjectTicketEvent.id.desc())
            .limit(EVENT_PAGE_MAX)
        )
        if lock:
            stmt = stmt.with_for_update()
        flush_envelope_rows(session)
        rows += select_envelope_rows(session, stmt, SqlProjectTicketEvent)
    return rows


def _settle_handoffs(
    session: Session, key: tuple[int, str, str], *, session_id: str, before: int
) -> None:
    """Mark the ticket's comments before position *before* that wait on *session_id*
    as answered by it, in the caller's transaction. A comment that no other session
    still needs to answer is marked queued once its delivery is complete.

    Only the newest page in each delivery state is read and locked (see
    :func:`_awaiting_events`), whoever the comments wait on, so a reply's transaction
    locks at most ``2 * EVENT_PAGE_MAX`` events.
    """
    changes = []
    payloads = []
    for row in _awaiting_events(session, key, before=before, lock=True):
        recipients = row.payload.get(HANDOFF_PAYLOAD_KEY, {}).get("pending", [])
        if session_id not in recipients:
            continue
        remaining = [recipient for recipient in recipients if recipient != session_id]
        answered = row.payload.get(HANDOFF_PAYLOAD_KEY, {}).get("answered", [])
        payloads.append(
            {
                **row.payload,
                HANDOFF_PAYLOAD_KEY: {"pending": remaining, "answered": [*answered, session_id]},
            }
        )
        state = row.notification_state
        if not remaining and state == NOTIFICATION_AWAITING_WORKER:
            state = NOTIFICATION_QUEUED
        changes.append((row, state))
    if changes and not _update_notifications(session, changes, payloads):
        raise TicketStoreError("worker handoff changed during reply")


def _awaiting_filter(key: tuple[int, str, str]) -> tuple[Any, ...]:
    workspace_id, project, ticket = key
    return (
        SqlProjectTicketEvent.notification_state.in_(
            (NOTIFICATION_AWAITING_WORKER, NOTIFICATION_HANDOFF_PENDING)
        ),
        SqlProjectTicketEvent.workspace_id == workspace_id,
        SqlProjectTicketEvent.project_id == project,
        SqlProjectTicketEvent.ticket_id == ticket,
    )


def _check_kinds(kinds: Iterable[str]) -> None:
    unknown = sorted(set(kinds) - EVENT_KINDS.keys())
    if unknown:
        raise TicketStoreError(f"unknown event kind {unknown[0]!r}")


def _check_actor(actor: EventActor, session_ids: SessionIdCodec) -> None:
    if actor.session_id is not None:
        _stored_session(session_ids, actor.session_id, "session")
    if actor.agent_id is not None:
        _require_id(actor.agent_id, "agent")


def _event_row(
    ticket: SqlProjectTicket,
    position: int,
    kind: str,
    payload: dict[str, Any],
    actor: EventActor,
    now: int,
    session_ids: SessionIdCodec,
    notification_state: int = NOTIFICATION_PENDING,
    *,
    label_routine: bool = False,
    needs_human_raised: bool = False,
    event_id: str | None = None,
) -> SqlProjectTicketEvent:
    stored_session = (
        _stored_session(session_ids, actor.session_id, "session")
        if actor.session_id is not None
        else None
    )
    # The actor's cap is written by the store alone, so a payload can't add or drop it.
    stored_payload = {
        key: value
        for key, value in payload.items()
        if key
        not in (
            ACTOR_LEVEL_CAP_PAYLOAD_KEY,
            LABEL_ROUTINE_PAYLOAD_KEY,
            NEEDS_HUMAN_RAISED_PAYLOAD_KEY,
        )
    }
    stored_payload[TICKET_OWNER_PAYLOAD_KEY] = ticket.owner_id
    if actor.level_cap is not None:
        stored_payload[ACTOR_LEVEL_CAP_PAYLOAD_KEY] = actor.level_cap
    if label_routine:
        stored_payload[LABEL_ROUTINE_PAYLOAD_KEY] = True
    if kind == "updated" and "labels" in (payload.get("changes") or {}):
        # Written either way, so an event without it reads as one from an older writer.
        stored_payload[NEEDS_HUMAN_RAISED_PAYLOAD_KEY] = needs_human_raised
    return SqlProjectTicketEvent(
        project_id=ticket.project_id,
        ticket_id=ticket.id,
        id=uuid.uuid4().hex if event_id is None else _require_id(event_id, "event"),
        position=position,
        kind=EVENT_KINDS[kind],
        user_id=actor.user_id,
        session_id=stored_session,
        agent_id=parse_id(actor.agent_id),
        payload=stored_payload,
        created_at=now,
        notification_state=notification_state,
    )


def _has_room(ticket: SqlProjectTicket, *, stage_move: bool, reserve: int = 0) -> bool:
    limit = TICKET_EVENT_CAP if stage_move else TICKET_EVENT_CAP - STAGE_MOVE_RESERVE
    return ticket.next_event_position < limit - reserve


def _append(
    session: Session,
    ticket: SqlProjectTicket,
    kind: str,
    payload: dict[str, Any],
    actor: EventActor,
    notification_state: int = NOTIFICATION_PENDING,
    *,
    stage_move: bool = False,
    session_ids: SessionIdCodec,
    label_routine: bool = False,
    needs_human_raised: bool = False,
    event_id: str | None = None,
) -> SqlProjectTicketEvent:
    """Add an event at the locked ticket's next position and advance its counters."""
    if not _has_room(ticket, stage_move=stage_move):
        raise TicketEventCapError(
            f"This ticket has reached its limit of {TICKET_EVENT_CAP} activity entries"
            if stage_move
            else f"This ticket has reached its activity limit; only stage moves can still be "
            f"recorded, up to {TICKET_EVENT_CAP} entries"
        )
    now = now_epoch()
    event = _event_row(
        ticket,
        ticket.next_event_position,
        kind,
        payload,
        actor,
        now,
        session_ids,
        notification_state,
        label_routine=label_routine,
        needs_human_raised=needs_human_raised,
        event_id=event_id,
    )
    session.add(event)
    ticket.next_event_position += 1
    if kind == "comment":
        ticket.comment_count += 1
    ticket.updated_at = now
    return event


# ── Stage edits, run inside the caller's transaction ─────────────────────────


def lock_stage_tickets(
    session: Session, project_id: str, stage_id: str, *, limit: int
) -> list[SqlProjectTicket]:
    """Lock and return up to *limit* of a project's tickets in *stage_id*.

    For a stage edit, which holds the project row's lock. Served by
    ``ix_project_tickets_stage``.
    """
    stmt = (
        select(SqlProjectTicket)
        .with_hint(
            SqlProjectTicket, "FORCE INDEX (ix_project_tickets_stage)", dialect_name="mysql"
        )
        .where(
            SqlProjectTicket.workspace_id == current_workspace_id(),
            SqlProjectTicket.project_id == project_id,
            SqlProjectTicket.stage_id == stage_id,
        )
        .order_by(SqlProjectTicket.created_at.desc(), SqlProjectTicket.id.desc())
        .limit(limit)
        .with_for_update()
    )
    return select_envelope_rows(session, stmt, SqlProjectTicket)


def move_locked_ticket(
    session: Session,
    ticket: SqlProjectTicket,
    stage_id: str,
    *,
    latest_update: str,
    payload: dict[str, Any],
    actor: EventActor,
    session_ids: SessionIdCodec,
) -> SqlProjectTicketEvent | None:
    """Move a ticket that *session* has locked to *stage_id*, recording an ``updated`` event.

    It may use the events :data:`STAGE_MOVE_RESERVE` keeps. A ticket with no room
    left still moves, without the event, so a stage edit is never blocked by one
    ticket's history.

    :returns: The event's row, or ``None`` when the ticket had no room for one. The row
        gets its workspace when the session flushes, so build its public event with
        :func:`flushed_event` after the flush.
    """
    ticket.stage_id = stage_id
    ticket.latest_update = latest_update
    _keep_filter_columns(session, ticket)
    if not _has_room(ticket, stage_move=True):
        ticket.updated_at = now_epoch()
        return None
    return _append(
        session, ticket, "updated", payload, actor, stage_move=True, session_ids=session_ids
    )


def flushed_event(row: SqlProjectTicketEvent, session_ids: SessionIdCodec) -> TicketEvent:
    """The public event for *row*, a ticket event its session has already flushed."""
    if row.workspace_id is None:
        raise TicketStoreError("a ticket event has no workspace until its session flushes")
    return _event(row, session_ids)
