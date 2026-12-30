"""A person's standing approvals on an Omni Agent.

"Don't ask again" on a task worker's harness prompt saves the rule the harness offered
(a tool, a WebFetch domain, or a Codex command prefix) on the agent, under the person
who clicked it. Every worker later started on that person's tasks for that agent starts
with their rules: Claude Code gets them as allow rules, Codex as execpolicy prefix rules
in its private home. Other people's tasks, and other agents, never get them.

Rules live on the agent's board in the beta document store, one document per rule,
keyed by the person's hash then the rule's, so listing a person's rules is one key range
and saving the same rule twice keeps one document.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from omnigent.errors import ErrorCode, OmnigentError
from omnigent.factory.skill_docs import is_revision_conflict, is_store_error
from omnigent.omni_agents import agent_block

if TYPE_CHECKING:
    from omnigent.entities import Conversation
    from omnigent.factory.runtime import FactoryRuntime
    from omnigent.stores import ConversationStore

_logger = logging.getLogger(__name__)

KIND = "standing_approval"
ID_PREFIX = "sa_"
_VERSION = 1
_PAGE = 200
#: Most rules one person keeps on one agent; a worker's launch reads them all.
MAX_RULES_PER_PERSON = 200

Harness = Literal["claude", "codex"]
HARNESSES: tuple[str, ...] = ("claude", "codex")

# Names Claude Code accepts in an allow rule, MCP tools included. No parentheses or
# spaces, so a stored name can't widen into a rule with its own specifier.
_TOOL = re.compile(r"[A-Za-z0-9_.:-]{1,128}")
_HOST = re.compile(r"[a-z0-9.-]{1,253}|\[[0-9a-f:.]{2,45}\]")
_PREFIX_PARTS_MAX = 16
_PREFIX_PART_MAX = 256
_HEX32 = re.compile(r"[0-9a-f]{32}")


@dataclass(frozen=True)
class StandingApproval:
    """One saved rule. ``rule`` is ``{"type": "tool" | "domain" | "command_prefix", ...}``."""

    id: str
    agent_id: str
    owner: str
    harness: str
    rule: dict[str, Any]
    label: str
    created_at: int
    created_from_session_id: str | None

    def to_response(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "object": "standing_approval",
            "agent_id": self.agent_id,
            "owner": self.owner,
            "harness": self.harness,
            "rule": dict(self.rule),
            "label": self.label,
            "created_at": self.created_at,
            "created_from_session_id": self.created_from_session_id,
        }


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:32]


def _invalid(message: str) -> OmnigentError:
    return OmnigentError(message, code=ErrorCode.INVALID_INPUT)


def normalized_rule(harness: str, rule: Mapping[str, Any]) -> dict[str, Any]:
    """*rule* in its stored shape, or :class:`OmnigentError` when it isn't one we apply."""
    if harness not in HARNESSES:
        raise _invalid("A standing approval is for Claude Code or Codex")
    kind = rule.get("type")
    if kind == "tool" and harness == "claude":
        tool = rule.get("tool")
        if isinstance(tool, str) and _TOOL.fullmatch(tool):
            return {"type": "tool", "tool": tool}
    elif kind == "domain" and harness == "claude":
        domain = rule.get("domain")
        if rule.get("tool", "WebFetch") == "WebFetch" and isinstance(domain, str):
            domain = domain.lower()
            if _HOST.fullmatch(domain):
                return {"type": "domain", "tool": "WebFetch", "domain": domain}
    elif kind == "command_prefix" and harness == "codex":
        command = rule.get("command")
        if (
            isinstance(command, list | tuple)
            and 0 < len(command) <= _PREFIX_PARTS_MAX
            and all(
                isinstance(part, str) and 0 < len(part) <= _PREFIX_PART_MAX and part.isprintable()
                for part in command
            )
        ):
            return {"type": "command_prefix", "command": list(command)}
    raise _invalid("That isn't a rule the harness offered")


def rule_label(rule: Mapping[str, Any]) -> str:
    """What the rule allows, in a few words, e.g. ``"WebFetch on github.com"``."""
    if rule["type"] == "domain":
        return f"WebFetch on {rule['domain']}"
    if rule["type"] == "command_prefix":
        return f"Commands starting with `{' '.join(rule['command'])}`"
    return f"Any {rule['tool']} call"


def rule_kind(rule: Mapping[str, Any]) -> str:
    """The scope a prompt names for the rule, e.g. ``"Bash"`` or ``"WebFetch(domain:x.com)"``."""
    if rule["type"] == "domain":
        return f"WebFetch(domain:{rule['domain']})"
    if rule["type"] == "command_prefix":
        return " ".join(rule["command"])
    return str(rule["tool"])


def _rule_hash(harness: str, rule: Mapping[str, Any]) -> str:
    return _hash(json.dumps({"harness": harness, "rule": rule}, sort_keys=True))


def _key(owner: str, harness: str, rule: Mapping[str, Any]) -> str:
    return f"{_hash(owner)}:{_rule_hash(harness, rule)}"


def _id_for_key(key: str) -> str:
    return ID_PREFIX + key.replace(":", "")


def _key_for_id(approval_id: str) -> str | None:
    digits = approval_id.removeprefix(ID_PREFIX)
    if not approval_id.startswith(ID_PREFIX) or len(digits) != 64:
        return None
    owner, rule = digits[:32], digits[32:]
    if not (_HEX32.fullmatch(owner) and _HEX32.fullmatch(rule)):
        return None
    return f"{owner}:{rule}"


def _approval(agent_id: str, key: str, payload: Mapping[str, Any]) -> StandingApproval | None:
    """The stored rule, or ``None`` for a damaged or foreign document."""
    owner, harness, rule = payload.get("owner"), payload.get("harness"), payload.get("rule")
    if not (isinstance(owner, str) and isinstance(harness, str) and isinstance(rule, dict)):
        return None
    try:
        rule = normalized_rule(harness, rule)
    except OmnigentError:
        return None
    if _key(owner, harness, rule) != key:
        return None
    created_at = payload.get("created_at")
    session_id = payload.get("created_from_session_id")
    label = payload.get("label")
    return StandingApproval(
        id=_id_for_key(key),
        agent_id=agent_id,
        owner=owner,
        harness=harness,
        rule=rule,
        label=label if isinstance(label, str) and label else rule_label(rule),
        created_at=created_at if isinstance(created_at, int) else 0,
        created_from_session_id=session_id if isinstance(session_id, str) else None,
    )


def _agent_active(factory: FactoryRuntime, agent_id: str) -> bool:
    project = factory.project(agent_id, refresh_gate=False)
    return (
        project is not None
        and agent_block(project.config) is not None
        and factory.project_active(project)
    )


def _docs(factory: FactoryRuntime, agent_id: str, prefix: str = "") -> Iterator[Any]:
    after: str | None = None
    while True:
        page = factory.beta.list_docs(agent_id, KIND, prefix=prefix, after=after, limit=_PAGE)
        yield from page.items
        if page.next_cursor is None:
            return
        after = page.next_cursor


def list_rules(
    factory: FactoryRuntime, agent_id: str, owner: str | None = None
) -> list[StandingApproval]:
    """*owner*'s rules on the agent, or everyone's for ``None``, oldest first. No access check."""
    if not _agent_active(factory, agent_id):
        return []
    prefix = f"{_hash(owner)}:" if owner is not None else ""
    found = [
        approval
        for doc in _docs(factory, agent_id, prefix)
        if (approval := _approval(agent_id, doc.key, doc.payload)) is not None
        and (owner is None or approval.owner == owner)
    ]
    return sorted(found, key=lambda approval: (approval.created_at, approval.id))


def save_rule(
    factory: FactoryRuntime,
    agent_id: str,
    owner: str,
    harness: str,
    rule: Mapping[str, Any],
    *,
    session_id: str | None = None,
) -> StandingApproval:
    """Save *rule* for *owner* on the agent, or return the one already saved. No access check."""
    stored = normalized_rule(harness, rule)
    if not _agent_active(factory, agent_id):
        raise OmnigentError("Agent not found", code=ErrorCode.NOT_FOUND)
    key = _key(owner, harness, stored)
    existing = factory.beta.get_doc(agent_id, KIND, key)
    if existing is not None and (found := _approval(agent_id, key, existing.payload)):
        return found
    if len(list_rules(factory, agent_id, owner)) >= MAX_RULES_PER_PERSON:
        raise OmnigentError(
            "You have too many standing approvals on this agent; revoke some first",
            code=ErrorCode.CONFLICT,
        )
    payload = {
        "v": _VERSION,
        "owner": owner,
        "harness": harness,
        "rule": stored,
        "label": rule_label(stored),
        "created_at": int(time.time()),
        "created_from_session_id": session_id,
    }
    try:
        factory.beta.put_doc(agent_id, KIND, key, payload, insert_only=True)
    except ValueError as error:
        if not is_revision_conflict(error):
            if is_store_error(error):
                raise OmnigentError(
                    f"Couldn't save the standing approval: {error}", code=ErrorCode.CONFLICT
                ) from error
            raise
    saved = factory.beta.get_doc(agent_id, KIND, key)
    approval = _approval(agent_id, key, saved.payload) if saved is not None else None
    if approval is None:
        raise OmnigentError("The standing approval was revoked meanwhile", code=ErrorCode.CONFLICT)
    return approval


def get_rule(factory: FactoryRuntime, agent_id: str, approval_id: str) -> StandingApproval | None:
    key = _key_for_id(approval_id)
    if key is None or not _agent_active(factory, agent_id):
        return None
    doc = factory.beta.get_doc(agent_id, KIND, key)
    return _approval(agent_id, key, doc.payload) if doc is not None else None


def revoke_rule(factory: FactoryRuntime, agent_id: str, approval_id: str) -> bool:
    """Delete the rule; whether it existed. No access check. Running workers keep it."""
    key = _key_for_id(approval_id)
    if key is None or not _agent_active(factory, agent_id):
        return False
    return factory.beta.delete_doc(agent_id, KIND, key)


# ── Saving from a prompt's answer ──────────────────────────────────────────


def offered_rule(params: Mapping[str, Any] | None) -> tuple[str, dict[str, Any]] | None:
    """The ``(harness, rule)`` a published prompt offered to remember, or ``None``.

    Read from the card the server published, never from the answer, so a client can't
    name a rule the harness didn't offer.
    """
    if not isinstance(params, Mapping):
        return None
    scope = params.get("remember_scope")
    if isinstance(scope, Mapping) and isinstance(scope.get("tool"), str):
        host = scope.get("host")
        if scope["tool"] == "WebFetch" and isinstance(host, str) and host:
            return "claude", {"type": "domain", "tool": "WebFetch", "domain": host}
        return "claude", {"type": "tool", "tool": scope["tool"]}
    from omnigent.server.routes._codex_elicitation import (
        _CODEX_COMMAND_EXECUTION_REQUEST_APPROVAL_METHOD,
    )

    amendment = params.get("execpolicy_amendment")
    if (
        params.get("phase") == "codex_command_approval"
        and params.get("codex_method") == _CODEX_COMMAND_EXECUTION_REQUEST_APPROVAL_METHOD
        and isinstance(amendment, list)
    ):
        return "codex", {"type": "command_prefix", "command": amendment}
    return None


def worker_person(factory: FactoryRuntime, conversation: Conversation) -> tuple[str, str] | None:
    """``(agent_id, person)`` when *conversation* works one person's task on an agent."""
    from omnigent.omni_agents.scope import worker_scope

    scope = worker_scope(factory, conversation)
    if scope is None or scope.person.person is None:
        return None
    return scope.person.project_id, scope.person.person


def save_from_answer(
    factory: FactoryRuntime,
    conversation: Conversation,
    pending_event: Mapping[str, Any] | None,
    data: Mapping[str, Any],
    *,
    user_id: str | None,
) -> StandingApproval | None:
    """Save the rule an accepted "Don't ask again" on a task worker's prompt offered.

    ``None`` when the answer didn't ask to remember, the card offered no rule, or the
    session isn't a worker on a person's task.
    """
    content = data.get("content")
    if not user_id or data.get("action") != "accept" or not isinstance(content, Mapping):
        return None
    if content.get("remember") is not True:
        return None
    offered = offered_rule((pending_event or {}).get("params"))
    if offered is None:
        return None
    worker = worker_person(factory, conversation)
    if worker is None:
        return None
    harness, rule = offered
    return save_rule(factory, worker[0], user_id, harness, rule, session_id=conversation.id)


def covers_prompt(
    approval: StandingApproval,
    prompt_harness: str,
    prompt_rule: Mapping[str, Any],
    session_person: tuple[str, str] | None,
) -> bool:
    """Whether *approval* allows a prompt that offers *prompt_rule*, and nothing wider.

    *session_person* is the ``(agent_id, person)`` the prompt's session works for, from
    :func:`worker_person`. A tool-wide rule covers every call of its tool, a WebFetch
    domain rule only that domain, and a command prefix only that exact prefix, so a
    prompt the rule would allow only in part keeps waiting.
    """
    if session_person != (approval.agent_id, approval.owner) or prompt_harness != approval.harness:
        return False
    rule = approval.rule
    if rule["type"] == "tool":
        return (
            prompt_rule.get("type") in ("tool", "domain")
            and prompt_rule.get("tool") == rule["tool"]
        )
    return dict(prompt_rule) == dict(rule)


def covered_prompts(
    factory: FactoryRuntime,
    conversation_store: ConversationStore,
    approval: StandingApproval,
    *,
    exclude: tuple[str, str],
) -> list[tuple[str, str]]:
    """The ``(session_id, elicitation_id)`` prompts still waiting that *approval* allows.

    Read from this replica's pending index, as the task rows are. Only plain approve or
    deny prompts count, as a form or question can't be answered by the rule.
    """
    from omnigent.factory.task_approvals import plain_yes_no
    from omnigent.runtime import pending_elicitations

    found: list[tuple[str, str]] = []
    for session_id in pending_elicitations.pending_session_ids():
        # Only the prompts a rule could cover need their session's links read.
        candidates = []
        for event in pending_elicitations.snapshot_for(session_id):
            elicitation_id = event.get("elicitation_id")
            if not isinstance(elicitation_id, str) or (session_id, elicitation_id) == exclude:
                continue
            offered = offered_rule(event.get("params"))
            if offered is not None and plain_yes_no(event):
                candidates.append((elicitation_id, *offered))
        if not candidates:
            continue
        conversation = conversation_store.get_conversation(session_id)
        if conversation is None:
            continue
        person = worker_person(factory, conversation)
        found.extend(
            (session_id, elicitation_id)
            for elicitation_id, harness, prompt_rule in candidates
            if covers_prompt(approval, harness, prompt_rule, person)
        )
    return found


# ── Applying them at launch ────────────────────────────────────────────────


def rules_for_session(
    factory: FactoryRuntime, conversation: Conversation
) -> list[StandingApproval]:
    """The rules a worker starts with: its task's person's, on its agent."""
    worker = worker_person(factory, conversation)
    if worker is None:
        return []
    return list_rules(factory, worker[0], worker[1])


def claude_allow_rules(rules: Sequence[Mapping[str, Any]]) -> tuple[str, ...]:
    """Claude Code ``--allowedTools`` entries for the Claude rules in *rules*.

    Takes response shapes (from the launch fetch) and re-validates each one, so a
    malformed entry is dropped rather than passed to Claude.
    """
    found: list[str] = []
    for entry in rules:
        try:
            rule = normalized_rule(str(entry.get("harness")), entry.get("rule") or {})
        except (OmnigentError, AttributeError):
            continue
        if rule["type"] == "tool":
            found.append(rule["tool"])
        elif rule["type"] == "domain":
            found.append(f"WebFetch(domain:{rule['domain']})")
    return tuple(dict.fromkeys(found))


def codex_prefix_rules(rules: Sequence[Mapping[str, Any]]) -> tuple[tuple[str, ...], ...]:
    """The Codex command prefixes in *rules*, re-validated as :func:`claude_allow_rules` does."""
    found: list[tuple[str, ...]] = []
    for entry in rules:
        try:
            rule = normalized_rule(str(entry.get("harness")), entry.get("rule") or {})
        except (OmnigentError, AttributeError):
            continue
        if rule["type"] == "command_prefix":
            found.append(tuple(rule["command"]))
    return tuple(dict.fromkeys(found))
