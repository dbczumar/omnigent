"""Audience routing for an Omni Agent's memory writes."""

from __future__ import annotations

import copy
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

import pytest
from pydantic import ValidationError

from omnigent.errors import ErrorCode, OmnigentError
from omnigent.omni_agents.memory import (
    NEEDS_MANAGER_MEMORY,
    SHARED_ROOT,
    SOURCE_VISIBILITY,
    AudienceScope,
    MemoryKind,
    MemoryToolInput,
    MemoryWriteRequest,
    RoutingAction,
    RoutingReason,
    SaveChoice,
    SourceKind,
    SourceVisibility,
    decide_memory_save,
    personal_root,
    preferences_path,
    route_memory_write,
    source_visibility,
)


@dataclass(frozen=True)
class FakeDoc:
    key: str
    payload: dict[str, Any]
    updated_at: int


@dataclass(frozen=True)
class FakePage:
    items: list[FakeDoc]
    next_cursor: str | None


@dataclass
class FakeDocs:
    """An in-memory document store with the Factory beta store's semantics."""

    clock: float = 1_000.0
    docs: dict[tuple[str, str, str], FakeDoc] = field(default_factory=dict)

    def get_doc(self, project_id: str, kind: str, key: str) -> FakeDoc | None:
        doc = self.docs.get((project_id, kind, key))
        return copy.deepcopy(doc)

    def get_docs_across_projects(
        self, kind: str, refs: Sequence[tuple[str, str]]
    ) -> dict[tuple[str, str], FakeDoc]:
        return {
            (project_id, key): copy.deepcopy(doc)
            for project_id, key in refs
            if (doc := self.docs.get((project_id, kind, key))) is not None
        }

    def list_docs(
        self,
        project_id: str,
        kind: str,
        *,
        prefix: str = "",
        after: str | None = None,
        limit: int = 50,
    ) -> FakePage:
        keys = sorted(
            key
            for (pid, k, key) in self.docs
            if pid == project_id
            and k == kind
            and key.startswith(prefix)
            and (after is None or key > after)
        )
        page = keys[:limit]
        items = [copy.deepcopy(self.docs[(project_id, kind, key)]) for key in page]
        return FakePage(items, page[-1] if len(keys) > limit else None)

    def put_doc(
        self,
        project_id: str,
        kind: str,
        key: str,
        payload: dict[str, Any],
        *,
        insert_only: bool = False,
    ) -> bool:
        if insert_only and (project_id, kind, key) in self.docs:
            return False
        self._store(project_id, kind, key, payload)
        return True

    def update_doc(self, project_id, kind, key, change, *, matches=None, take_quota=True) -> bool:
        del take_quota
        doc = self.docs.get((project_id, kind, key))
        if doc is None or (matches is not None and not matches(copy.deepcopy(doc.payload))):
            return False
        updated = change(copy.deepcopy(doc.payload))
        if updated is None:
            return False
        self._store(project_id, kind, key, updated)
        return True

    def delete_doc(self, project_id: str, kind: str, key: str) -> bool:
        return self.docs.pop((project_id, kind, key), None) is not None

    def now(self) -> float:
        return self.clock

    def _store(self, project_id: str, kind: str, key: str, payload: dict[str, Any]) -> None:
        self.clock += 1
        self.docs[(project_id, kind, key)] = FakeDoc(key, copy.deepcopy(payload), int(self.clock))


def _request(**overrides: Any) -> MemoryWriteRequest:
    fields: dict[str, Any] = {
        "agent_id": "agent-1",
        "person": "alice",
        "leaf": "build/notes",
        "content": "The build needs the cache warmed first.",
    }
    return MemoryWriteRequest(**(fields | overrides))


@pytest.mark.parametrize("kind", list(SourceKind))
def test_a_source_not_everyone_sees_is_never_shared_on_its_own(kind: SourceKind) -> None:
    request = _request(requested_scope=AudienceScope.SHARED, source_kind=kind)
    decision = route_memory_write(
        request, actor_is_manager=True, verified_source_visibility=SOURCE_VISIBILITY[kind]
    )
    if SOURCE_VISIBILITY[kind] is SourceVisibility.SHARED:
        assert decision.action is RoutingAction.WRITE
        assert decision.scope is AudienceScope.SHARED
        assert decision.path == f"{SHARED_ROOT}/build/notes"
        assert decision.owner is None
    else:
        assert decision.action is RoutingAction.ASK
        assert decision.scope is None and decision.path is None
        assert decision.reason is RoutingReason.PRIVATE_SOURCE
        assert decision.pending is not None
        assert decision.pending.person == "alice"


def test_an_unnamed_source_counts_as_private() -> None:
    assert source_visibility(None) is SourceVisibility.PRIVATE_SOURCE
    decision = route_memory_write(
        _request(requested_scope=AudienceScope.SHARED), actor_is_manager=True
    )
    assert decision.action is RoutingAction.ASK
    assert decision.reason is RoutingReason.PRIVATE_SOURCE


def test_a_task_source_needs_the_persons_ok_even_for_a_manager() -> None:
    for kind in (SourceKind.TICKET, SourceKind.WORK_RESULT):
        request = _request(requested_scope=AudienceScope.SHARED, source_kind=kind)
        decision = route_memory_write(request, actor_is_manager=True)
        assert decision.action is RoutingAction.ASK


def _needs_manager() -> Any:
    request = _request(requested_scope=AudienceScope.SHARED, source_kind=SourceKind.PR)
    decision = route_memory_write(
        request, actor_is_manager=False, verified_source_visibility=SourceVisibility.SHARED
    )
    assert decision.pending is not None
    return decision


def test_a_shared_write_by_a_non_manager_asks() -> None:
    decision = _needs_manager()
    assert decision.action is RoutingAction.ASK
    assert decision.reason is RoutingReason.NEEDS_MANAGER


def test_an_editor_cannot_self_approve_a_save_that_needs_a_manager() -> None:
    pending = _needs_manager().pending
    with pytest.raises(OmnigentError) as caught:
        decide_memory_save(pending, SaveChoice.EVERYONE, person="alice", actor_is_manager=False)
    assert caught.value.code is ErrorCode.FORBIDDEN
    assert caught.value.message == NEEDS_MANAGER_MEMORY
    mine = decide_memory_save(pending, SaveChoice.MINE, person="alice", actor_is_manager=False)
    assert mine.scope is AudienceScope.PERSONAL and mine.owner == "alice"
    dropped = decide_memory_save(
        pending, SaveChoice.DISCARD, person="alice", actor_is_manager=False
    )
    assert dropped.action is RoutingAction.DISCARD and dropped.path is None


def test_a_manager_approves_a_save_that_needs_one() -> None:
    pending = _needs_manager().pending
    approved = decide_memory_save(
        pending, SaveChoice.EVERYONE, person="boss", actor_is_manager=True
    )
    assert approved.action is RoutingAction.WRITE and approved.scope is AudienceScope.SHARED
    assert approved.reason is RoutingReason.MANAGER_APPROVED
    assert approved.path == f"{SHARED_ROOT}/build/notes" and approved.owner is None
    own = decide_memory_save(pending, SaveChoice.EVERYONE, person="alice", actor_is_manager=True)
    assert own.scope is AudienceScope.SHARED
    # A Manager can't file another person's save in that person's own memory.
    with pytest.raises(OmnigentError) as caught:
        decide_memory_save(pending, SaveChoice.MINE, person="boss", actor_is_manager=True)
    assert caught.value.code is ErrorCode.FORBIDDEN
    # Nor answer another Editor's save without being a Manager.
    with pytest.raises(OmnigentError) as caught:
        decide_memory_save(pending, SaveChoice.EVERYONE, person="bob", actor_is_manager=False)
    assert caught.value.code is ErrorCode.NOT_FOUND


def test_a_manager_cannot_answer_someone_elses_private_source_save() -> None:
    request = _request(requested_scope=AudienceScope.SHARED, source_kind=SourceKind.DM)
    pending = route_memory_write(request, actor_is_manager=True).pending
    with pytest.raises(OmnigentError) as caught:
        decide_memory_save(pending, SaveChoice.EVERYONE, person="boss", actor_is_manager=True)
    assert caught.value.code is ErrorCode.NOT_FOUND


@pytest.mark.parametrize(
    "verified", [None, SourceVisibility.PRIVATE_SOURCE, SourceVisibility.TASK_ONLY]
)
def test_a_claimed_public_source_is_not_shared_unless_verified(verified) -> None:
    request = _request(requested_scope=AudienceScope.SHARED, source_kind=SourceKind.FILE)
    decision = route_memory_write(
        request, actor_is_manager=True, verified_source_visibility=verified
    )
    assert decision.action is RoutingAction.ASK
    assert decision.reason is RoutingReason.PRIVATE_SOURCE


def test_a_verified_source_cannot_widen_a_private_claim() -> None:
    request = _request(requested_scope=AudienceScope.SHARED, source_kind=SourceKind.DM)
    decision = route_memory_write(
        request, actor_is_manager=True, verified_source_visibility=SourceVisibility.SHARED
    )
    assert decision.action is RoutingAction.ASK


@pytest.mark.parametrize(
    "field_name",
    ["choice", "person", "agent_id", "actor_is_manager", "verified_source_visibility", "owner"],
)
def test_the_model_cannot_set_trusted_fields(field_name: str) -> None:
    base = {"path": "build/notes", "content": "c"}
    with pytest.raises(ValidationError):
        MemoryToolInput(**base, **{field_name: "everyone"})


def test_the_write_request_carries_no_answer() -> None:
    with pytest.raises(ValidationError):
        MemoryWriteRequest(agent_id="a", person="p", leaf="x", content="c", choice="everyone")


def test_a_tool_input_routes_for_the_server_known_person() -> None:
    tool = MemoryToolInput(
        path="build/notes",
        content="c",
        scope=AudienceScope.SHARED,
        summary="cache",
        source_kind=SourceKind.PR,
    )
    request = MemoryWriteRequest.from_tool(tool, agent_id="agent-1", person="alice")
    assert request.person == "alice" and request.leaf == "build/notes"
    assert route_memory_write(request, actor_is_manager=True).action is RoutingAction.ASK
    shared = route_memory_write(
        request, actor_is_manager=True, verified_source_visibility=SourceVisibility.SHARED
    )
    assert shared.scope is AudienceScope.SHARED


def test_a_preference_always_goes_to_its_persons_entry() -> None:
    request = _request(
        kind=MemoryKind.PREFERENCE,
        requested_scope=AudienceScope.SHARED,
        source_kind=SourceKind.FILE,
        leaf="anything",
    )
    for manager in (True, False):
        decision = route_memory_write(request, actor_is_manager=manager)
        assert decision.action is RoutingAction.WRITE
        assert decision.scope is AudienceScope.PERSONAL
        assert decision.owner == "alice"
        assert decision.path == preferences_path("agent-1")


def test_a_one_off_is_scratch_and_never_saved() -> None:
    request = _request(transient=True, requested_scope=AudienceScope.SHARED)
    decision = route_memory_write(request, actor_is_manager=True)
    assert decision.scope is AudienceScope.SCRATCH
    assert decision.path is None and decision.owner is None
    scratch = route_memory_write(
        _request(requested_scope=AudienceScope.SCRATCH), actor_is_manager=True
    )
    assert scratch.scope is AudienceScope.SCRATCH and scratch.path is None


def test_a_personal_or_unscoped_write_stays_with_its_person() -> None:
    for scope in (None, AudienceScope.PERSONAL):
        decision = route_memory_write(_request(requested_scope=scope), actor_is_manager=True)
        assert decision.scope is AudienceScope.PERSONAL
        assert decision.owner == "alice"
        assert decision.path == f"{personal_root('agent-1')}/build/notes"


@pytest.mark.parametrize("leaf", ["../other-agent/x", "a/../../b", "/", "..", "a/\x00b"])
def test_a_leaf_cannot_escape_the_agents_memory(leaf: str) -> None:
    with pytest.raises(OmnigentError) as caught:
        route_memory_write(_request(leaf=leaf), actor_is_manager=True)
    assert caught.value.code is ErrorCode.INVALID_INPUT


def test_the_request_refuses_unknown_fields() -> None:
    with pytest.raises(ValidationError):
        MemoryWriteRequest(agent_id="a", person="p", leaf="x", content="c", owner="mallory")


def test_the_persons_answer_routes_the_pending_save() -> None:
    request = _request(requested_scope=AudienceScope.SHARED, source_kind=SourceKind.DM)
    pending = route_memory_write(request, actor_is_manager=True).pending
    assert pending is not None
    everyone = decide_memory_save(
        pending, SaveChoice.EVERYONE, person="alice", actor_is_manager=True
    )
    assert everyone.scope is AudienceScope.SHARED
    assert everyone.path == f"{SHARED_ROOT}/build/notes"
    mine = decide_memory_save(pending, SaveChoice.MINE, person="alice", actor_is_manager=False)
    assert mine.scope is AudienceScope.PERSONAL and mine.owner == "alice"


@pytest.mark.parametrize("source_kind", [None, SourceKind.DM, SourceKind.PERSONAL_DOC])
def test_a_non_manager_cannot_bypass_manager_gate_via_private_source(
    source_kind: SourceKind | None,
) -> None:
    request = _request(requested_scope=AudienceScope.SHARED, source_kind=source_kind)
    decision = route_memory_write(request, actor_is_manager=False)
    assert decision.action is RoutingAction.ASK
    assert decision.reason is RoutingReason.PRIVATE_SOURCE
    assert decision.pending is not None
    assert decision.pending.needs_manager is True
    with pytest.raises(OmnigentError) as caught:
        decide_memory_save(
            decision.pending, SaveChoice.EVERYONE, person="alice", actor_is_manager=False
        )
    assert caught.value.code is ErrorCode.FORBIDDEN
    # Another person — even a Manager — still cannot read or answer a private-source save.
    with pytest.raises(OmnigentError) as other:
        decide_memory_save(
            decision.pending, SaveChoice.EVERYONE, person="manager", actor_is_manager=True
        )
    assert other.value.code is ErrorCode.NOT_FOUND
    # The person may still keep it personal or discard it.
    mine = decide_memory_save(
        decision.pending, SaveChoice.MINE, person="alice", actor_is_manager=False
    )
    assert mine.scope is AudienceScope.PERSONAL and mine.owner == "alice"


@pytest.mark.parametrize("person", ["bob", None])
def test_no_one_else_can_answer_a_pending_save(person: str | None) -> None:
    request = _request(requested_scope=AudienceScope.SHARED, source_kind=SourceKind.DM)
    pending = route_memory_write(request, actor_is_manager=True).pending
    assert pending is not None
    with pytest.raises(OmnigentError) as caught:
        decide_memory_save(pending, SaveChoice.EVERYONE, person=person, actor_is_manager=False)
    assert caught.value.code is ErrorCode.NOT_FOUND


def test_fake_store_insert_only_and_paging() -> None:
    docs = FakeDocs()
    assert docs.put_doc("p", "k", "a", {"n": 1}, insert_only=True)
    assert not docs.put_doc("p", "k", "a", {"n": 2}, insert_only=True)
    for key in ("b", "c"):
        docs.put_doc("p", "k", key, {})
    first = docs.list_docs("p", "k", limit=2)
    assert [doc.key for doc in first.items] == ["a", "b"]
    rest = docs.list_docs("p", "k", after=first.next_cursor, limit=2)
    assert [doc.key for doc in rest.items] == ["c"] and rest.next_cursor is None
