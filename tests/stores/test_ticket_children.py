"""A parent's ordered child tickets, on any project, and each child's link back.

These live with the store tests so every database lane runs them.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator

import pytest
import sqlalchemy as sa

from omnigent.db.db_models import SqlProjectTicket, current_workspace_id, workspace_scope
from omnigent.db.utils import get_or_create_engine
from omnigent.factory.ticket_store import (
    CHILDREN_MAX,
    STAGE_MOVE_RESERVE,
    TICKET_EVENT_CAP,
    EventActor,
    SqlAlchemyProjectTicketStore,
    TicketParentNotFoundError,
    TicketRef,
    TicketStoreError,
)
from tests.stores.test_ticket_filter_reads import _ensure_project

ACTOR = EventActor(user_id="filer@example.com")


@pytest.fixture
def store(db_uri: str) -> SqlAlchemyProjectTicketStore:
    return SqlAlchemyProjectTicketStore(db_uri)


@pytest.fixture(autouse=True)
def _default_workspace() -> Iterator[None]:
    with workspace_scope(0):
        yield


def _project(store: SqlAlchemyProjectTicketStore) -> str:
    project = uuid.uuid4().hex
    _ensure_project(store, project)
    return project


def _ticket(store: SqlAlchemyProjectTicketStore, project: str, title: str) -> TicketRef:
    ticket = store.create_ticket(
        project, title=title, description="", stage_id="open", actor=ACTOR
    )
    return TicketRef(project, ticket.id)


def _children(store: SqlAlchemyProjectTicketStore, ref: TicketRef) -> list[TicketRef]:
    family = store.get_family(ref.project_id, ref.ticket_id)
    assert family is not None
    return family.children


def _parent(store: SqlAlchemyProjectTicketStore, ref: TicketRef) -> TicketRef | None:
    family = store.get_family(ref.project_id, ref.ticket_id)
    assert family is not None
    return family.parent


def test_children_on_other_projects_keep_the_parents_order(
    store: SqlAlchemyProjectTicketStore,
) -> None:
    home, east, west = _project(store), _project(store), _project(store)
    parent = _ticket(store, home, "Outcome")
    a, b, c = _ticket(store, east, "A"), _ticket(store, west, "B"), _ticket(store, home, "C")

    store.place_child(parent, a, position=None, actor=ACTOR)
    store.place_child(parent, b, position=None, actor=ACTOR)
    store.place_child(parent, c, position=0, actor=ACTOR)
    assert _children(store, parent) == [c, a, b]
    assert {_parent(store, ref) for ref in (a, b, c)} == {parent}

    written = store.place_child(parent, b, position=1, actor=ACTOR)
    assert written is not None and written.family.children == [c, b, a]
    assert [event.payload["changes"] for event in written.parent_events] == [
        {"children": {"action": "moved", **b.view(), "position": 1}}
    ]
    # A move leaves the child's own link alone.
    assert written.child_events == []

    # A position past the end puts the child last.
    store.place_child(parent, c, position=99, actor=ACTOR)
    assert _children(store, parent) == [b, a, c]


def test_moving_a_child_to_where_it_is_records_nothing(
    store: SqlAlchemyProjectTicketStore,
) -> None:
    project = _project(store)
    parent, child = _ticket(store, project, "Parent"), _ticket(store, project, "Child")
    store.place_child(parent, child, position=None, actor=ACTOR)
    before = store.get_ticket(project, parent.ticket_id)

    written = store.place_child(parent, child, position=0, actor=ACTOR)

    assert written is not None and written.parent_events == [] and written.child_events == []
    after = store.get_ticket(project, parent.ticket_id)
    assert before is not None and after is not None
    assert after.next_event_position == before.next_event_position


def test_adding_and_removing_records_on_both_tickets(store: SqlAlchemyProjectTicketStore) -> None:
    home, other = _project(store), _project(store)
    parent, child = _ticket(store, home, "Parent"), _ticket(store, other, "Child")

    added = store.place_child(parent, child, position=None, actor=ACTOR)
    assert added is not None
    assert added.parent_events[0].payload["changes"]["children"]["action"] == "added"
    assert [event.payload["changes"] for event in added.child_events] == [
        {"parent": parent.view()}
    ]
    assert added.child is not None and added.child.project_id == other

    removed = store.remove_child(parent, child, actor=ACTOR)
    assert removed is not None and removed.family.children == []
    assert [event.payload["changes"] for event in removed.child_events] == [{"parent": None}]
    assert _parent(store, child) is None
    with pytest.raises(TicketStoreError, match="isn't one of this ticket's children"):
        store.remove_child(parent, child, actor=ACTOR)


def test_a_child_has_one_parent_and_no_cycles(store: SqlAlchemyProjectTicketStore) -> None:
    project = _project(store)
    top, middle, bottom, other = (_ticket(store, project, name) for name in "TMBO")
    store.place_child(top, middle, position=None, actor=ACTOR)
    store.place_child(middle, bottom, position=None, actor=ACTOR)

    with pytest.raises(TicketStoreError, match="already has a parent"):
        store.place_child(other, bottom, position=None, actor=ACTOR)
    with pytest.raises(TicketStoreError, match="its own descendant"):
        store.place_child(bottom, top, position=None, actor=ACTOR)
    with pytest.raises(TicketStoreError, match="its own child"):
        store.place_child(top, top, position=None, actor=ACTOR)
    # Removed from its parent, it can go elsewhere.
    store.remove_child(middle, bottom, actor=ACTOR)
    store.place_child(other, bottom, position=None, actor=ACTOR)
    assert _parent(store, bottom) == other


def test_missing_tickets_and_the_child_cap(store: SqlAlchemyProjectTicketStore) -> None:
    project = _project(store)
    parent = _ticket(store, project, "Parent")
    gone = TicketRef(project, uuid.uuid4().hex)
    assert store.place_child(parent, gone, position=None, actor=ACTOR) is None
    assert store.get_family(project, gone.ticket_id) is None

    for index in range(CHILDREN_MAX):
        store.place_child(parent, _ticket(store, project, f"C{index}"), position=None, actor=ACTOR)
    with pytest.raises(TicketStoreError, match=f"at most {CHILDREN_MAX} children"):
        store.place_child(parent, _ticket(store, project, "One more"), position=None, actor=ACTOR)
    assert len(_children(store, parent)) == CHILDREN_MAX


def test_a_back_link_its_parent_no_longer_backs_doesnt_hold_the_child(
    store: SqlAlchemyProjectTicketStore,
) -> None:
    home, east = _project(store), _project(store)
    gone, kept, child = (
        _ticket(store, home, "Gone"),
        _ticket(store, home, "Kept"),
        _ticket(store, east, "Child"),
    )
    store.place_child(gone, child, position=None, actor=ACTOR)
    assert store.delete_ticket(gone.project_id, gone.ticket_id)

    store.place_child(kept, child, position=None, actor=ACTOR)
    assert _children(store, kept) == [child]
    assert _parent(store, child) == kept


def test_a_ticket_filed_under_a_parent_is_its_child_in_the_same_write(
    store: SqlAlchemyProjectTicketStore,
) -> None:
    project = _project(store)
    parent = _ticket(store, project, "Parent")

    created, events, family = store.create_ticket_recording(
        project, title="Child", description="", stage_id="open", actor=ACTOR, parent=parent
    )

    child = TicketRef(project, created.id)
    assert family is not None
    assert [event.kind for event in events] == ["created"]
    assert _children(store, parent) == [child]
    assert _parent(store, child) == parent
    assert [event.payload["changes"]["children"]["action"] for event in family.parent_events] == [
        "added"
    ]
    assert [event.payload["changes"] for event in family.child_events] == [
        {"parent": parent.view()}
    ]


def test_a_ticket_without_a_parent_records_no_link(store: SqlAlchemyProjectTicketStore) -> None:
    project = _project(store)

    created, _events, family = store.create_ticket_recording(
        project, title="Loose", description="", stage_id="open", actor=ACTOR
    )

    assert family is None
    assert _parent(store, TicketRef(project, created.id)) is None


def test_a_parent_that_cant_take_the_child_refuses_the_whole_create(
    db_uri: str, store: SqlAlchemyProjectTicketStore
) -> None:
    project = _project(store)
    gone = TicketRef(project, uuid.uuid4().hex)
    with pytest.raises(TicketParentNotFoundError):
        store.create_ticket(
            project, title="Orphan", description="", stage_id="open", actor=ACTOR, parent=gone
        )

    parent = _ticket(store, project, "Full")
    for index in range(CHILDREN_MAX):
        store.place_child(parent, _ticket(store, project, f"C{index}"), position=None, actor=ACTOR)
    with pytest.raises(TicketStoreError, match=f"at most {CHILDREN_MAX} children"):
        store.create_ticket(
            project, title="Late", description="", stage_id="open", actor=ACTOR, parent=parent
        )

    with get_or_create_engine(db_uri).connect() as connection:
        titles = connection.execute(
            sa.select(SqlProjectTicket.title)
            .where(SqlProjectTicket.workspace_id == current_workspace_id())
            .where(SqlProjectTicket.project_id == project)
        ).scalars()
        assert {"Orphan", "Late"}.isdisjoint(titles)


def test_a_full_activity_log_doesnt_strand_a_link(
    db_uri: str, store: SqlAlchemyProjectTicketStore
) -> None:
    home, east = _project(store), _project(store)
    parent, child = _ticket(store, home, "Parent"), _ticket(store, east, "Child")
    store.place_child(parent, child, position=None, actor=ACTOR)
    full = TICKET_EVENT_CAP - STAGE_MOVE_RESERVE
    with get_or_create_engine(db_uri).begin() as connection:
        connection.execute(
            sa.update(SqlProjectTicket)
            .where(SqlProjectTicket.workspace_id == current_workspace_id())
            .where(SqlProjectTicket.project_id.in_([home, east]))
            .values(next_event_position=full)
        )

    written = store.remove_child(parent, child, actor=ACTOR)
    assert written is not None
    assert (written.parent_events, written.child_events) == ([], [])
    assert _children(store, parent) == []
    assert _parent(store, child) is None


def test_a_replacement_takes_the_childs_place_even_in_a_full_list(
    store: SqlAlchemyProjectTicketStore,
) -> None:
    home, other = _project(store), _project(store)
    parent = _ticket(store, home, "Outcome")
    children = [_ticket(store, home, f"Step {index}") for index in range(CHILDREN_MAX)]
    for child in children:
        store.place_child(parent, child, position=None, actor=ACTOR)
    copy = _ticket(store, other, "Step 3, moved")

    written = store.replace_child(parent, children[3], copy, actor=ACTOR)

    assert written is not None
    added, gone = written
    # Both halves are reported, so live views drop the original too.
    assert [event.payload["changes"]["children"]["action"] for event in added.parent_events] == [
        "removed",
        "added",
    ]
    assert gone.child is not None and gone.child_events
    assert _children(store, parent) == [*children[:3], copy, *children[4:]]
    assert _parent(store, copy) == parent
    assert _parent(store, children[3]) is None


def test_a_refused_replacement_changes_nothing(store: SqlAlchemyProjectTicketStore) -> None:
    home = _project(store)
    parent, other_parent = _ticket(store, home, "Outcome"), _ticket(store, home, "Other")
    child, taken, stray = (_ticket(store, home, name) for name in ("A", "B", "C"))
    store.place_child(parent, child, position=None, actor=ACTOR)
    store.place_child(other_parent, taken, position=None, actor=ACTOR)

    # The replacement already has a parent.
    with pytest.raises(TicketStoreError, match="already has a parent"):
        store.replace_child(parent, child, taken, actor=ACTOR)
    # What it replaces isn't a child.
    with pytest.raises(TicketStoreError, match="isn't one of"):
        store.replace_child(parent, stray, _ticket(store, home, "D"), actor=ACTOR)

    assert _children(store, parent) == [child]
    assert _parent(store, child) == parent
    assert _parent(store, taken) == other_parent
