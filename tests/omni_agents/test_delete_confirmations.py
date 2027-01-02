"""Non-blocking delete confirmations for ``sys_goal_delete`` and ``sys_skill_delete``."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from omnigent.db.db_models import DEFAULT_WORKSPACE_ID, workspace_scope
from omnigent.errors import ErrorCode, OmnigentError
from omnigent.omni_agents.delete_confirmation_routes import create_delete_confirmation_router
from omnigent.omni_agents.delete_confirmations import (
    CONFIRMATION_CARD_TYPE,
    PENDING_USER_CONFIRMATION,
    DeleteConfirmations,
    DeleteDecision,
    DeleteOutcome,
    DeleteTarget,
    DocSkillDeletes,
    StoreGoalDeletes,
)
from omnigent.omni_agents.goals import GoalStore
from omnigent.omni_agents.models import NeedsYouItemKind
from omnigent.omni_agents.routes import create_omni_agents_router
from omnigent.omni_agents.skill_tools import (
    DELETE_TOOL,
    WRITE_TOOL,
    OmniSkillTools,
    SkillSessionContext,
    SkillWriteMode,
)
from omnigent.omni_agents.skills import (
    SAVE_KIND,
    add_held_delete_listener,
    decide_save,
    read_save,
    read_skill,
)
from omnigent.omni_agents.store import SqlAlchemyOmniOrchestrationStore
from omnigent.omni_agents.work_tools import OmniWorkTools
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from omnigent.server.auth import LEVEL_MANAGE
from omnigent.util.uuid import nonsecret_uuid4_hex
from tests.omni_agents.test_memory_isolation import FakeDocs
from tests.omni_agents.test_work_tools import ALICE, BOB, _build_stores, _conversation

SKILL = {"name": "review-migrations", "description": "Check a migration", "instructions": "1"}


@pytest.fixture(autouse=True)
def _workspace() -> Iterator[None]:
    with workspace_scope(DEFAULT_WORKSPACE_ID):
        yield


class _HeaderAuth:
    def get_user_id(self, request: Any) -> str | None:
        return request.headers.get("X-Forwarded-Email")


class _Contexts:
    def __init__(self, context: SkillSessionContext) -> None:
        self.context = context

    def skill_context(self, conversation: object) -> SkillSessionContext:
        del conversation
        return self.context


def _output(result: dict[str, Any]) -> dict[str, Any]:
    assert result["isError"] is False, result
    return json.loads(result["result"]["output"])


class _GoalWorld:
    def __init__(self, tmp_path: Path) -> None:
        goal_store, orch_store, state_machine = _build_stores(tmp_path)
        self.goals: GoalStore = goal_store
        self.store: SqlAlchemyOmniOrchestrationStore = orch_store
        self.state_machine = state_machine
        self.tools = OmniWorkTools(
            goal_store=goal_store,
            orchestration_store=orch_store,
            state_machine=state_machine,
            session_owner=lambda _c: ALICE,
        )
        self.agent_id = nonsecret_uuid4_hex()
        self.conversation = _conversation(project_id=self.agent_id)
        self.confirmations = DeleteConfirmations(
            orch_store, goals=StoreGoalDeletes(goal_store, None)
        )

    def call(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        return _output(asyncio.run(self.tools.call(self.conversation, name, arguments)))

    def goal(self, title: str = "Ship the launch") -> str:
        return self.call("sys_goal_create", {"title": title})["goal"]["id"]

    def app(self) -> TestClient:
        app = FastAPI()

        @app.exception_handler(OmnigentError)
        async def _error(_request: Request, exc: OmnigentError) -> JSONResponse:
            return JSONResponse({"message": exc.message}, status_code=exc.http_status)

        auth: Any = _HeaderAuth()
        app.include_router(
            create_omni_agents_router(
                store=self.store, state_machine=self.state_machine, auth_provider=auth
            ),
            prefix="/v1",
        )
        app.include_router(
            create_delete_confirmation_router(auth, lambda: self.confirmations), prefix="/v1"
        )
        return TestClient(app)


def test_goal_delete_returns_at_once_and_deletes_nothing(tmp_path: Path) -> None:
    world = _GoalWorld(tmp_path)
    goal_id = world.goal()

    asked = world.call("sys_goal_delete", {"goal_id": goal_id})

    assert asked["status"] == PENDING_USER_CONFIRMATION
    assert asked["blocking"] is False and asked["deleted"] is False
    assert asked["target"] == DeleteTarget.GOAL and asked["target_id"] == goal_id
    assert asked["card"] == {
        "type": CONFIRMATION_CARD_TYPE,
        "confirmation": asked["confirmation_id"],
        "target": "goal",
        "name": "Ship the launch",
    }
    assert world.goals.get_goal(goal_id) is not None
    # The rest of the turn goes on: the next tool call works right away.
    assert world.call("sys_goal_list", {})["goals"][0]["id"] == goal_id

    feed = world.store.list_needs_you_feed(ALICE)
    [item] = feed.items
    assert item.id == asked["confirmation_id"]
    assert item.item_kind is NeedsYouItemKind.DELETE_CONFIRMATION
    assert item.session_id == world.conversation.id and item.agent_id == world.agent_id


def test_asking_twice_reuses_the_open_confirmation(tmp_path: Path) -> None:
    world = _GoalWorld(tmp_path)
    goal_id = world.goal()
    first = world.call("sys_goal_delete", {"goal_id": goal_id})
    second = world.call("sys_goal_delete", {"goal_id": goal_id})
    assert first["confirmation_id"] == second["confirmation_id"]
    assert len(world.store.list_needs_you_feed(ALICE).items) == 1


def test_approve_deletes_the_goal_and_deny_keeps_it(tmp_path: Path) -> None:
    world = _GoalWorld(tmp_path)
    kept_id, doomed_id = world.goal("Keep"), world.goal("Drop")
    kept = world.call("sys_goal_delete", {"goal_id": kept_id})["confirmation_id"]
    doomed = world.call("sys_goal_delete", {"goal_id": doomed_id})["confirmation_id"]

    denied = world.confirmations.decide(ALICE, ALICE, kept, DeleteDecision.DENY)
    approved = world.confirmations.decide(ALICE, ALICE, doomed, DeleteDecision.APPROVE)

    assert denied.outcome is DeleteOutcome.KEPT
    assert approved.outcome is DeleteOutcome.DELETED
    assert world.goals.get_goal(kept_id) is not None
    assert world.goals.get_goal(doomed_id) is None
    assert world.confirmations.list_open(ALICE) == []
    # A settled confirmation doesn't change on a second answer.
    again = world.confirmations.decide(ALICE, ALICE, kept, DeleteDecision.APPROVE)
    assert again.outcome is DeleteOutcome.KEPT and world.goals.get_goal(kept_id) is not None


def test_a_goal_deleted_elsewhere_withdraws_its_confirmation(tmp_path: Path) -> None:
    world = _GoalWorld(tmp_path)
    goal_id = world.goal()
    asked = world.call("sys_goal_delete", {"goal_id": goal_id})
    world.goals.delete_goal(goal_id)

    assert world.confirmations.list_open(ALICE) == []
    settled = world.confirmations.get(ALICE, asked["confirmation_id"])
    assert settled.outcome is DeleteOutcome.WITHDRAWN


def test_routes_answer_only_in_person_and_only_the_owner(tmp_path: Path) -> None:
    world = _GoalWorld(tmp_path)
    goal_id = world.goal()
    confirmation_id = world.call("sys_goal_delete", {"goal_id": goal_id})["confirmation_id"]
    client = world.app()
    alice = {"X-Forwarded-Email": ALICE}
    path = f"/v1/delete-confirmations/{confirmation_id}"

    listed = client.get("/v1/delete-confirmations", headers=alice)
    assert listed.status_code == 200
    assert [c["id"] for c in listed.json()["data"]] == [confirmation_id]

    # An agent can't approve its own deletion, and nobody else sees it.
    from_agent = client.post(
        path, json={"decision": "approve"}, headers=alice | {ORCHESTRATION_SOURCE_HEADER: "x"}
    )
    assert from_agent.status_code == 403
    other = client.post(path, json={"decision": "approve"}, headers={"X-Forwarded-Email": BOB})
    assert other.status_code == 404
    assert client.get(path, headers={"X-Forwarded-Email": BOB}).status_code == 404
    # The generic Needs you answer would settle it without deleting or keeping anything.
    generic = client.post(
        f"/v1/needs-you/{confirmation_id}/answer", json={"text": "yes"}, headers=alice
    )
    assert generic.status_code == 409
    assert world.goals.get_goal(goal_id) is not None

    approved = client.post(path, json={"decision": "approve"}, headers=alice)
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "deleted"
    assert world.goals.get_goal(goal_id) is None
    assert client.get("/v1/delete-confirmations", headers=alice).json()["data"] == []


# ── Skills ──────────────────────────────────────────────────────────────────


class _SkillWorld:
    def __init__(self, tmp_path: Path) -> None:
        _goals, orch_store, _machine = _build_stores(tmp_path)
        self.store = orch_store
        self.docs = FakeDocs()
        self.agent_id = nonsecret_uuid4_hex()
        context = SkillSessionContext(
            self.agent_id, SkillWriteMode.PERSON_CHAT, ALICE, LEVEL_MANAGE
        )
        self.tools = OmniSkillTools(
            _Contexts(context), self.docs, confirmations=lambda: orch_store
        )
        self.session = _conversation(project_id=self.agent_id)
        self.confirmations = DeleteConfirmations(
            orch_store, skills=DocSkillDeletes(self.docs, lambda _a, _u: LEVEL_MANAGE)
        )

    def call(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        return _output(asyncio.run(self.tools.call(self.session, name, arguments, None)))


@pytest.fixture
def skills(tmp_path: Path) -> Iterator[_SkillWorld]:
    world = _SkillWorld(tmp_path)
    remove = add_held_delete_listener(world.confirmations.settle_skill_save)
    try:
        yield world
    finally:
        remove()


def test_skill_delete_returns_at_once_and_lists_under_needs_you(skills: _SkillWorld) -> None:
    skills.call(WRITE_TOOL, SKILL)
    asked = skills.call(DELETE_TOOL, {"name": SKILL["name"]})

    assert asked["status"] == PENDING_USER_CONFIRMATION
    assert asked["blocking"] is False and asked["deleted"] is False
    assert asked["confirmation_id"] == asked["save"]
    assert read_skill(skills.docs, skills.agent_id, SKILL["name"]) is not None
    [pending] = skills.confirmations.list_open(ALICE)
    assert pending.id == asked["save"] and pending.target is DeleteTarget.SKILL
    assert pending.name == SKILL["name"] and pending.session_id == skills.session.id


def test_approving_from_needs_you_deletes_the_skill(skills: _SkillWorld) -> None:
    skills.call(WRITE_TOOL, SKILL)
    asked = skills.call(DELETE_TOOL, {"name": SKILL["name"]})

    decided = skills.confirmations.decide(
        ALICE, ALICE, asked["confirmation_id"], DeleteDecision.APPROVE
    )

    assert decided.outcome is DeleteOutcome.DELETED
    assert read_skill(skills.docs, skills.agent_id, SKILL["name"]) is None
    save = read_save(skills.docs, skills.agent_id, asked["save"])
    assert save is not None and save.answered == "deleted"


def test_answering_the_chat_card_settles_needs_you(skills: _SkillWorld) -> None:
    skills.call(WRITE_TOOL, SKILL)
    asked = skills.call(DELETE_TOOL, {"name": SKILL["name"]})

    status, _ = decide_save(
        skills.docs, skills.agent_id, asked["save"], person=ALICE, choice="discard", level=None
    )

    assert status == "discarded"
    assert skills.confirmations.list_open(ALICE) == []
    settled = skills.confirmations.get(ALICE, asked["confirmation_id"])
    assert settled.outcome is DeleteOutcome.KEPT
    assert read_skill(skills.docs, skills.agent_id, SKILL["name"]) is not None


def test_undoing_the_saved_skill_withdraws_its_pending_deletion(skills: _SkillWorld) -> None:
    saved = skills.call(WRITE_TOOL, SKILL)
    asked = skills.call(DELETE_TOOL, {"name": SKILL["name"]})

    status, _ = decide_save(
        skills.docs,
        skills.agent_id,
        saved["save"],
        person=ALICE,
        choice="undo",
        level=LEVEL_MANAGE,
    )

    assert status == "undone"
    assert skills.confirmations.list_open(ALICE) == []
    settled = skills.confirmations.get(ALICE, asked["confirmation_id"])
    assert settled.outcome is DeleteOutcome.WITHDRAWN
    # Approving afterwards deletes nothing and keeps the settled outcome.
    again = skills.confirmations.decide(
        ALICE, ALICE, asked["confirmation_id"], DeleteDecision.APPROVE
    )
    assert again.outcome is DeleteOutcome.WITHDRAWN


def test_a_held_save_gone_without_an_answer_is_caught_up_on_read(skills: _SkillWorld) -> None:
    skills.call(WRITE_TOOL, SKILL)
    asked = skills.call(DELETE_TOOL, {"name": SKILL["name"]})
    # No listener fires when the held save is removed outright.
    skills.docs.delete_doc(skills.agent_id, SAVE_KIND, asked["save"])

    assert skills.confirmations.list_open(ALICE) == []
    assert (
        skills.confirmations.get(ALICE, asked["confirmation_id"]).outcome
        is DeleteOutcome.WITHDRAWN
    )


def test_another_person_cannot_read_or_answer_a_skill_confirmation(
    skills: _SkillWorld,
) -> None:
    skills.call(WRITE_TOOL, SKILL)
    asked = skills.call(DELETE_TOOL, {"name": SKILL["name"]})
    with pytest.raises(OmnigentError) as raised:
        skills.confirmations.decide(BOB, BOB, asked["confirmation_id"], DeleteDecision.APPROVE)
    assert raised.value.code == ErrorCode.NOT_FOUND
    assert read_skill(skills.docs, skills.agent_id, SKILL["name"]) is not None


def test_listing_many_open_confirmations_reconciles_in_bulk(tmp_path: Path) -> None:
    world = _GoalWorld(tmp_path)
    docs = FakeDocs()
    contexts = _Contexts(
        SkillSessionContext(world.agent_id, SkillWriteMode.PERSON_CHAT, ALICE, LEVEL_MANAGE)
    )
    skill_tools = OmniSkillTools(contexts, docs, confirmations=lambda: world.store)
    confirmations = DeleteConfirmations(
        world.store,
        goals=StoreGoalDeletes(world.goals, None),
        skills=DocSkillDeletes(docs, lambda _a, _u: LEVEL_MANAGE),
    )
    agent_ids = [world.agent_id, nonsecret_uuid4_hex(), nonsecret_uuid4_hex()]

    def skill_call(name: str, arguments: dict[str, Any], agent_id: str) -> dict[str, Any]:
        contexts.context = SkillSessionContext(
            agent_id, SkillWriteMode.PERSON_CHAT, ALICE, LEVEL_MANAGE
        )
        return _output(asyncio.run(skill_tools.call(world.conversation, name, arguments, None)))

    goal_ids = [world.goal(f"Goal {index}") for index in range(3)]
    asked_goals = [world.call("sys_goal_delete", {"goal_id": gid}) for gid in goal_ids]
    skill_names = ["skill-a", "skill-b", "skill-c"]
    asked_skills = []
    # Each skill lives on a different agent, so the open deletions span three agents.
    for skill_name, agent_id in zip(skill_names, agent_ids, strict=True):
        skill_call(WRITE_TOOL, {**SKILL, "name": skill_name}, agent_id)
        asked_skills.append(skill_call(DELETE_TOOL, {"name": skill_name}, agent_id))
    # One goal was deleted elsewhere, one held save was answered elsewhere.
    world.goals.delete_goal(goal_ids[0])
    decide_save(
        docs, agent_ids[0], asked_skills[0]["save"], person=ALICE, choice="discard", level=None
    )

    single_reads = 0
    bulk_reads = 0
    original_get_goal = world.goals.get_goal
    original_get_doc = docs.get_doc
    original_list_docs = docs.list_docs
    original_across = docs.get_docs_across_projects

    def counting_get_goal(*args: Any, **kwargs: Any) -> Any:
        nonlocal single_reads
        single_reads += 1
        return original_get_goal(*args, **kwargs)

    def counting_get_doc(*args: Any, **kwargs: Any) -> Any:
        nonlocal single_reads
        single_reads += 1
        return original_get_doc(*args, **kwargs)

    def counting_list_docs(*args: Any, **kwargs: Any) -> Any:
        nonlocal single_reads
        single_reads += 1
        return original_list_docs(*args, **kwargs)

    def counting_across(*args: Any, **kwargs: Any) -> Any:
        nonlocal bulk_reads
        bulk_reads += 1
        return original_across(*args, **kwargs)

    world.goals.get_goal = counting_get_goal  # type: ignore[method-assign]
    docs.get_doc = counting_get_doc  # type: ignore[method-assign]
    docs.list_docs = counting_list_docs  # type: ignore[method-assign]
    docs.get_docs_across_projects = counting_across  # type: ignore[method-assign]
    try:
        open_ids = {item.id for item in confirmations.list_open(ALICE)}
    finally:
        world.goals.get_goal = original_get_goal  # type: ignore[method-assign]
        docs.get_doc = original_get_doc  # type: ignore[method-assign]
        docs.list_docs = original_list_docs  # type: ignore[method-assign]
        docs.get_docs_across_projects = original_across  # type: ignore[method-assign]

    assert single_reads == 0
    # One read for the held saves and one for the skills of the unanswered deletions,
    # however many agents they span.
    assert bulk_reads == 2
    assert open_ids == {
        asked_goals[1]["confirmation_id"],
        asked_goals[2]["confirmation_id"],
        asked_skills[1]["confirmation_id"],
        asked_skills[2]["confirmation_id"],
    }
    assert (
        confirmations.get(ALICE, asked_goals[0]["confirmation_id"]).outcome
        is DeleteOutcome.WITHDRAWN
    )
    assert (
        confirmations.get(ALICE, asked_skills[0]["confirmation_id"]).outcome is DeleteOutcome.KEPT
    )
