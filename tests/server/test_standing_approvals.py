"""Standing approvals: saved per person on an agent, applied to that person's task workers.

The store tests run through the real server app with Factory on. Alice owns the agent,
Bob and Carol are Editors, and Dave is a Manager.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import Any

import pytest

from omnigent.errors import OmnigentError
from omnigent.factory.share_provider import SqlProjectShareProvider
from omnigent.factory.task_approvals import _remember_label
from omnigent.factory.ticket_workers import TICKET_WORKER_LABEL_KEY
from omnigent.harnesses.codex_native.app_server import (
    CODEX_STANDING_RULES_FILENAME,
    write_codex_standing_rules,
)
from omnigent.omni_agents import standing_approvals as sa
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from omnigent.runner.native.orchestration import _may_have_standing_approvals
from omnigent.server.auth import LEVEL_EDIT, LEVEL_MANAGE
from omnigent.server.routes._codex_elicitation import (
    _CODEX_COMMAND_EXECUTION_REQUEST_APPROVAL_METHOD,
)
from omnigent.server.routes.omni_agents import AnswerTaskPromptRequest, remember_content
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    HEADERS,
    client_for,  # noqa: F401
)
from tests.server.routes.test_factory_routes import BOB
from tests.server.test_omni_agent_scope import _session, _task
from tests.server.test_omni_agent_sessions import _agent_project, _register

CAROL = "carol@example.com"
DAVE = "dave@example.com"
BASH = {"type": "tool", "tool": "Bash"}
CLAUDE_BASH_CARD = {"params": {"remember_scope": {"tool": "Bash"}}}
CODEX_CARD = {
    "params": {
        "phase": "codex_command_approval",
        "codex_method": _CODEX_COMMAND_EXECUTION_REQUEST_APPROVAL_METHOD,
        "execpolicy_amendment": ["git", "status"],
        "approval_request_fingerprint": "fp-1",
    }
}
REMEMBER = {"action": "accept", "content": {"remember": True}}


# ── Rules and their shapes ─────────────────────────────────────────────────


def test_rules_keep_only_what_each_harness_offers() -> None:
    assert sa.normalized_rule("claude", BASH) == BASH
    assert sa.normalized_rule(
        "claude", {"type": "domain", "tool": "WebFetch", "domain": "GitHub.com"}
    ) == {"type": "domain", "tool": "WebFetch", "domain": "github.com"}
    assert sa.normalized_rule("codex", {"type": "command_prefix", "command": ["git", "status"]})[
        "command"
    ] == ["git", "status"]
    for harness, rule in [
        ("claude", {"type": "tool", "tool": "Bash(rm -rf /)"}),  # no specifier smuggling
        ("claude", {"type": "tool", "tool": "Bash ls"}),
        ("claude", {"type": "domain", "tool": "Bash", "domain": "x.com"}),
        ("claude", {"type": "domain", "tool": "WebFetch", "domain": "x.com/path"}),
        ("claude", {"type": "command_prefix", "command": ["ls"]}),  # wrong harness
        ("codex", BASH),
        ("codex", {"type": "command_prefix", "command": []}),
        ("codex", {"type": "command_prefix", "command": ["git\nrm"]}),
        ("codex", {"type": "command_prefix", "command": ["x"] * 17}),
        ("gemini", BASH),
    ]:
        with pytest.raises(OmnigentError):
            sa.normalized_rule(harness, rule)


def test_offered_rule_reads_the_published_card() -> None:
    assert sa.offered_rule(CLAUDE_BASH_CARD["params"]) == ("claude", BASH)
    assert sa.offered_rule(
        {"remember_scope": {"tool": "WebFetch", "host": "docs.example.com"}}
    ) == (
        "claude",
        {"type": "domain", "tool": "WebFetch", "domain": "docs.example.com"},
    )
    assert sa.offered_rule(CODEX_CARD["params"]) == (
        "codex",
        {"type": "command_prefix", "command": ["git", "status"]},
    )
    # Codex's legacy approval method can't carry a remembered rule.
    legacy = {**CODEX_CARD["params"], "codex_method": "execCommandApproval"}
    assert sa.offered_rule(legacy) is None
    assert sa.offered_rule({}) is None
    assert sa.offered_rule(None) is None


def _saved(harness: str, rule: dict[str, Any], owner: str = BOB) -> sa.StandingApproval:
    return sa.StandingApproval(
        id="sa_test",
        agent_id="agent-1",
        owner=owner,
        harness=harness,
        rule=rule,
        label=sa.rule_label(rule),
        created_at=0,
        created_from_session_id=None,
    )


BOBS_WORKER = ("agent-1", BOB)
WEBFETCH_GITHUB = {"type": "domain", "tool": "WebFetch", "domain": "github.com"}


def test_a_rule_clears_only_the_same_tool_in_the_same_persons_session() -> None:
    rule = _saved("claude", BASH)
    assert sa.covers_prompt(rule, "claude", BASH, BOBS_WORKER)
    # A tool-wide rule covers every call of its tool, including a WebFetch of any domain.
    tool_wide_fetch = _saved("claude", {"type": "tool", "tool": "WebFetch"})
    assert sa.covers_prompt(tool_wide_fetch, "claude", WEBFETCH_GITHUB, BOBS_WORKER)
    # A different tool stays waiting.
    assert not sa.covers_prompt(rule, "claude", {"type": "tool", "tool": "Edit"}, BOBS_WORKER)
    # Another person's session stays waiting, even with the same tool.
    assert not sa.covers_prompt(rule, "claude", BASH, ("agent-1", CAROL))
    # Nor does a session on another agent, which the rule never covers.
    assert not sa.covers_prompt(rule, "claude", BASH, ("agent-2", BOB))
    # A session that isn't a task worker has no person, so it stays waiting too.
    assert not sa.covers_prompt(rule, "claude", BASH, None)
    # The harness must match.
    assert not sa.covers_prompt(
        rule, "codex", {"type": "command_prefix", "command": ["x"]}, BOBS_WORKER
    )


def test_a_domain_or_prefix_rule_clears_only_its_own_pattern() -> None:
    domain = _saved("claude", WEBFETCH_GITHUB)
    assert sa.covers_prompt(domain, "claude", WEBFETCH_GITHUB, BOBS_WORKER)
    other_host = {**WEBFETCH_GITHUB, "domain": "example.com"}
    assert not sa.covers_prompt(domain, "claude", other_host, BOBS_WORKER)
    # A prompt that isn't scoped to a domain is wider than the rule, so it waits.
    assert not sa.covers_prompt(
        domain, "claude", {"type": "tool", "tool": "WebFetch"}, BOBS_WORKER
    )
    prefix = _saved("codex", {"type": "command_prefix", "command": ["git", "push"]})
    assert sa.covers_prompt(
        prefix, "codex", {"type": "command_prefix", "command": ["git", "push"]}, BOBS_WORKER
    )
    assert not sa.covers_prompt(
        prefix, "codex", {"type": "command_prefix", "command": ["git", "push", "-f"]}, BOBS_WORKER
    )
    assert not sa.covers_prompt(
        prefix, "codex", {"type": "command_prefix", "command": ["git", "pull"]}, BOBS_WORKER
    )


def test_rule_kind_names_the_scope_the_prompt_names() -> None:
    assert sa.rule_kind(BASH) == "Bash"
    assert sa.rule_kind(WEBFETCH_GITHUB) == "WebFetch(domain:github.com)"
    assert sa.rule_kind({"type": "command_prefix", "command": ["git", "push"]}) == "git push"


def test_ids_round_trip_and_reject_anything_else() -> None:
    key = sa._key(BOB, "claude", BASH)
    approval_id = sa._id_for_key(key)
    assert approval_id.startswith("sa_") and len(approval_id) == 67
    assert sa._key_for_id(approval_id) == key
    for bad in ["sa_", "sa_" + "g" * 64, "xx" + approval_id[2:], approval_id + "0"]:
        assert sa._key_for_id(bad) is None


def test_launch_rules_are_revalidated_per_harness() -> None:
    entries: list[Any] = [
        {"harness": "claude", "rule": BASH},
        {"harness": "claude", "rule": BASH},
        {"harness": "claude", "rule": {"type": "domain", "domain": "github.com"}},
        {"harness": "claude", "rule": {"type": "tool", "tool": "Bash(rm *)"}},
        {"harness": "codex", "rule": {"type": "command_prefix", "command": ["make", "test"]}},
        {"harness": "codex", "rule": BASH},
        "not a dict",
        {},
    ]
    assert sa.claude_allow_rules(entries) == ("Bash", "WebFetch(domain:github.com)")
    assert sa.codex_prefix_rules(entries) == (("make", "test"),)


def test_labels_say_what_the_rule_allows() -> None:
    assert sa.rule_label(BASH) == "Any Bash call"
    assert _remember_label(CODEX_CARD["params"]) == "Commands starting with `git status`"
    assert _remember_label({"remember_scope": {"tool": "WebFetch", "host": "x.org"}}) == (
        "WebFetch on x.org"
    )
    assert _remember_label({}) is None


def test_remember_content_needs_an_offered_rule_and_carries_codexs_fingerprint() -> None:
    def body(**fields: Any) -> AnswerTaskPromptRequest:
        return AnswerTaskPromptRequest(elicitation_id="e", action="accept", **fields)

    assert remember_content(body(), CLAUDE_BASH_CARD) is None
    assert remember_content(body(remember=True), CLAUDE_BASH_CARD) == {"remember": True}
    assert remember_content(body(remember=True, request_fingerprint="fp-1"), CODEX_CARD) == {
        "remember": True,
        "request_fingerprint": "fp-1",
    }
    # A Codex rule is kept only for the request the person saw, not one that replaced it.
    for seen in (None, "fp-0"):
        with pytest.raises(OmnigentError, match="changed"):
            remember_content(body(remember=True, request_fingerprint=seen), CODEX_CARD)
    with pytest.raises(OmnigentError):
        remember_content(body(remember=True), {"params": {}})
    declined = AnswerTaskPromptRequest(elicitation_id="e", action="decline", remember=True)
    with pytest.raises(OmnigentError):
        remember_content(declined, CLAUDE_BASH_CARD)


def test_only_task_workers_and_helpers_fetch_rules_at_launch() -> None:
    assert _may_have_standing_approvals({TICKET_WORKER_LABEL_KEY: "t"}, has_parent=False)
    assert _may_have_standing_approvals({}, has_parent=True)
    assert not _may_have_standing_approvals({}, has_parent=False)


# ── Codex's private home ───────────────────────────────────────────────────


def _homes(tmp_path: Path) -> tuple[Path, Path]:
    source, private = tmp_path / "source", tmp_path / "private"
    (source / "rules").mkdir(parents=True)
    (source / "rules" / "default.rules").write_text(
        'prefix_rule(pattern=["ls"], decision="allow")\n'
    )
    private.mkdir()
    # What _populate_codex_home_config leaves: rules/ linked to the person's own.
    (private / "rules").symlink_to(source / "rules", target_is_directory=True)
    return source, private


def test_codex_rules_go_in_a_private_rules_folder_beside_the_persons_own(tmp_path: Path) -> None:
    source, private = _homes(tmp_path)
    write_codex_standing_rules(private, source, (("git", "status"), ('say "hi"',)))

    rules = private / "rules"
    assert rules.is_dir() and not rules.is_symlink()
    assert stat.S_IMODE(rules.stat().st_mode) == 0o700
    assert (rules / "default.rules").is_symlink()
    assert (rules / "default.rules").read_text().startswith("prefix_rule")
    ours = rules / CODEX_STANDING_RULES_FILENAME
    assert stat.S_IMODE(ours.stat().st_mode) == 0o600
    lines = [line for line in ours.read_text().splitlines() if not line.startswith("#")]
    assert lines == [
        'prefix_rule(pattern=["git", "status"], decision="allow")',
        'prefix_rule(pattern=["say \\"hi\\""], decision="allow")',
    ]
    # The person's own Codex rules are untouched.
    assert sorted(os.listdir(source / "rules")) == ["default.rules"]

    # A later launch with no rules drops ours and keeps theirs.
    write_codex_standing_rules(private, source, ())
    assert not ours.exists()
    assert (rules / "default.rules").is_symlink()
    assert sorted(os.listdir(source / "rules")) == ["default.rules"]


def test_a_minimal_config_session_gets_only_the_standing_rules(tmp_path: Path) -> None:
    source, private = _homes(tmp_path)
    assert write_codex_standing_rules(private, source, (("make",),), minimal_config=True)
    assert sorted(os.listdir(private / "rules")) == [CODEX_STANDING_RULES_FILENAME]


def test_a_planted_staging_link_is_never_written_through(tmp_path: Path) -> None:
    source, private = _homes(tmp_path)
    precious = source / "rules" / ".omnigent-standing-approvals.rules.tmp"
    precious.write_text("keep me\n")
    os.chmod(precious, 0o644)
    assert write_codex_standing_rules(private, source, (("make",),))
    assert precious.read_text() == "keep me\n"
    assert stat.S_IMODE(precious.stat().st_mode) == 0o644


def test_a_filesystem_error_launches_without_the_rules(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, private = _homes(tmp_path)

    def refuse(*_args: Any, **_kwargs: Any) -> None:
        raise PermissionError("no symlinks here")

    monkeypatch.setattr(Path, "symlink_to", refuse)
    assert not write_codex_standing_rules(private, source, (("make",),))
    assert not (private / "rules" / CODEX_STANDING_RULES_FILENAME).exists()
    assert sorted(os.listdir(source / "rules")) == ["default.rules"]


def test_no_rules_leaves_the_linked_rules_folder_alone(tmp_path: Path) -> None:
    source, private = _homes(tmp_path)
    write_codex_standing_rules(private, source, ())
    assert (private / "rules").is_symlink()
    assert sorted(os.listdir(source / "rules")) == ["default.rules"]


# ── Saving, scoping, listing and revoking ──────────────────────────────────


async def _setup(client: Any, db_uri: str, name: str = "Triage") -> str:
    """Alice's agent, with Bob and Carol as Editors and Dave as a Manager."""
    agent_id = _agent_project(db_uri, name=name, builtin=None, description="Triage")
    activated = await client.post(f"/v1/omni-agents/{agent_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    project = SqlAlchemyProjectStore(db_uri).get(agent_id, user_id=ALICE)
    assert project is not None
    shares = SqlProjectShareProvider(db_uri)
    shares.grant(project, BOB, LEVEL_EDIT, actor=ALICE)
    shares.grant(project, CAROL, LEVEL_EDIT, actor=ALICE)
    shares.grant(project, DAVE, LEVEL_MANAGE, actor=ALICE)
    return agent_id


async def _worker(client: Any, db_uri: str, agent_id: str, person: str) -> Any:
    """A worker session the server started for a new task of *person*'s."""
    ticket_id = await _task(client, _session(db_uri, agent_id, person), f"{person}'s task")
    worker = _session(db_uri, agent_id, ALICE, role=True)[ORCHESTRATION_SOURCE_HEADER]
    conversations = SqlAlchemyConversationStore(db_uri)
    conversations.set_labels(worker, {TICKET_WORKER_LABEL_KEY: ticket_id})
    linked = await client.put(
        f"/v1/projects/{agent_id}/tickets/{ticket_id}/sessions/{worker}", json={}, headers=HEADERS
    )
    assert linked.status_code == 200, linked.text
    conversation = conversations.get_conversation(worker)
    assert conversation is not None
    return conversation


def _as(who: str) -> dict[str, str]:
    return {"X-Forwarded-Email": who}


async def test_a_persons_rule_reaches_only_their_own_workers_on_that_agent(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        factory = client._transport.app.state.factory
        agent_id = await _setup(client, db_uri)
        first = await _worker(client, db_uri, agent_id, BOB)

        # Not asked to remember, or not accepted: nothing saved.
        assert (
            sa.save_from_answer(
                factory, first, CLAUDE_BASH_CARD, {"action": "accept"}, user_id=BOB
            )
            is None
        )
        declined = {"action": "decline", "content": {"remember": True}}
        assert sa.save_from_answer(factory, first, CLAUDE_BASH_CARD, declined, user_id=BOB) is None
        saved = sa.save_from_answer(factory, first, CLAUDE_BASH_CARD, REMEMBER, user_id=BOB)
        assert saved is not None
        assert (saved.owner, saved.agent_id, saved.harness, saved.rule) == (
            BOB,
            agent_id,
            "claude",
            BASH,
        )
        assert saved.created_from_session_id == first.id
        # The same rule twice is one row.
        again = sa.save_from_answer(factory, first, CLAUDE_BASH_CARD, REMEMBER, user_id=BOB)
        assert again is not None and again.id == saved.id
        sa.save_from_answer(factory, first, CODEX_CARD, REMEMBER, user_id=BOB)

        # Bob's next task's worker starts with both; Carol's starts with none.
        second = await _worker(client, db_uri, agent_id, BOB)
        bobs = sa.rules_for_session(factory, second)
        assert sa.claude_allow_rules([r.to_response() for r in bobs]) == ("Bash",)
        assert sa.codex_prefix_rules([r.to_response() for r in bobs]) == (("git", "status"),)
        carols_worker = await _worker(client, db_uri, agent_id, CAROL)
        assert sa.rules_for_session(factory, carols_worker) == []
        # A session that isn't a task worker gets none, and saves none.
        chat = SqlAlchemyConversationStore(db_uri).get_conversation(
            _session(db_uri, agent_id, BOB)[ORCHESTRATION_SOURCE_HEADER]
        )
        assert chat is not None
        assert sa.rules_for_session(factory, chat) == []
        assert sa.save_from_answer(factory, chat, CLAUDE_BASH_CARD, REMEMBER, user_id=BOB) is None

        # The runner's launch read: the worker's person's rules.
        read = await client.get(f"/v1/sessions/{second.id}/standing-approvals", headers=HEADERS)
        assert read.status_code == 200, read.text
        assert {r["owner"] for r in read.json()["data"]} == {BOB}
        read = await client.get(
            f"/v1/sessions/{carols_worker.id}/standing-approvals", headers=HEADERS
        )
        assert read.json()["data"] == []
        hidden = await client.get(
            f"/v1/sessions/{second.id}/standing-approvals", headers=_as(CAROL)
        )
        assert hidden.status_code == 404

        # Another agent of Alice's doesn't see Bob's rules.
        other_agent = await _setup(client, db_uri, name="Release")
        assert sa.list_rules(factory, other_agent, BOB) == []
    finally:
        for undo in unregister:
            undo()


async def test_people_list_their_own_managers_list_all_and_revoke(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        factory = client._transport.app.state.factory
        agent_id = await _setup(client, db_uri)
        bobs = sa.save_rule(factory, agent_id, BOB, "claude", BASH)
        carols = sa.save_rule(
            factory, agent_id, CAROL, "claude", {"type": "domain", "domain": "github.com"}
        )
        base = f"/v1/omni-agents/{agent_id}/standing-approvals"

        mine = await client.get(base, headers=_as(BOB))
        assert mine.status_code == 200, mine.text
        assert [r["id"] for r in mine.json()["data"]] == [bobs.id]
        assert mine.json()["data"][0]["label"] == "Any Bash call"
        assert mine.json()["data"][0]["object"] == "standing_approval"
        everywhere = await client.get("/v1/standing-approvals", headers=_as(BOB))
        assert [r["id"] for r in everywhere.json()["data"]] == [bobs.id]

        # Everyone's is for Managers only.
        assert (
            await client.get(base, params={"owner": "all"}, headers=_as(BOB))
        ).status_code == 403
        for manager in (DAVE, ALICE):
            listed = await client.get(base, params={"owner": "all"}, headers=_as(manager))
            assert listed.status_code == 200, listed.text
            assert {r["id"] for r in listed.json()["data"]} == {bobs.id, carols.id}

        # An Editor can't revoke someone else's, nor tell it exists.
        refused = await client.delete(f"{base}/{carols.id}", headers=_as(BOB))
        assert refused.status_code == 404
        assert (await client.delete(f"{base}/sa_nope", headers=_as(BOB))).status_code == 404
        revoked = await client.delete(f"{base}/{bobs.id}", headers=_as(BOB))
        assert revoked.status_code == 204, revoked.text
        assert sa.list_rules(factory, agent_id, BOB) == []
        assert (await client.delete(f"{base}/{bobs.id}", headers=_as(BOB))).status_code == 404
        # A Manager revokes anyone's.
        assert (await client.delete(f"{base}/{carols.id}", headers=_as(DAVE))).status_code == 204
        assert sa.list_rules(factory, agent_id) == []

        # Someone the agent isn't shared with sees nothing of it.
        outsider = await client.get(base, headers=_as("eve@example.com"))
        assert outsider.status_code == 404
    finally:
        for undo in unregister:
            undo()


async def test_one_person_keeps_a_bounded_number_of_rules(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        factory = client._transport.app.state.factory
        agent_id = await _setup(client, db_uri)
        monkeypatch.setattr(sa, "MAX_RULES_PER_PERSON", 2)
        sa.save_rule(factory, agent_id, BOB, "claude", BASH)
        sa.save_rule(factory, agent_id, BOB, "claude", {"type": "tool", "tool": "WebSearch"})
        with pytest.raises(OmnigentError, match="too many"):
            sa.save_rule(factory, agent_id, BOB, "claude", {"type": "tool", "tool": "Read"})
        # Saving one already kept still works, and others have their own allowance.
        sa.save_rule(factory, agent_id, BOB, "claude", BASH)
        sa.save_rule(factory, agent_id, CAROL, "claude", BASH)
    finally:
        for undo in unregister:
            undo()
