"""A person's standing approvals: saved per person and agent, any rule the harness applies."""

from __future__ import annotations

import logging
from typing import Any

import pytest

from omnigent.errors import ErrorCode, OmnigentError
from omnigent.omni_agents.standing_approvals import (
    CODEX_COMMAND_APPROVAL_METHOD,
    CODEX_COMMAND_APPROVAL_PHASE,
    KIND,
    Harness,
    WorkerTask,
    claude_allow_rules,
    codex_prefix_rules,
    get_rule,
    list_rules,
    normalized_rule,
    offered_rule,
    revoke_rule,
    rules_for_session,
    save_from_answer,
    save_rule,
    widened_rule,
)
from tests.omni_agents.test_memory_isolation import FakeDocs


def _claude_prompt(**scope: str) -> dict[str, Any]:
    return {"params": {"remember_scope": scope}}


def _codex_prompt(amendment: list[str]) -> dict[str, Any]:
    return {
        "params": {
            "phase": CODEX_COMMAND_APPROVAL_PHASE,
            "codex_method": CODEX_COMMAND_APPROVAL_METHOD,
            "execpolicy_amendment": amendment,
        }
    }


def _remember(**content: Any) -> dict[str, Any]:
    return {"action": "accept", "content": {"remember": True, **content}}


@pytest.mark.parametrize(
    "command",
    ["git push --force origin main", "rm -rf build", "kubectl delete deployment web"],
)
def test_any_command_the_person_approves_is_kept(command: str) -> None:
    docs = FakeDocs()
    worker = WorkerTask("agent-1", "alice")
    saved = save_from_answer(
        docs, worker, _claude_prompt(tool="Bash", command=command), _remember(), user_id="alice"
    )
    assert saved is not None
    assert saved.rule == {"type": "command", "tool": "Bash", "command": command}
    responses = [rule.to_response() for rule in rules_for_session(docs, worker)]
    assert claude_allow_rules(responses) == (f"Bash({command})",)


def test_a_command_widens_only_to_a_prefix_of_itself() -> None:
    docs = FakeDocs()
    worker = WorkerTask("agent-1", "alice")
    prompt = _claude_prompt(tool="Bash", command="git push origin feature")
    saved = save_from_answer(
        docs, worker, prompt, _remember(widen_to=["git", "push"]), user_id="alice"
    )
    assert saved is not None
    assert saved.rule == {"type": "command_prefix", "command": ["git", "push"]}
    assert claude_allow_rules([saved.to_response()]) == ("Bash(git push:*)",)
    for prefix in (["git", "reset"], ["push"], [], "git push"):
        with pytest.raises(OmnigentError) as caught:
            save_from_answer(docs, worker, prompt, _remember(widen_to=prefix), user_id="alice")
        assert caught.value.code is ErrorCode.INVALID_INPUT
    with pytest.raises(OmnigentError):
        widened_rule({"type": "tool", "tool": "Read"}, ["Read"])


def test_claude_rules_of_every_type() -> None:
    docs = FakeDocs()
    worker = WorkerTask("agent-1", "alice")
    for prompt in (
        _claude_prompt(tool="WebFetch", host="github.com"),
        _claude_prompt(tool="mcp__tracker__ticket_get"),
        _claude_prompt(tool="Bash", command="make test"),
    ):
        assert save_from_answer(docs, worker, prompt, _remember(), user_id="alice") is not None
    responses = [rule.to_response() for rule in rules_for_session(docs, worker)]
    assert set(claude_allow_rules(responses)) == {
        "WebFetch(domain:github.com)",
        "mcp__tracker__ticket_get",
        "Bash(make test)",
    }
    assert codex_prefix_rules(responses) == ()


def test_codex_rules_are_command_prefixes() -> None:
    docs = FakeDocs()
    worker = WorkerTask("agent-1", "alice")
    saved = save_from_answer(
        docs, worker, _codex_prompt(["cargo", "publish"]), _remember(), user_id="alice"
    )
    assert saved is not None and saved.harness is Harness.CODEX
    responses = [saved.to_response()]
    assert codex_prefix_rules(responses) == (("cargo", "publish"),)
    assert claude_allow_rules(responses) == ()
    with pytest.raises(OmnigentError):
        normalized_rule("codex", {"type": "tool", "tool": "Bash"})


def test_rules_stay_with_their_person_and_agent() -> None:
    docs = FakeDocs()
    prompt = _claude_prompt(tool="Bash", command="make deploy")
    save_from_answer(docs, WorkerTask("agent-1", "alice"), prompt, _remember(), user_id="alice")
    assert rules_for_session(docs, WorkerTask("agent-1", "bob")) == []
    assert rules_for_session(docs, WorkerTask("agent-2", "alice")) == []
    assert rules_for_session(docs, None) == []
    assert len(rules_for_session(docs, WorkerTask("agent-1", "alice"))) == 1


def test_someone_else_answering_the_workers_prompt_saves_nothing() -> None:
    docs = FakeDocs()
    prompt = _claude_prompt(tool="Read")
    worker = WorkerTask("agent-1", "alice")
    assert save_from_answer(docs, worker, prompt, _remember(), user_id="bob") is None
    assert list_rules(docs, "agent-1", "bob") == []
    assert list_rules(docs, "agent-1", "alice") == []
    assert docs.docs == {}
    saved = save_from_answer(docs, worker, prompt, _remember(), user_id="alice")
    assert saved is not None and saved.owner == "alice"


@pytest.mark.parametrize(
    "rule",
    [
        {"type": "command", "command": "ls *"},
        {"type": "command", "command": "git:*"},
        {"type": "command", "command": "rm -rf build/*.o"},
        {"type": "command_prefix", "command": ["git:*"]},
        {"type": "command_prefix", "command": ["ls", "*"]},
    ],
)
def test_a_claude_command_cannot_carry_glob_or_prefix_syntax(rule: dict[str, Any]) -> None:
    with pytest.raises(OmnigentError) as caught:
        normalized_rule("claude", rule)
    assert caught.value.code is ErrorCode.INVALID_INPUT


def test_a_wildcard_prompt_is_not_saved_and_never_reaches_claude() -> None:
    docs = FakeDocs()
    worker = WorkerTask("agent-1", "alice")
    with pytest.raises(OmnigentError):
        save_from_answer(
            docs, worker, _claude_prompt(tool="Bash", command="ls *"), _remember(), user_id="alice"
        )
    assert docs.docs == {}
    responses = [
        {"harness": "claude", "rule": {"type": "command", "command": "git:*"}},
        {"harness": "claude", "rule": {"type": "command_prefix", "command": ["ls", "*"]}},
    ]
    assert claude_allow_rules(responses) == ()


def test_a_damaged_rule_is_skipped_with_a_warning(caplog) -> None:
    docs = FakeDocs()
    save_rule(docs, "agent-1", "alice", "claude", {"type": "tool", "tool": "Read"})
    docs.put_doc("agent-1", KIND, "0" * 32 + ":" + "1" * 32, {"owner": 3})
    with caplog.at_level(logging.WARNING, logger="omnigent.omni_agents.standing_approvals"):
        assert len(list_rules(docs, "agent-1")) == 1
    assert "damaged standing approval" in caplog.text


@pytest.mark.parametrize(
    ("event", "data", "user_id"),
    [
        (_claude_prompt(tool="Read"), {"action": "accept", "content": {}}, "alice"),
        (
            _claude_prompt(tool="Read"),
            {"action": "decline", "content": {"remember": True}},
            "alice",
        ),
        (_claude_prompt(tool="Read"), _remember(), None),
        ({"params": {"remember_scope": {}}}, _remember(), "alice"),
        (None, _remember(), "alice"),
        ({"params": {"execpolicy_amendment": ["ls"]}}, _remember(), "alice"),
    ],
)
def test_nothing_is_saved_without_an_offer_and_a_remember(event, data, user_id) -> None:
    docs = FakeDocs()
    worker = WorkerTask("agent-1", "alice")
    assert save_from_answer(docs, worker, event, data, user_id=user_id) is None
    assert docs.docs == {}


def test_nothing_is_saved_outside_a_worker() -> None:
    assert (
        save_from_answer(FakeDocs(), None, _claude_prompt(tool="Read"), _remember(), user_id="a")
        is None
    )


def test_the_offer_is_read_from_the_card_not_the_answer() -> None:
    assert offered_rule({"remember_scope": {"tool": "Bash"}}) == (
        Harness.CLAUDE,
        {"type": "tool", "tool": "Bash"},
    )
    data = _remember(rule={"type": "tool", "tool": "Bash"})
    saved = save_from_answer(
        FakeDocs(), WorkerTask("a", "p"), _claude_prompt(tool="Read"), data, user_id="p"
    )
    assert saved is not None and saved.rule == {"type": "tool", "tool": "Read"}


@pytest.mark.parametrize(
    "rule",
    [
        {"type": "tool", "tool": "Bash(rm -rf /)"},
        {"type": "tool", "tool": "Read Write"},
        {"type": "domain", "domain": "github.com/evil"},
        {"type": "domain", "tool": "Bash", "domain": "github.com"},
        {"type": "command", "command": "echo ) && rm -rf /"},
        {"type": "command", "command": ""},
        {"type": "command_prefix", "command": ["git"] * 17},
        {"type": "unknown"},
    ],
)
def test_a_malformed_rule_is_refused(rule: dict[str, Any]) -> None:
    with pytest.raises(OmnigentError) as caught:
        normalized_rule("claude", rule)
    assert caught.value.code is ErrorCode.INVALID_INPUT


def test_saving_twice_keeps_one_and_revoke_removes_it() -> None:
    docs = FakeDocs()
    first = save_rule(docs, "agent-1", "alice", "claude", {"type": "tool", "tool": "Read"})
    again = save_rule(docs, "agent-1", "alice", "claude", {"type": "tool", "tool": "Read"})
    assert first == again
    assert len(docs.list_docs("agent-1", KIND).items) == 1
    assert get_rule(docs, "agent-1", first.id) == first
    assert get_rule(docs, "agent-1", "sa_nothex") is None
    assert revoke_rule(docs, "agent-1", first.id)
    assert not revoke_rule(docs, "agent-1", first.id)
    assert list_rules(docs, "agent-1") == []


def test_a_tampered_document_is_ignored() -> None:
    docs = FakeDocs()
    saved = save_rule(docs, "agent-1", "alice", "claude", {"type": "tool", "tool": "Read"})
    (key,) = [key for (_, _, key) in docs.docs]
    docs.put_doc(
        "agent-1", KIND, key, {**docs.get_doc("agent-1", KIND, key).payload, "owner": "bob"}
    )
    assert list_rules(docs, "agent-1") == []
    assert get_rule(docs, "agent-1", saved.id) is None


def test_launch_rules_drop_malformed_entries() -> None:
    responses = [
        {"harness": "claude", "rule": {"type": "tool", "tool": "Read"}},
        {"harness": "claude", "rule": {"type": "tool", "tool": "Bash(anything)"}},
        {"harness": "nope", "rule": {"type": "tool", "tool": "Read"}},
        {"harness": "codex", "rule": {"type": "command_prefix", "command": "ls"}},
    ]
    assert claude_allow_rules(responses) == ("Read",)
    assert codex_prefix_rules(responses) == ()
