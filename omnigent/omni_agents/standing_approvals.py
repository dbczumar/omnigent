"""A person's standing approvals on an Omni Agent.

"Don't ask again" on a task worker's harness prompt saves the rule the harness offered
(a tool, a WebFetch domain, a Bash command, or a command prefix) on the agent, under the
task's person; anyone else's click saves nothing. The person may widen a command to a
prefix of it when they answer. Every worker later started on that person's tasks for
that agent starts with their rules: Claude Code gets them as allow rules, Codex as
execpolicy prefix rules.
Other people's tasks, and other agents, never get them.

What a rule may allow is the person's call: any rule the harness can apply is kept.
Validation only checks that a rule is well formed, so it can't widen into another one.

Rules live in the agent's document store, one document per rule, keyed by the person's
hash then the rule's, so listing a person's rules is one key range and saving the same
rule twice keeps one document.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from omnigent.errors import ErrorCode, OmnigentError
from omnigent.omni_agents.memory import DocStore, StoredDoc
from omnigent.omni_agents.text_patterns import HEX_ID_PATTERN

_logger = logging.getLogger(__name__)

KIND = "standing_approval"
ID_PREFIX = "sa_"
_VERSION = 1
_PAGE = 200
#: Most rules one person keeps on one agent; a worker's launch reads them all.
MAX_RULES_PER_PERSON = 200

#: The Codex app-server method of a command approval prompt.
CODEX_COMMAND_APPROVAL_METHOD = "item/commandExecution/requestApproval"
#: The phase a published Codex command approval card carries.
CODEX_COMMAND_APPROVAL_PHASE = "codex_command_approval"


class Harness(StrEnum):
    CLAUDE = "claude"
    CODEX = "codex"


class RuleType(StrEnum):
    TOOL = "tool"
    DOMAIN = "domain"
    COMMAND = "command"
    COMMAND_PREFIX = "command_prefix"


_RULE_TYPES: dict[Harness, frozenset[RuleType]] = {
    Harness.CLAUDE: frozenset(RuleType),
    Harness.CODEX: frozenset({RuleType.COMMAND_PREFIX}),
}

# Names Claude Code accepts in an allow rule, MCP tools included. No parentheses or
# spaces, so a stored name can't widen into a rule with its own specifier.
_TOOL = re.compile(r"[A-Za-z0-9_.:-]{1,128}")
_HOST = re.compile(r"[a-z0-9.-]{1,253}|\[[0-9a-f:.]{2,45}\]")
_PREFIX_PARTS_MAX = 16
_PART_MAX = 256
_COMMAND_MAX = 1_000


@dataclass(frozen=True)
class StandingApproval:
    """One saved rule; ``rule`` is ``{"type": <RuleType>, ...}``."""

    id: str
    agent_id: str
    owner: str
    harness: Harness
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
            "harness": self.harness.value,
            "rule": dict(self.rule),
            "label": self.label,
            "created_at": self.created_at,
            "created_from_session_id": self.created_from_session_id,
        }


@dataclass(frozen=True)
class WorkerTask:
    """A worker session on one person's task for one agent."""

    agent_id: str
    person: str


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:32]


def _invalid(message: str = "That isn't a rule the harness can apply") -> OmnigentError:
    return OmnigentError(message, code=ErrorCode.INVALID_INPUT)


def _parts(raw: object) -> list[str] | None:
    if not isinstance(raw, list | tuple) or not 0 < len(raw) <= _PREFIX_PARTS_MAX:
        return None
    if not all(
        isinstance(part, str) and 0 < len(part) <= _PART_MAX and part.isprintable() for part in raw
    ):
        return None
    return list(raw)


def _bash_text(raw: object) -> str | None:
    # Claude's ``Bash(...)`` specifier ends at a parenthesis, and ``*`` (or a trailing
    # ``:*``) is its glob and prefix syntax, so none can be stored: an exact command or a
    # prefix must never widen into a pattern.
    if not isinstance(raw, str) or not 0 < len(raw) <= _COMMAND_MAX or not raw.isprintable():
        return None
    return None if any(char in raw for char in "()*") else raw


def normalized_rule(harness: str, rule: Mapping[str, Any]) -> dict[str, Any]:
    """*rule* in its stored shape, or :class:`OmnigentError` when the harness can't apply it."""
    try:
        target = Harness(harness)
        kind = RuleType(rule.get("type"))
    except ValueError:
        raise _invalid() from None
    if kind not in _RULE_TYPES[target]:
        raise _invalid()
    if kind is RuleType.TOOL:
        tool = rule.get("tool")
        if isinstance(tool, str) and _TOOL.fullmatch(tool):
            return {"type": kind.value, "tool": tool}
    elif kind is RuleType.DOMAIN:
        domain = rule.get("domain")
        if rule.get("tool", "WebFetch") == "WebFetch" and isinstance(domain, str):
            if _HOST.fullmatch(domain := domain.lower()):
                return {"type": kind.value, "tool": "WebFetch", "domain": domain}
    elif kind is RuleType.COMMAND:
        command = _bash_text(rule.get("command"))
        if rule.get("tool", "Bash") == "Bash" and command is not None:
            return {"type": kind.value, "tool": "Bash", "command": command}
    else:
        parts = _parts(rule.get("command"))
        if parts is not None and (
            target is Harness.CODEX or _bash_text(" ".join(parts)) is not None
        ):
            return {"type": kind.value, "command": parts}
    raise _invalid()


def rule_label(rule: Mapping[str, Any]) -> str:
    """What the rule allows, in a few words, e.g. ``"WebFetch on github.com"``."""
    kind = RuleType(rule["type"])
    if kind is RuleType.DOMAIN:
        return f"WebFetch on {rule['domain']}"
    if kind is RuleType.COMMAND_PREFIX:
        return f"Commands starting with `{' '.join(rule['command'])}`"
    if kind is RuleType.COMMAND:
        return f"Run `{rule['command']}`"
    return f"Any {rule['tool']} call"


def _key(owner: str, harness: Harness, rule: Mapping[str, Any]) -> str:
    rule_hash = _hash(json.dumps({"harness": harness.value, "rule": rule}, sort_keys=True))
    return f"{_hash(owner)}:{rule_hash}"


def _id_for_key(key: str) -> str:
    return ID_PREFIX + key.replace(":", "")


def _key_for_id(approval_id: str) -> str | None:
    digits = approval_id.removeprefix(ID_PREFIX)
    if not approval_id.startswith(ID_PREFIX) or len(digits) != 64:
        return None
    owner, rule = digits[:32], digits[32:]
    if not (HEX_ID_PATTERN.fullmatch(owner) and HEX_ID_PATTERN.fullmatch(rule)):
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
    target = Harness(harness)
    if _key(owner, target, rule) != key:
        return None
    created_at = payload.get("created_at")
    session_id = payload.get("created_from_session_id")
    return StandingApproval(
        id=_id_for_key(key),
        agent_id=agent_id,
        owner=owner,
        harness=target,
        rule=rule,
        label=rule_label(rule),
        created_at=created_at if isinstance(created_at, int) else 0,
        created_from_session_id=session_id if isinstance(session_id, str) else None,
    )


def _docs(docs: DocStore, agent_id: str, prefix: str) -> Iterator[StoredDoc]:
    after: str | None = None
    while True:
        page = docs.list_docs(agent_id, KIND, prefix=prefix, after=after, limit=_PAGE)
        yield from page.items
        if page.next_cursor is None:
            return
        after = page.next_cursor


def list_rules(docs: DocStore, agent_id: str, owner: str | None = None) -> list[StandingApproval]:
    """*owner*'s rules on the agent, or everyone's for ``None``, oldest first. No access check."""
    prefix = f"{_hash(owner)}:" if owner is not None else ""
    found: list[StandingApproval] = []
    for doc in _docs(docs, agent_id, prefix):
        approval = _approval(agent_id, doc.key, doc.payload)
        if approval is None:
            _logger.warning("Skipping a damaged standing approval %s on %s", doc.key, agent_id)
        elif owner is None or approval.owner == owner:
            found.append(approval)
    return sorted(found, key=lambda approval: (approval.created_at, approval.id))


def save_rule(
    docs: DocStore,
    agent_id: str,
    owner: str,
    harness: str,
    rule: Mapping[str, Any],
    *,
    session_id: str | None = None,
) -> StandingApproval:
    """Save *rule* for *owner* on the agent, or return the one already saved. No access check."""
    stored = normalized_rule(harness, rule)
    target = Harness(harness)
    key = _key(owner, target, stored)
    existing = docs.get_doc(agent_id, KIND, key)
    if existing is not None and (found := _approval(agent_id, key, existing.payload)):
        return found
    if len(list_rules(docs, agent_id, owner)) >= MAX_RULES_PER_PERSON:
        raise OmnigentError(
            "You have too many standing approvals on this agent; revoke some first",
            code=ErrorCode.CONFLICT,
        )
    payload = {
        "v": _VERSION,
        "owner": owner,
        "harness": target.value,
        "rule": stored,
        "created_at": int(docs.now()),
        "created_from_session_id": session_id,
    }
    try:
        # A concurrent save of the same rule leaves one document, so ``False`` is fine.
        docs.put_doc(agent_id, KIND, key, payload, insert_only=True)
    except ValueError as error:
        raise OmnigentError(
            f"Couldn't save the standing approval: {error}", code=ErrorCode.CONFLICT
        ) from error
    saved = docs.get_doc(agent_id, KIND, key)
    approval = _approval(agent_id, key, saved.payload) if saved is not None else None
    if approval is None:
        raise OmnigentError("The standing approval was revoked meanwhile", code=ErrorCode.CONFLICT)
    return approval


def get_rule(docs: DocStore, agent_id: str, approval_id: str) -> StandingApproval | None:
    key = _key_for_id(approval_id)
    if key is None:
        return None
    doc = docs.get_doc(agent_id, KIND, key)
    return _approval(agent_id, key, doc.payload) if doc is not None else None


def revoke_rule(docs: DocStore, agent_id: str, approval_id: str) -> bool:
    """Delete the rule; whether it existed. No access check. Running workers keep it."""
    key = _key_for_id(approval_id)
    return key is not None and docs.delete_doc(agent_id, KIND, key)


# ── Saving from a prompt's answer ──────────────────────────────────────────


def offered_rule(params: Mapping[str, Any] | None) -> tuple[Harness, dict[str, Any]] | None:
    """The ``(harness, rule)`` a published prompt offered to remember, or ``None``.

    Read from the card the server published, never from the answer, so a client can't
    name a rule the harness didn't offer.
    """
    if not isinstance(params, Mapping):
        return None
    scope = params.get("remember_scope")
    if isinstance(scope, Mapping) and isinstance(scope.get("tool"), str):
        host = scope.get("host")
        command = scope.get("command")
        if scope["tool"] == "WebFetch" and isinstance(host, str) and host:
            return Harness.CLAUDE, {"type": "domain", "tool": "WebFetch", "domain": host}
        if scope["tool"] == "Bash" and isinstance(command, str) and command:
            return Harness.CLAUDE, {"type": "command", "tool": "Bash", "command": command}
        return Harness.CLAUDE, {"type": "tool", "tool": scope["tool"]}
    amendment = params.get("execpolicy_amendment")
    if (
        params.get("phase") == CODEX_COMMAND_APPROVAL_PHASE
        and params.get("codex_method") == CODEX_COMMAND_APPROVAL_METHOD
        and isinstance(amendment, list)
    ):
        return Harness.CODEX, {"type": "command_prefix", "command": amendment}
    return None


def widened_rule(rule: Mapping[str, Any], prefix: object) -> dict[str, Any]:
    """*rule* widened to the command *prefix* the person chose, or :class:`OmnigentError`.

    The prefix must start the offered command, so a person widens what they saw.
    """
    parts = _parts(prefix)
    if parts is None:
        raise _invalid("A wider rule is a command prefix, e.g. ['git', 'push']")
    kind = rule.get("type")
    if kind == RuleType.COMMAND:
        offered = str(rule.get("command") or "").split()
    elif kind == RuleType.COMMAND_PREFIX:
        offered = list(rule.get("command") or [])
    else:
        raise _invalid("Only a command can be widened to a prefix")
    if offered[: len(parts)] != parts:
        raise _invalid("A wider rule must start the command it was offered for")
    return {"type": RuleType.COMMAND_PREFIX.value, "command": parts}


def save_from_answer(
    docs: DocStore,
    worker: WorkerTask | None,
    pending_event: Mapping[str, Any] | None,
    data: Mapping[str, Any],
    *,
    user_id: str | None,
    session_id: str | None = None,
) -> StandingApproval | None:
    """Save the rule an accepted "Don't ask again" on a task worker's prompt offered.

    ``content.widen_to`` holds a command prefix when the person chose to widen it.
    ``None`` when the answer didn't ask to remember, the card offered no rule, the
    session isn't a worker on a person's task, or someone other than that person
    answered: a rule is only ever saved for the person whose task the worker runs.
    """
    content = data.get("content")
    if not user_id or data.get("action") != "accept" or not isinstance(content, Mapping):
        return None
    if content.get("remember") is not True or worker is None:
        return None
    if user_id != worker.person:
        _logger.info("Not saving a standing approval answered by someone else's session")
        return None
    offered = offered_rule((pending_event or {}).get("params"))
    if offered is None:
        return None
    harness, rule = offered
    if content.get("widen_to") is not None:
        rule = widened_rule(rule, content["widen_to"])
    return save_rule(docs, worker.agent_id, user_id, harness, rule, session_id=session_id)


# ── Applying them at launch ────────────────────────────────────────────────


def rules_for_session(docs: DocStore, worker: WorkerTask | None) -> list[StandingApproval]:
    """The rules a worker starts with: its task's person's, on its agent."""
    return list_rules(docs, worker.agent_id, worker.person) if worker is not None else []


def _valid(rules: Sequence[Mapping[str, Any]]) -> Iterator[dict[str, Any]]:
    for entry in rules:
        try:
            yield normalized_rule(str(entry.get("harness")), entry.get("rule") or {}) | {
                "harness": str(entry.get("harness"))
            }
        except (OmnigentError, AttributeError):
            continue


def claude_allow_rules(rules: Sequence[Mapping[str, Any]]) -> tuple[str, ...]:
    """Claude Code ``--allowedTools`` entries for the Claude rules in *rules*.

    Takes response shapes (from the launch fetch) and re-validates each one, so a
    malformed entry is dropped rather than passed to Claude.
    """
    found: list[str] = []
    for rule in _valid(rules):
        if rule["harness"] != Harness.CLAUDE:
            continue
        kind = RuleType(rule["type"])
        if kind is RuleType.TOOL:
            found.append(rule["tool"])
        elif kind is RuleType.DOMAIN:
            found.append(f"WebFetch(domain:{rule['domain']})")
        elif kind is RuleType.COMMAND:
            found.append(f"Bash({rule['command']})")
        else:
            found.append(f"Bash({' '.join(rule['command'])}:*)")
    return tuple(dict.fromkeys(found))


def codex_prefix_rules(rules: Sequence[Mapping[str, Any]]) -> tuple[tuple[str, ...], ...]:
    """The Codex command prefixes in *rules*, re-validated as :func:`claude_allow_rules` does."""
    found = [
        tuple(rule["command"])
        for rule in _valid(rules)
        if rule["harness"] == Harness.CODEX and rule["type"] == RuleType.COMMAND_PREFIX
    ]
    return tuple(dict.fromkeys(found))
