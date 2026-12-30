"""A project's ticket workers push their PR branch and merge it, unless its owner says no.

Runs through the real server app: the owner-only setting, the runner's launch read of the
worker's allow rules, the native tool hook's policy check on the merge, and the kickoff.
"""

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy import create_engine, update

from omnigent.db.db_models import SqlConversationMetadata
from omnigent.factory.asks import NEEDS_HUMAN_LABEL, needs_human
from omnigent.factory.project_settings import NON_OWNER_SETTINGS, SETTINGS_KEYS
from omnigent.factory.signoffs import APPROVED_LABEL
from omnigent.factory.ticket_store import EventActor
from omnigent.factory.ticket_workers import kickoff_text, worker_ticket_id
from omnigent.factory.worker_shipping import (
    SHIPPING_ISSUED_LABEL_KEY,
    WORKERS_SHIP_PRS_SETTING,
    merge_command,
    merge_refusal,
    shipping_commands,
)
from omnigent.omni_agents import standing_approvals as sa
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from tests.server.helpers import policy_tool_call_request
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    HEADERS,
    client_for,  # noqa: F401
)
from tests.server.routes.test_factory_routes import BOB
from tests.server.test_omni_agent_sessions import _register
from tests.server.test_standing_approvals import DAVE, _setup, _worker

_SHA = "0123456789abcdef0123456789abcdef01234567"


def _asks(factory: Any, project_id: str, ticket_id: str) -> int:
    events = factory.tickets.list_events(project_id, ticket_id, limit=100)
    return sum(1 for event in events.items if event.kind == "ask")


def _on_branch(db_uri: str, factory: Any, worker: Any) -> Any:
    """*worker* on the branch the server makes for its ticket."""
    ticket = factory.tickets.get_ticket(worker.project_id, worker_ticket_id(worker.labels))
    assert ticket is not None
    branch = f"omni/t-{ticket.number}-0123abcd"
    with create_engine(db_uri).begin() as connection:
        connection.execute(
            update(SqlConversationMetadata)
            .where(SqlConversationMetadata.id == worker.id)
            .values(git_branch=branch)
        )
    moved = SqlAlchemyConversationStore(db_uri).get_conversation(worker.id)
    assert moved is not None and moved.git_branch == branch
    return moved, ticket


async def _launch_rules(client: Any, session_id: str) -> tuple[str, ...]:
    read = await client.get(f"/v1/sessions/{session_id}/standing-approvals", headers=HEADERS)
    assert read.status_code == 200, read.text
    return sa.claude_allow_rules(read.json()["data"])


async def _verdict(client: Any, session_id: str, command: str) -> dict[str, Any]:
    response = await client.post(
        f"/v1/sessions/{session_id}/policies/evaluate",
        json=policy_tool_call_request("Bash", {"command": command}),
        headers=HEADERS,
    )
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.asyncio
async def test_a_worker_pushes_and_merges_its_reviewed_pr_without_asking(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        factory = client._transport.app.state.factory
        agent_id = await _setup(client, db_uri)
        worker, ticket = _on_branch(db_uri, factory, await _worker(client, db_uri, agent_id, BOB))
        branch = worker.git_branch

        # On by default: the project's settings say so before anyone sets it.
        route = f"/v1/projects/{agent_id}/factory/settings"
        default = await client.get(f"/v1/projects/{agent_id}/factory", headers=HEADERS)
        assert default.status_code == 200, default.text
        assert default.json()[WORKERS_SHIP_PRS_SETTING] is True

        # Only the owner turns it off or on, and only to true or false.
        refused = await client.patch(
            route, json={WORKERS_SHIP_PRS_SETTING: False}, headers={"X-Forwarded-Email": BOB}
        )
        assert refused.status_code in (403, 404), refused.text
        wrong = await client.patch(route, json={WORKERS_SHIP_PRS_SETTING: "yes"}, headers=HEADERS)
        assert wrong.status_code in (400, 422), wrong.text
        # Not even an Omni Agent's Manager, who otherwise counts as its owner here.
        managers = await client.patch(
            route, json={WORKERS_SHIP_PRS_SETTING: False}, headers={"X-Forwarded-Email": DAVE}
        )
        assert managers.status_code == 403, managers.text
        # Turned off, a worker starts with no shipping rules and its merge is left to Auto mode.
        assert (
            await client.patch(route, json={WORKERS_SHIP_PRS_SETTING: False}, headers=HEADERS)
        ).status_code == 200
        assert shipping_commands(factory, worker) == []
        assert not any("git push" in rule for rule in await _launch_rules(client, worker.id))
        assert merge_refusal(factory, worker, merge_command(branch, _SHA)) is None
        turned_on = await client.patch(
            route, json={WORKERS_SHIP_PRS_SETTING: True}, headers=HEADERS
        )
        assert turned_on.status_code == 200, turned_on.text
        assert turned_on.json()[WORKERS_SHIP_PRS_SETTING] is True

        rules = await _launch_rules(client, worker.id)
        assert f"Bash(git push -u origin {branch})" in rules
        assert f"Bash(git push origin {branch})" in rules
        assert f"Bash(gh pr merge {branch} --squash --match-head-commit:*)" in rules
        # Nothing allows a force push, another branch, or the base branch.
        shipping = [rule for rule in rules if "git push" in rule or "gh pr" in rule]
        assert len(shipping) == 3
        for refused in ("--force", "-f ", "omni-agents", "main"):
            assert not any(refused in rule for rule in shipping)

        # The push needs no ask: the hook has no opinion, so the allow rule applies.
        pushed = await _verdict(client, worker.id, f"git push -u origin {branch}")
        assert pushed["result"] != "POLICY_ACTION_DENY"

        # Before the review sign-off, the merge is refused, naming what it needs, and the
        # ticket asks its people for that sign-off once, however often the worker retries.
        for _ in range(2):
            early = await _verdict(client, worker.id, merge_command(branch, _SHA))
            assert early["result"] == "POLICY_ACTION_DENY"
            assert "`approved` sign-off" in early["reason"]
        asked = factory.tickets.get_ticket(agent_id, ticket.id)
        assert asked is not None
        question = needs_human(asked.labels)
        assert question is not None and "`approved` sign-off on this ticket" in question
        assert _asks(factory, agent_id, ticket.id) == 1
        # The person answers; the merge waits on the sign-off itself from here.
        factory.tickets.update_ticket(
            agent_id,
            ticket.id,
            actor=EventActor(user_id=ALICE),
            labels=[label for label in asked.labels if label.get("key") != NEEDS_HUMAN_LABEL],
        )
        ticket = factory.tickets.get_ticket(agent_id, ticket.id)
        assert ticket is not None

        # Signed off on the reviewed commit: that exact merge runs without an ask.
        factory.tickets.update_ticket(
            agent_id,
            ticket.id,
            actor=EventActor(user_id=ALICE),
            labels=[*ticket.labels, {"key": APPROVED_LABEL, "value": _SHA}],
        )
        merged = await _verdict(client, worker.id, f"cd repo && {merge_command(branch, _SHA)}")
        assert merged["result"] != "POLICY_ACTION_DENY", merged
        # Any other commit, or anything added to the merge, still needs a person.
        for other in (
            merge_command(branch, "f" * 40),
            f"{merge_command(branch, _SHA)} --admin",
            f'"gh" pr merge {branch} --squash --match-head-commit {_SHA} --admin',
            f"GH_REPO=elsewhere/repo {merge_command(branch, _SHA)}",
            f"timeout 60 {merge_command(branch, _SHA)} --admin",
            f"({merge_command(branch, 'f' * 40)})",
            f"{merge_command(branch, _SHA)}; gh pr merge 12 --squash",
        ):
            refused = await _verdict(client, worker.id, other)
            assert refused["result"] == "POLICY_ACTION_DENY"
            assert f"Only `{merge_command(branch, _SHA)}` is pre-approved" in refused["reason"]
        # A merge spelled wrong is the worker's to fix: no person is asked.
        assert _asks(factory, agent_id, ticket.id) == 1

        # A plain git merge is no PR merge: Auto mode judges it as before.
        rebased = await _verdict(client, worker.id, "git merge origin/omni-agents")
        assert rebased["result"] != "POLICY_ACTION_DENY"

        # Turned off, the running worker's rules stay in its allow list until it's started
        # again, so the guard refuses what they would let through.
        turned_off = await client.patch(
            route, json={WORKERS_SHIP_PRS_SETTING: False}, headers=HEADERS
        )
        assert turned_off.status_code == 200, turned_off.text
        assert shipping_commands(factory, worker) == []
        for stale in (merge_command(branch, _SHA), f"git push origin {branch}"):
            held = await _verdict(client, worker.id, stale)
            assert held["result"] == "POLICY_ACTION_DENY", stale
            assert "no longer apply" in held["reason"]
        # The ticket asks its owner to turn shipping back on, naming the setting.
        held_ticket = factory.tickets.get_ticket(agent_id, ticket.id)
        assert held_ticket is not None
        held_question = needs_human(held_ticket.labels)
        assert held_question is not None and f"`{WORKERS_SHIP_PRS_SETTING}`" in held_question
        assert _asks(factory, agent_id, ticket.id) == 2
        # Started again without them, its merges are left to Auto mode, as any worker's.
        assert not any("gh pr" in rule for rule in await _launch_rules(client, worker.id))
        off = await _verdict(client, worker.id, merge_command(branch, "f" * 40))
        assert off["result"] != "POLICY_ACTION_DENY"

        # The run's label is the server's: a session can't clear it to free its rules.
        forged = await client.patch(
            f"/v1/sessions/{worker.id}",
            json={"labels": {SHIPPING_ISSUED_LABEL_KEY: "0"}},
            headers=HEADERS,
        )
        assert forged.status_code >= 400, forged.text
    finally:
        for undo in unregister:
            undo()


def test_shipping_is_an_owner_only_setting_and_the_kickoff_says_the_exact_commands() -> None:
    assert WORKERS_SHIP_PRS_SETTING in SETTINGS_KEYS
    assert WORKERS_SHIP_PRS_SETTING not in NON_OWNER_SETTINGS
    branch = "omni/t-7-0123abcd"
    told = kickoff_text(7, "Ship it", branch, ships_prs=True)
    assert f"`git push -u origin {branch}`" in told
    assert f"`gh pr merge {branch} --squash --match-head-commit <that full sha>`" in told
    assert "Any other push or merge still needs a person's approval." in told
    assert "ship your own PR" not in kickoff_text(7, "Ship it", branch)
