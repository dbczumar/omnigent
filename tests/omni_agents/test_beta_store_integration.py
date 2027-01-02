"""The learning primitives' journeys against the real SQLite Factory beta store.

No store doubles: every read and write goes through ``SqlAlchemyBetaFactoryStore``,
its key formats, caps, time to live and rate limits, and survives reopening the
database.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from typing import Any

import pytest
import sqlalchemy as sa

from omnigent.db.beta_factory_models import SqlBetaFactoryDoc
from omnigent.db.db_models import workspace_scope
from omnigent.db.utils import get_or_create_engine
from omnigent.errors import ErrorCode, OmnigentError
from omnigent.factory.beta.kinds import DOC_KINDS
from omnigent.factory.beta.store import (
    BetaCapError,
    BetaRateLimitError,
    BetaStoreError,
    SqlAlchemyBetaFactoryStore,
    day_of,
)
from omnigent.omni_agents import skills as skills_module
from omnigent.omni_agents import standing_approvals as approvals
from omnigent.omni_agents.auditor import (
    AuditActionRecord,
    AuditActionStatus,
    AuditDocKind,
    AuditEditRefusedError,
    DocAuditActionStore,
    compute_edit_fingerprint,
)
from omnigent.omni_agents.auditor_routes import may_undo, visible_to
from omnigent.omni_agents.beta_audit_backend import (
    FactoryBetaAuditBackend,
    build_beta_audit_store,
    build_beta_doc_store,
)
from omnigent.omni_agents.learning_triggers import LearningLayer
from omnigent.omni_agents.learning_wiring import FactoryBetaDocStore
from omnigent.omni_agents.skills import (
    NOT_AN_EDITOR_SKILL,
    NOT_YOURS_SKILL,
    SkillChange,
    ask_person,
    decide_save,
    delete_skill,
    find_matching_skill,
    read_save,
    read_skill,
    read_skills,
    refinement_target,
    write_skill,
)
from omnigent.omni_agents.standing_approvals import (
    Harness,
    RuleType,
    WorkerTask,
    get_rule,
    list_rules,
    revoke_rule,
    rules_for_session,
    save_rule,
)
from omnigent.server.auth import LEVEL_EDIT, LEVEL_MANAGE, LEVEL_READ

ALICE, BOB = "alice@example.com", "bob@example.com"


class SteppedClock:
    """A settable clock; tests step it to refill the store's per-pod write tokens."""

    def __init__(self) -> None:
        self.now = 1_800_000_000.0

    def __call__(self) -> float:
        return self.now

    def tick(self, seconds: float = 1.0) -> None:
        self.now += seconds


@pytest.fixture(autouse=True)
def _workspace() -> Iterator[None]:
    with workspace_scope(0):
        yield


@pytest.fixture
def clock() -> SteppedClock:
    return SteppedClock()


@pytest.fixture
def closed() -> set[str]:
    return set()


def _open(db_uri: str, clock: SteppedClock, closed: set[str]) -> SqlAlchemyBetaFactoryStore:
    return SqlAlchemyBetaFactoryStore(
        db_uri, gate=lambda project: project not in closed, clock=clock
    )


@pytest.fixture
def beta(
    db_uri: str, clock: SteppedClock, closed: set[str]
) -> Iterator[SqlAlchemyBetaFactoryStore]:
    store = _open(db_uri, clock, closed)
    yield store
    store.close()


@pytest.fixture
def docs(beta: SqlAlchemyBetaFactoryStore, clock: SteppedClock) -> FactoryBetaDocStore:
    return build_beta_doc_store(beta, clock=lambda: int(clock()))


@pytest.fixture
def audit(beta: SqlAlchemyBetaFactoryStore, clock: SteppedClock) -> DocAuditActionStore:
    return build_beta_audit_store(beta, clock=clock)


@pytest.fixture
def agent() -> str:
    return uuid.uuid4().hex


def _change(name: str, text: str = "Do the steps.") -> SkillChange:
    return SkillChange(name, description=f"How to {name}", instructions=text)


# ── agent_skill (150) and agent_skill_save (151) ───────────────────────────


def test_skills_write_read_delete_and_persist_across_reopen(
    beta: SqlAlchemyBetaFactoryStore,
    docs: FactoryBetaDocStore,
    agent: str,
    clock: SteppedClock,
    closed: set[str],
    db_uri: str,
) -> None:
    saved, created = write_skill(docs, agent, _change("kpi-triage"), by=ALICE)
    assert created and saved.updated_by == ALICE
    assert "Do the steps." in saved.instructions
    # A second write edits in place under the row lock and keeps other fields.
    edited, created = write_skill(
        docs, agent, SkillChange("kpi-triage", files={"notes.md": "n"}), by=BOB
    )
    assert not created and edited.files["notes.md"] == "n"
    assert edited.description == "How to kpi-triage" and edited.updated_by == BOB
    write_skill(docs, agent, _change("deploy-checklist"), by=ALICE)

    # The stored key is the skill's hashed name, which the kind's key format accepts.
    stored = beta.list_docs(agent, skills_module.SKILL_KIND).items
    assert {doc.key for doc in stored} == {
        skills_module._key("kpi-triage"),
        skills_module._key("deploy-checklist"),
    }
    assert all(doc.expires_day is None for doc in stored)
    with pytest.raises(BetaStoreError):
        beta.put_doc(agent, skills_module.SKILL_KIND, "Not A Key!", {"v": 1})

    reopened = build_beta_doc_store(_open(db_uri, clock, closed))
    assert [skill.name for skill in read_skills(reopened, agent)] == [
        "deploy-checklist",
        "kpi-triage",
    ]
    assert read_skill(reopened, agent, "kpi-triage") == edited

    assert delete_skill(docs, agent, "kpi-triage") is True
    assert delete_skill(docs, agent, "kpi-triage") is False
    assert [skill.name for skill in read_skills(reopened, agent)] == ["deploy-checklist"]
    # Another agent sees none of them.
    assert read_skills(docs, uuid.uuid4().hex) == []


def test_skill_cap_is_the_real_store_cap(
    docs: FactoryBetaDocStore, agent: str, clock: SteppedClock
) -> None:
    cap = DOC_KINDS[skills_module.SKILL_KIND].cap
    assert cap == skills_module.SKILLS_MAX == 100
    for n in range(cap):
        clock.tick()
        write_skill(docs, agent, _change(f"skill-{n}"), by=ALICE)
    clock.tick()
    with pytest.raises(OmnigentError) as refused:
        write_skill(docs, agent, _change("one-too-many"), by=ALICE)
    assert isinstance(refused.value.__cause__, BetaCapError)
    assert len(read_skills(docs, agent)) == cap


def test_held_saves_expire_in_seven_days_and_need_the_right_person(
    beta: SqlAlchemyBetaFactoryStore, docs: FactoryBetaDocStore, agent: str, clock: SteppedClock
) -> None:
    pending = ask_person(docs, agent, _change("release-notes"), person=ALICE, session_id="s1")
    held = beta.get_doc(agent, skills_module.SAVE_KIND, pending.id)
    assert held is not None and held.expires_day == day_of(clock()) + 7
    assert read_skill(docs, agent, "release-notes") is None
    assert read_save(docs, agent, pending.id) == pending
    # Someone else's answer, and a reader's "everyone", change nothing.
    with pytest.raises(OmnigentError) as other:
        decide_save(docs, agent, pending.id, person=BOB, choice="everyone", level=LEVEL_MANAGE)
    assert other.value.code == ErrorCode.NOT_FOUND
    with pytest.raises(OmnigentError, match=NOT_AN_EDITOR_SKILL):
        decide_save(docs, agent, pending.id, person=ALICE, choice="everyone", level=LEVEL_READ)

    status, skill = decide_save(
        docs, agent, pending.id, person=ALICE, choice="everyone", level=LEVEL_EDIT
    )
    assert status == "saved" and skill is not None and skill.updated_by == ALICE
    answered = read_save(docs, agent, pending.id)
    assert answered is not None and answered.answered == "saved"
    with pytest.raises(OmnigentError):
        decide_save(docs, agent, pending.id, person=ALICE, choice="discard", level=LEVEL_EDIT)

    # A discard leaves the skill as it is.
    again = ask_person(
        docs, agent, _change("release-notes", "Other."), person=ALICE, session_id="s2"
    )
    assert decide_save(
        docs, agent, again.id, person=ALICE, choice="discard", level=LEVEL_EDIT
    ) == ("discarded", None)
    assert read_skill(docs, agent, "release-notes") == skill


def test_editor_cant_replace_a_managers_skill_but_a_manager_can(
    docs: FactoryBetaDocStore, agent: str
) -> None:
    manager, editor = "manager@example.com", "editor@example.com"
    first = ask_person(docs, agent, _change("on-call"), person=manager, session_id="s1")
    decide_save(docs, agent, first.id, person=manager, choice="everyone", level=LEVEL_MANAGE)

    rewrite = ask_person(
        docs, agent, _change("on-call", "Editor's version."), person=editor, session_id="s2"
    )
    with pytest.raises(OmnigentError, match=NOT_YOURS_SKILL):
        decide_save(docs, agent, rewrite.id, person=editor, choice="everyone", level=LEVEL_EDIT)
    kept = read_skill(docs, agent, "on-call")
    assert kept is not None and kept.updated_by == manager
    # Refused, not answered: the editor may still discard it.
    assert read_save(docs, agent, rewrite.id).answered is None

    deletion = ask_person(
        docs, agent, SkillChange("on-call"), person=editor, session_id="s3", delete=True
    )
    with pytest.raises(OmnigentError, match=NOT_YOURS_SKILL):
        decide_save(docs, agent, deletion.id, person=editor, choice="everyone", level=LEVEL_EDIT)

    takeover = ask_person(
        docs, agent, _change("on-call", "Manager 2."), person="lead@example.com", session_id="s4"
    )
    status, replaced = decide_save(
        docs, agent, takeover.id, person="lead@example.com", choice="everyone", level=LEVEL_MANAGE
    )
    assert status == "saved" and replaced is not None and "Manager 2." in replaced.instructions


def test_refinement_matches_only_the_exact_skill_name(
    docs: FactoryBetaDocStore, agent: str
) -> None:
    write_skill(docs, agent, _change("deploy-checklist"), by=ALICE)
    write_skill(docs, agent, _change("deploy-rollback"), by=ALICE)
    stored = read_skills(docs, agent)
    assert find_matching_skill(stored, "Deploy Checklist").name == "deploy-checklist"
    assert find_matching_skill(stored, "deploy") is None

    # A change whose name only shares a word creates a new skill; the exact name refines.
    target, exists = refinement_target(docs, agent, _change("deploy"))
    assert (target.name, exists) == ("deploy", False)
    target, exists = refinement_target(docs, agent, SkillChange("deploy-checklist", "More."))
    assert (target.name, exists) == ("deploy-checklist", True)
    target, exists = refinement_target(
        docs, agent, SkillChange("deploy-notes", instructions="More."), "deploy-rollback"
    )
    assert (target.name, exists) == ("deploy-rollback", True)
    with pytest.raises(OmnigentError) as missing:
        refinement_target(docs, agent, SkillChange("x"), "deploy-plan")
    assert missing.value.code == ErrorCode.NOT_FOUND


# ── standing_approval (160) ────────────────────────────────────────────────


def _rules() -> list[tuple[str, dict[str, Any]]]:
    return [
        (Harness.CLAUDE.value, {"type": RuleType.COMMAND.value, "command": "make test"}),
        (Harness.CLAUDE.value, {"type": RuleType.COMMAND_PREFIX.value, "command": ["git", "log"]}),
        (Harness.CODEX.value, {"type": RuleType.COMMAND_PREFIX.value, "command": ["ls"]}),
        (Harness.CLAUDE.value, {"type": RuleType.TOOL.value, "tool": "mcp__docs__search"}),
    ]


def test_standing_approvals_are_per_person_range_scans(
    beta: SqlAlchemyBetaFactoryStore,
    docs: FactoryBetaDocStore,
    agent: str,
    clock: SteppedClock,
    closed: set[str],
    db_uri: str,
) -> None:
    alice = [save_rule(docs, agent, ALICE, h, r, session_id="s-a") for h, r in _rules()]
    bob = [save_rule(docs, agent, BOB, h, r) for h, r in _rules()[:2]]
    # Saving a rule again returns the one already saved.
    assert save_rule(docs, agent, ALICE, *_rules()[0]) == alice[0]

    stored = beta.list_docs(agent, approvals.KIND, limit=100).items
    assert len(stored) == 6 and all(doc.expires_day is None for doc in stored)
    alice_prefix = f"{approvals._hash(ALICE)}:"
    assert {doc.key for doc in stored if doc.key.startswith(alice_prefix)} == {
        approvals._key_for_id(rule.id) for rule in alice
    }
    with pytest.raises(BetaStoreError):
        beta.put_doc(agent, approvals.KIND, "sa_not_a_key", {"v": 1})

    assert {r.id for r in list_rules(docs, agent, ALICE)} == {r.id for r in alice}
    assert {r.id for r in list_rules(docs, agent, BOB)} == {r.id for r in bob}
    assert len(list_rules(docs, agent)) == 6
    assert {r.rule["type"] for r in list_rules(docs, agent, ALICE)} == {
        RuleType.COMMAND.value,
        RuleType.COMMAND_PREFIX.value,
        RuleType.TOOL.value,
    }
    # The same rule saved by two people is two documents; each sees only their own.
    assert alice[0].rule == bob[0].rule and alice[0].id != bob[0].id
    assert list_rules(docs, agent, "carol@example.com") == []
    assert list_rules(docs, uuid.uuid4().hex, ALICE) == []

    session = rules_for_session(docs, WorkerTask(agent_id=agent, person=BOB))
    assert {r.owner for r in session} == {BOB} and len(session) == 2
    assert rules_for_session(docs, None) == []

    reopened = build_beta_doc_store(_open(db_uri, clock, closed))
    assert get_rule(reopened, agent, alice[3].id) == alice[3]
    assert get_rule(reopened, agent, "sa_" + "z" * 64) is None

    assert revoke_rule(docs, agent, bob[0].id) is True
    assert revoke_rule(docs, agent, bob[0].id) is False
    assert get_rule(docs, agent, bob[0].id) is None
    assert [r.id for r in list_rules(reopened, agent, BOB)] == [bob[1].id]
    assert len(list_rules(reopened, agent, ALICE)) == 4


# ── audit_action (161) and audit_do_not_redo (162) ─────────────────────────


def _record(audit: DocAuditActionStore, agent: str, after: str, **extra: Any) -> AuditActionRecord:
    layer = extra.pop("layer", LearningLayer.SKILL)
    target = extra.pop("target_id", "kpi-triage")
    return audit.record_action(
        agent,
        layer=layer,
        target_id=target,
        summary="Tighten step 2",
        before_snapshot="before",
        after_snapshot=after,
        edit_fingerprint=compute_edit_fingerprint(layer, target, after),
        **extra,
    )


def test_actions_are_kept_ninety_days_and_list_newest_first(
    beta: SqlAlchemyBetaFactoryStore,
    audit: DocAuditActionStore,
    agent: str,
    clock: SteppedClock,
    closed: set[str],
    db_uri: str,
) -> None:
    recorded = []
    for n in range(5):
        clock.tick()
        recorded.append(_record(audit, agent, f"after {n}"))
    assert all(len(r.edit_fingerprint) == 64 for r in recorded)

    doc = beta.get_doc(agent, AuditDocKind.ACTION, recorded[0].id)
    assert doc is not None and doc.expires_day == day_of(clock()) + 90
    assert doc.payload["v"] == 1
    assert beta.list_docs(agent, AuditDocKind.DO_NOT_REDO).items == []

    assert [r.id for r in audit.list_actions(agent)] == [r.id for r in reversed(recorded)]
    assert [r.id for r in audit.list_actions(agent, limit=2)] == [
        recorded[4].id,
        recorded[3].id,
    ]
    reopened = build_beta_audit_store(_open(db_uri, clock, closed), clock=clock)
    assert reopened.get_action(agent, recorded[2].id) == recorded[2]
    assert reopened.get_action(agent, "not-an-id") is None
    assert reopened.list_actions(uuid.uuid4().hex) == []


def test_list_walks_past_one_store_page(
    beta: SqlAlchemyBetaFactoryStore, agent: str, clock: SteppedClock
) -> None:
    backend = FactoryBetaAuditBackend(beta)
    keys = [f"{n:032x}" for n in range(230)]
    for key in keys:
        clock.tick()
        backend.put(agent, AuditDocKind.ACTION, key, {"v": 1, "key": key})
    newest = backend.list(agent, AuditDocKind.ACTION, limit=5)
    assert [doc["key"] for doc in newest] == keys[::-1][:5]
    assert len(backend.list(agent, AuditDocKind.ACTION, limit=500)) == 230
    assert backend.list(agent, AuditDocKind.ACTION, limit=0) == []


def test_verify_keeps_an_improvement_and_reverts_a_regression(
    audit: DocAuditActionStore, agent: str, clock: SteppedClock
) -> None:
    kept, regressed = _record(audit, agent, "kept"), _record(audit, agent, "regressed")
    reverted: list[str] = []

    clock.tick(60)
    verified = audit.verify_action(
        agent, kept.id, improved=True, revert_fn=lambda r: reverted.append(r.id), evidence="ok"
    )
    assert verified.status is AuditActionStatus.VERIFIED and verified.verified_at == clock()
    auto = audit.verify_action(
        agent,
        regressed.id,
        improved=False,
        revert_fn=lambda r: reverted.append(r.id),
        evidence="worse",
    )
    assert auto.status is AuditActionStatus.REVERTED and auto.reverted_at == clock()
    assert reverted == [regressed.id]
    # Both outcomes are what the real store now holds.
    assert audit.get_action(agent, kept.id) == verified
    assert audit.get_action(agent, regressed.id) == auto
    with pytest.raises(OmnigentError) as twice:
        audit.verify_action(agent, kept.id, improved=False, revert_fn=print, evidence="x")
    assert twice.value.code == ErrorCode.CONFLICT

    # A revert that fails puts the record back as it was, so it can be judged again.
    pending = _record(audit, agent, "pending")

    def broken(_record: AuditActionRecord) -> None:
        raise RuntimeError("revert failed")

    with pytest.raises(RuntimeError):
        audit.verify_action(agent, pending.id, improved=False, revert_fn=broken, evidence="x")
    assert audit.get_action(agent, pending.id) == pending


def test_undo_blocks_the_edit_forever_and_is_idempotent(
    beta: SqlAlchemyBetaFactoryStore,
    audit: DocAuditActionStore,
    agent: str,
    clock: SteppedClock,
    closed: set[str],
    db_uri: str,
) -> None:
    record = _record(audit, agent, "undo me")
    reverted: list[str] = []
    undone = audit.undo_action(
        agent, record.id, actor_user_id=ALICE, revert_fn=lambda r: reverted.append(r.id)
    )
    assert undone.status is AuditActionStatus.UNDONE and undone.do_not_redo
    assert undone.undone_by == ALICE and reverted == [record.id]

    block_key = record.edit_fingerprint
    block = beta.get_doc(agent, AuditDocKind.DO_NOT_REDO, block_key)
    assert block is not None and block.expires_day is None
    assert block.payload == {"v": 1, "action_id": record.id, "by": ALICE}
    # The block lives only under its own kind.
    assert [doc.key for doc in beta.list_docs(agent, AuditDocKind.ACTION).items] == [record.id]
    backend = FactoryBetaAuditBackend(beta)
    assert backend.get(agent, AuditDocKind.DO_NOT_REDO, block_key) is not None

    again = audit.undo_action(agent, record.id, actor_user_id=BOB, revert_fn=reverted.append)
    assert again == undone and reverted == [record.id]

    # Long after the history's 90 days, a reopened store still refuses the same edit.
    clock.tick(400 * 86_400)
    reopened = build_beta_audit_store(_open(db_uri, clock, closed), clock=clock)
    with pytest.raises(AuditEditRefusedError) as refused:
        _record(reopened, agent, "undo me")
    assert refused.value.fingerprint == record.edit_fingerprint
    assert _record(reopened, agent, "a different edit").status is AuditActionStatus.APPLIED

    # Undoing an edit its verification already reverted doesn't revert it twice.
    regressed = _record(reopened, agent, "regressed")
    reopened.verify_action(agent, regressed.id, improved=False, revert_fn=print, evidence="x")
    late = reopened.undo_action(
        agent, regressed.id, actor_user_id=ALICE, revert_fn=reverted.append
    )
    assert late.status is AuditActionStatus.UNDONE and reverted == [record.id]
    assert beta.get_doc(agent, AuditDocKind.DO_NOT_REDO, regressed.edit_fingerprint)


def test_only_the_owner_sees_or_undoes_a_personal_preferences_edit(
    audit: DocAuditActionStore, agent: str
) -> None:
    with pytest.raises(ValueError, match="owner"):
        _record(audit, agent, "terse", layer=LearningLayer.PERSONAL_PREFERENCES)
    personal = _record(
        audit,
        agent,
        "terse",
        layer=LearningLayer.PERSONAL_PREFERENCES,
        target_id="preferences",
        owner=ALICE,
    )
    stored = audit.get_action(agent, personal.id)
    assert stored is not None and stored.owner == ALICE
    assert visible_to(stored, ALICE) and not visible_to(stored, BOB)

    def authorize_for(caller: str, level: int) -> Any:
        def authorize(record: AuditActionRecord) -> None:
            if not may_undo(record, caller, level):
                raise OmnigentError("refused", code=ErrorCode.FORBIDDEN)

        return authorize

    reverted: list[str] = []
    # Not even a Manager may undo someone else's Preferences edit.
    with pytest.raises(OmnigentError) as refused:
        audit.undo_action(
            agent,
            personal.id,
            actor_user_id=BOB,
            revert_fn=reverted.append,
            authorize=authorize_for(BOB, LEVEL_MANAGE),
        )
    assert refused.value.code == ErrorCode.FORBIDDEN
    assert audit.get_action(agent, personal.id) == personal and reverted == []
    assert not audit._blocked(agent, personal.edit_fingerprint)

    undone = audit.undo_action(
        agent,
        personal.id,
        actor_user_id=ALICE,
        revert_fn=lambda r: reverted.append(r.id),
        authorize=authorize_for(ALICE, LEVEL_READ),
    )
    assert undone.status is AuditActionStatus.UNDONE and reverted == [personal.id]


def test_audit_keys_are_checked_by_the_real_store(
    beta: SqlAlchemyBetaFactoryStore, agent: str
) -> None:
    backend = FactoryBetaAuditBackend(beta)
    history, blocks = AuditDocKind.ACTION, AuditDocKind.DO_NOT_REDO
    with pytest.raises(BetaStoreError):
        backend.put(agent, history, "short", {"v": 1})
    with pytest.raises(BetaStoreError):
        backend.get(agent, blocks, "fp-error-triage-step2")
    # Keys are bare ids; the old prefixed forms are no longer valid keys.
    with pytest.raises(BetaStoreError):
        backend.put(agent, history, f"action:{'a' * 32}", {"v": 1})
    with pytest.raises(BetaStoreError):
        backend.put(agent, blocks, f"blocked:{'b' * 64}", {"v": 1})
    with pytest.raises(BetaStoreError):
        backend.put(agent, history, "a" * 32, {"unversioned": True})
    key = "b" * 64
    backend.put(agent, blocks, key, {"v": 1})
    assert backend.delete(agent, blocks, key) is True
    assert backend.delete(agent, blocks, key) is False
    assert backend.get(agent, blocks, key) is None


def test_audit_documents_are_stored_under_their_bare_ids(
    audit: DocAuditActionStore, agent: str, db_uri: str
) -> None:
    record = _record(audit, agent, "stored bare")
    audit.undo_action(agent, record.id, actor_user_id=ALICE, revert_fn=lambda _r: None)
    docs = SqlBetaFactoryDoc
    codes = [DOC_KINDS[AuditDocKind.ACTION].code, DOC_KINDS[AuditDocKind.DO_NOT_REDO].code]
    with get_or_create_engine(db_uri).connect() as connection:
        stored = connection.execute(
            sa.select(docs.kind, docs.doc_key).where(
                docs.project_id == agent, docs.kind.in_(codes)
            )
        ).all()
    assert sorted((kind, bytes(key)) for kind, key in stored) == [
        (DOC_KINDS[AuditDocKind.ACTION].code, record.id.encode()),
        (DOC_KINDS[AuditDocKind.DO_NOT_REDO].code, record.edit_fingerprint.encode()),
    ]
    assert audit.get_action(agent, record.id).status is AuditActionStatus.UNDONE
    with pytest.raises(AuditEditRefusedError):
        _record(audit, agent, "stored bare")


def test_a_closed_gate_refuses_audit_writes_instead_of_dropping_them(
    audit: DocAuditActionStore, agent: str, closed: set[str]
) -> None:
    record = _record(audit, agent, "gated")
    closed.add(agent)
    with pytest.raises(OmnigentError) as off:
        _record(audit, agent, "new while off")
    assert off.value.code == ErrorCode.STORAGE_UNAVAILABLE
    reverted: list[str] = []
    # Reads are empty while gated off, so there is nothing to undo; nothing reverts.
    with pytest.raises(OmnigentError) as missing:
        audit.undo_action(agent, record.id, actor_user_id=ALICE, revert_fn=reverted.append)
    assert missing.value.code == ErrorCode.NOT_FOUND and reverted == []
    closed.clear()
    assert audit.get_action(agent, record.id) == record


# ── update_doc quota ───────────────────────────────────────────────────────


def test_update_doc_spends_write_tokens_unless_told_not_to(
    docs: FactoryBetaDocStore, agent: str, clock: SteppedClock
) -> None:
    kind, key = approvals.KIND, f"{'a' * 32}:{'b' * 32}"
    assert docs.put_doc(agent, kind, key, {"v": 1, "n": 0}) is True
    assert docs.update_doc(agent, kind, "c" * 32 + ":" + "d" * 32, lambda p: p) is False
    assert docs.update_doc(agent, kind, key, lambda p: None) is False

    burst = DOC_KINDS[kind].burst
    # The put and the two refused updates above already spent three tokens.
    for n in range(burst - 3):
        result = docs.update_doc(agent, kind, key, lambda p, n=n: {**p, "n": n + 1})
        assert result is True and isinstance(result, bool)
    with pytest.raises(BetaRateLimitError):
        docs.update_doc(agent, kind, key, lambda p: {**p, "n": -1})
    assert docs.update_doc(agent, kind, key, lambda p: {**p, "n": 99}, take_quota=False) is True
    assert docs.get_doc(agent, kind, key).payload["n"] == 99
    clock.tick(5)
    assert docs.update_doc(agent, kind, key, lambda p: {**p, "n": 100}) is True
