"""Real spend queries retain bounded reads and sortable day windows."""

from __future__ import annotations

import time
from collections import Counter
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from contextvars import ContextVar
from typing import Any

import pytest

from omnigent.db.db_models import DEFAULT_WORKSPACE_ID
from omnigent.db.envelope import (
    FACTORY_ENVELOPE_DOMAIN,
    EnvelopeCipherUnavailableError,
    set_envelope_cipher,
)
from omnigent.factory.background import set_background_scope
from omnigent.factory.beta import cost, hooks
from omnigent.factory.beta.cost import spend, total_key
from omnigent.factory.beta.store import (
    Additions,
    BetaStoreError,
    SqlAlchemyBetaFactoryStore,
    day_of,
)
from omnigent.factory.ticket_store import EventActor
from tests._helpers.statements import recorded_statements
from tests.db.test_envelope import _XorCipher
from tests.factory.conftest import FakeClock
from tests.factory.test_notifications import OWNER, _Board


@pytest.fixture(autouse=True)
def _refusals(monkeypatch: pytest.MonkeyPatch) -> Counter[str]:
    counted: Counter[str] = Counter()
    monkeypatch.setattr(hooks, "REFUSED", counted)
    return counted


def _selects(statements: list[str]) -> list[str]:
    return [statement for statement in statements if statement.lstrip().startswith("SELECT")]


def test_spend_reads_the_window_as_one_range(
    store: SqlAlchemyBetaFactoryStore,
    project: str,
    clock: FakeClock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Spend reads one bounded SQL range and excludes documents outside its day window."""
    today = day_of(clock.now)
    for day in (today - 3, today - 2, today - 1, today, today + 1):
        store.add_to_totals(
            project,
            "cost_day",
            {total_key(day, "a"): day - today + 10, total_key(day, "b"): 1},
            field="micros",
        )
    read: list[str] = []
    decode = store._doc

    def note_read(project_hex: str, kind: str, row: Any, *payload: Any) -> Any:
        read.append(row.doc_key.decode())
        return decode(project_hex, kind, row, *payload)

    monkeypatch.setattr(store, "_doc", note_read)
    with recorded_statements(engines=[store._engine]) as statements:
        result = spend(store, project, days=2, now=clock.now)
    assert result["by_day"] == [
        {"day": today - 1, "micros": 10},
        {"day": today, "micros": 11},
    ]
    assert result["total_micros"] == 21 and type(result["total_micros"]) is int
    assert (result["first_day"], result["last_day"]) == (today - 1, today)
    assert result["unit"] == "micro_usd" and result["approximate"] is True
    assert result["approximation_reasons"] == ["lossy_collection"]
    # One query, and the documents of days before and after the window are never read.
    selects = _selects(statements)
    assert len(selects) == 1 and "LIMIT" in selects[0].upper()
    assert read == [total_key(day, root) for day in (today - 1, today) for root in "ab"]
    assert spend(store, project, days=400, now=clock.now)["total_micros"] == 7 + 8 + 9 + 10 + 4
    for days in (0, -1, 401):
        with pytest.raises(BetaStoreError):
            spend(store, project, days=days, now=clock.now)


def test_days_of_different_lengths_keep_their_order(
    store: SqlAlchemyBetaFactoryStore,
    project: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Day 10000 has one more digit than day 9999. Without the zero padding, "10000:"
    # would sort before "9999:", and a range from one to the other would hold nothing.
    """Zero-padded day keys preserve spend window order across a digit boundary."""
    monkeypatch.setattr(cost, "PAGE_MAX", 1)
    store.add_to_totals(
        project,
        "cost_day",
        {total_key(day, "root"): day - 9_997 for day in (9_998, 9_999, 10_000, 10_001)},
        field="micros",
    )
    assert total_key(9_999, "root") == "009999:root"
    with recorded_statements(engines=[store._engine]) as statements:
        result = spend(store, project, days=2, now=10_000 * 86_400 + 1)
    assert result["by_day"] == [{"day": 9_999, "micros": 2}, {"day": 10_000, "micros": 3}]
    assert result["total_micros"] == 5 and len(_selects(statements)) == 2


_principal: ContextVar[int | None] = ContextVar("test_cost_principal", default=None)


@contextmanager
def _principal_scope(workspace_id: int) -> Iterator[None]:
    """The background principal a deployment's provider enters for a workspace."""
    token = _principal.set(workspace_id)
    try:
        yield
    finally:
        _principal.reset(token)


class _PrincipalCipher(_XorCipher):
    """A key service that refuses to seal a payload without a background principal."""

    def encrypt(self, plaintext: bytes) -> tuple[dict[str, str], bytes]:
        if _principal.get() is None:
            raise EnvelopeCipherUnavailableError("no principal")
        return super().encrypt(plaintext)


def test_a_flush_writes_its_totals_under_the_background_scope(db_uri: str) -> None:
    """The flush thread has no request, so it enters the background scope like other workers."""
    board = _Board(db_uri)
    runtime = board.factory
    project = board.project()
    session = board.conversations.get_conversation(board.session(project))
    assert session is not None
    runtime.start_beta_hooks()
    set_envelope_cipher(_PrincipalCipher("factory"), domain=FACTORY_ENVELOPE_DOMAIN)
    set_background_scope(_principal_scope)
    try:
        runtime.cost_delta(session, None, 0.25)
        assert runtime._stores["cost_buffer"].flush() == 1
        with _principal_scope(DEFAULT_WORKSPACE_ID):
            assert cost.spend(runtime.beta, project.id)["total_micros"] == 250_000
    finally:
        set_background_scope(None)
        set_envelope_cipher(None, domain=FACTORY_ENVELOPE_DOMAIN)
        runtime.close()


def test_a_scope_that_cannot_open_drops_only_its_own_totals(db_uri: str) -> None:
    """A provider outage counts that chunk as dropped; the flush goes on to the next project."""
    board = _Board(db_uri)
    runtime = board.factory
    projects = [board.project(), board.project()]
    sessions = [board.conversations.get_conversation(board.session(p)) for p in projects]
    entries: list[int] = []

    def provider(workspace_id: int) -> AbstractContextManager[None]:
        entries.append(workspace_id)
        if len(entries) == 1:
            raise EnvelopeCipherUnavailableError("key service unavailable")
        return nullcontext()

    runtime.start_beta_hooks()
    set_background_scope(provider)
    try:
        for session in sessions:
            assert session is not None
            runtime.cost_delta(session, None, 0.25)
        buffer = runtime._stores["cost_buffer"]
        assert buffer.flush() == 1
        # The second project's scope opens again to charge its cost to its tickets.
        assert buffer.dropped == 1 and len(entries) == 3
        written = [cost.spend(runtime.beta, p.id)["total_micros"] for p in projects]
        assert sorted(written) == [0, 250_000]
    finally:
        set_background_scope(None)
        runtime.close()


def test_a_charge_waits_for_its_day_total_and_splits_among_its_tickets(db_uri: str) -> None:
    """A session's cost reaches its tickets only once its day total is written, shared
    evenly between them, so the tickets' charges never add up past the day's spend; a
    sub-agent without links of its own charges its root session's tickets."""
    board = _Board(db_uri)
    runtime = board.factory
    project = board.project()
    root = board.conversations.get_conversation(board.session(project))
    assert root is not None
    child = board.conversations.create_conversation(
        kind="sub_agent",
        title="general-purpose:abc",
        parent_conversation_id=root.id,
        project_id=project.id,
        sub_agent_name="general-purpose",
    )
    stored_child = board.conversations.get_conversation(child.id)
    assert stored_child is not None
    tickets = [
        runtime.tickets.create_ticket(
            project.id,
            title=title,
            description="",
            stage_id="in_progress",
            actor=EventActor(user_id=OWNER),
        ).id
        for title in ("Notes", "Build")
    ]
    for ticket in tickets:
        runtime.tickets.link_session(project.id, ticket, root.id)
    runtime.start_beta_hooks()
    store = runtime.beta
    real_add = store.add_to_totals
    deferring = {"cost_day"}

    def add(project_id: str, kind: str, amounts: Any, *, field: str) -> Any:
        if kind in deferring:
            return Additions(deferred=tuple(amounts))
        return real_add(project_id, kind, amounts, field=field)

    store.add_to_totals = add  # type: ignore[method-assign]
    try:
        runtime.cost_delta(root, None, 0.25)
        runtime.cost_delta(stored_child, None, 0.5)
        buffer = runtime._stores["cost_buffer"]
        assert buffer.flush() == 0
        today = day_of(time.time())
        assert cost.ticket_spend(store, project.id, today, today) == ({}, 0)
        deferring.clear()
        assert buffer.flush() == 1
        assert cost.spend(store, project.id)["total_micros"] == 750_000
        assert cost.ticket_spend(store, project.id, today, today) == (
            dict.fromkeys(tickets, 375_000),
            0,
        )
    finally:
        runtime.close()


def test_a_link_read_that_stops_partway_says_which_sessions_it_finished(db_uri: str) -> None:
    """A capped read never hands back part of a session's links as if they were all of
    them; a session with more links than the cap keeps the first ones."""
    board = _Board(db_uri)
    runtime = board.factory
    project = board.project()
    sessions = sorted(board.session(project) for _ in range(3))
    tickets = sorted(
        runtime.tickets.create_ticket(
            project.id,
            title=f"Ticket {index}",
            description="",
            stage_id="in_progress",
            actor=EventActor(user_id=OWNER),
        ).id
        for index in range(3)
    )
    for ticket in tickets:
        runtime.tickets.link_session(project.id, ticket, sessions[0])
    for ticket in tickets[:2]:
        runtime.tickets.link_session(project.id, ticket, sessions[2])
    read = runtime.tickets.session_ticket_links

    # The read stops inside the last session: it's left for the next read.
    found, done = read(project.id, sessions, limit=4)
    assert found == {sessions[0]: tickets}
    assert done == {sessions[0], sessions[1]}
    assert read(project.id, [sessions[2]], limit=4) == (
        {sessions[2]: tickets[:2]},
        {sessions[2]},
    )
    # A session past the cap on its own keeps its first links, and the read moves on.
    found, done = read(project.id, sessions, limit=2)
    assert found == {sessions[0]: tickets[:2]}
    assert done == {sessions[0]}
