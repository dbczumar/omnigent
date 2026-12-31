"""The model and effort an agent's sessions start on when nobody picked one.

Omni, the agents people create, their task workers and their automation runs
all belong to an agent's project. Left alone, such a session runs whatever its
harness falls back to, which can be an older, lighter model with no effort set.
So the first time one launches on a host, it is pinned to the strongest model
that host's harness offers, at Medium effort. Both land on the session itself,
so the composer shows them, and a person can still pick anything else.

The strongest model comes from the host's own model list, ranked by what the
rows say about capability (family and version), never by a fixed id. Claude
Code only picks among the models it names as a default (a family alias such as
``opus``, or the row it marks as its own default): a picker can also list newer
models the organization hasn't made a default, and those may bill somewhere a
session can't run.

Once one of an agent's sessions answers, its model is known to work, so the
agent's next runs and workers start on it wherever their host lists it.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from typing import TYPE_CHECKING, Any, TypedDict

if TYPE_CHECKING:
    from omnigent.stores.conversation_store import Conversation, ConversationStore
    from omnigent.stores.project_store import Project

_logger = logging.getLogger(__name__)

#: The effort an agent's session starts on when none was picked.
DEFAULT_AGENT_EFFORT = "medium"
#: Marks a session whose defaults were applied, so they're applied only once.
DEFAULTS_APPLIED_LABEL_KEY = "omni_agent.launch_defaults"
#: The label's value: applied under the current pick rule.
DEFAULTS_APPLIED = "2"
#: The label's value once a person picked "Default": the launch keeps it.
DEFAULTS_DEFAULT_PICKED = "default"
#: Applied under the earlier rule, which took a Claude host's newest listed
#: model even when nothing named it a default. Such a pick is moved once.
_LEGACY_DEFAULTS_APPLIED = "1"


class _LaunchDefaultUpdates(TypedDict, total=False):
    reasoning_effort: str
    model_override: str


# Lighter variants never win over a full model, whatever their version.
_LIGHTWEIGHT_TOKENS = frozenset({"haiku", "mini", "nano", "lite", "flash", "small", "spark"})
# Claude families from strongest. Fable stays opt-in, as in the Claude launch
# defaults, so it is only chosen when the host offers nothing else.
_FAMILY_RANK = {"opus": 3, "sonnet": 2, "haiku": 1, "fable": 0}
_UNKNOWN_FAMILY_RANK = 2

_project_reader: Callable[[str], Project | None] | None = None


def register_project_reader(reader: Callable[[str], Project | None] | None) -> None:
    """Let the launch path read a session's project, whoever owns it.

    :param reader: Returns the project with an id, or ``None``; ``None`` turns
        the defaults off, as when Factory isn't configured.
    """
    global _project_reader
    _project_reader = reader


def _tokens(text: str) -> list[str]:
    return [token for token in re.split(r"[^a-z0-9.]+", text.lower()) if token]


def _version(tokens: Iterable[str]) -> tuple[int, ...]:
    """The model's version, e.g. ``(5, 5)`` for ``claude-opus-5-5`` or ``gpt-5.5``."""
    numbers: list[int] = []
    for token in tokens:
        for part in token.split("."):
            if part.isdigit() and len(part) < 6:  # skip date stamps like 20251001
                numbers.append(int(part))
    return tuple(numbers)


def _rank(row: Mapping[str, Any]) -> tuple[bool, int, tuple[int, ...], bool, bool]:
    name = " ".join(
        str(row.get(key) or "") for key in ("id", "model", "displayName") if row.get(key)
    )
    tokens = _tokens(name)
    family = next((_FAMILY_RANK[token] for token in tokens if token in _FAMILY_RANK), None)
    concrete = _tokens(str(row.get("model") or row.get("id") or ""))
    return (
        not any(token in _LIGHTWEIGHT_TOKENS for token in tokens),
        _UNKNOWN_FAMILY_RANK if family is None else family,
        _version(concrete),
        # A concrete row over its 1M-context or "follow the default" alias.
        not (str(row.get("id")).lower().endswith("[1m]") or row.get("id") == "default"),
        row.get("isDefault") is True,
    )


def strongest_model(options: Iterable[Any]) -> str | None:
    """The id of the strongest model in a host's model-options rows.

    Full models beat lighter variants, then the stronger family, then the newer
    version; the harness's own default breaks a tie.

    :param options: Rows as ``GET /v1/hosts/{id}/harnesses/{h}/model-options``
        returns them, e.g. ``{"id": "opus", "model": "claude-opus-5-5"}``.
    :returns: The winning row's ``id`` (what the model picker stores), or
        ``None`` when there are no usable rows.
    """
    rows = [
        row
        for row in options
        if isinstance(row, Mapping) and isinstance(row.get("id"), str) and row["id"]
    ]
    if not rows:
        return None
    return str(max(rows, key=_rank)["id"])


def read_project(project_id: str | None) -> Project | None:
    """The project with *project_id*, whoever owns it; ``None`` when it can't be read."""
    reader = _project_reader
    if project_id is None or reader is None:
        return None
    try:
        return reader(project_id)
    except Exception:
        _logger.debug("project read failed for %s", project_id, exc_info=True)
        return None


def is_agent_project_id(project_id: str | None) -> bool:
    """Whether *project_id* is an agent's project; ``False`` when it can't be read."""
    from omnigent.omni_agents.automations import is_agent_project

    return is_agent_project(read_project(project_id))


def saved_for_project(project_id: str | None) -> tuple[str | None, str | None]:
    """The model and effort saved for an agent project, as a launch reads them."""
    return saved_launch_defaults(read_project(project_id))


def _is_agent_session(conv: Conversation) -> bool:
    return conv.parent_conversation_id is None and is_agent_project_id(conv.project_id)


def saved_launch_defaults(project: Any) -> tuple[str | None, str | None]:
    """The model and effort an agent's owner saved as its defaults, from its project config.

    Both are ``None`` when unset. They live at the top of the project's config, the
    keys the board's session defaults use, so workers read them through the same path.
    """
    config = getattr(project, "config", None)
    if not isinstance(config, Mapping):
        return None, None
    model, effort = config.get("model"), config.get("effort")
    return (
        model if isinstance(model, str) and model else None,
        effort if isinstance(effort, str) and effort else None,
    )


def default_effort(harness: str, saved: str | None = None) -> str | None:
    """The saved effort when *harness* takes it, else Medium when it does, else ``None``."""
    from omnigent.util.reasoning_effort import efforts_for_harness

    levels = efforts_for_harness(harness) or ()
    if saved is not None and saved in levels:
        return saved
    return DEFAULT_AGENT_EFFORT if DEFAULT_AGENT_EFFORT in levels else None


def _names_a_default(row: Mapping[str, Any]) -> bool:
    from omnigent.models.claude_model_vocabulary import CLAUDE_MODEL_ALIASES

    return row.get("isDefault") is True or str(row.get("id") or "").lower() in (
        CLAUDE_MODEL_ALIASES
    )


#: The out-of-budget model a session already fell back from, so it falls back once.
BUDGET_FALLBACK_LABEL_KEY = "omni_agent.budget_fallback"
#: The model the budget fallback moved a session to, so undoing it never undoes a later pick.
BUDGET_FALLBACK_TARGET_LABEL_KEY = "omni_agent.budget_fallback_target"

#: How long a model whose budget ran out is passed over on its host.
BUDGET_EXHAUSTED_SKIP_S = 6 * 60 * 60
# (host id, harness, lowercased model) -> monotonic time it was seen out of budget.
_budget_exhausted: dict[tuple[str, str, str], float] = {}
# Refusals are noted from worker threads while turn-ended hooks clear them.
_budget_lock = threading.Lock()


def note_budget_exhausted(
    host_id: str | None,
    harness: str | None,
    model: str | None,
    *,
    failed_ago_s: float = 0.0,
) -> None:
    """Remember that *model*'s budget ran out on *host_id*, so sessions there skip it.

    :param failed_ago_s: How long ago the failure happened. The skip window runs
        from the failure, not from this call, so a reconnect doesn't extend it.
    """
    if host_id and harness and model:
        with _budget_lock:
            _budget_exhausted[(host_id, harness, model.lower())] = time.monotonic() - failed_ago_s


def _route_id(model: str) -> str:
    return model.strip().lower().removesuffix("[1m]")


def clear_budget_exhausted(host_id: str | None, models: Iterable[str]) -> bool:
    """Forget that *models* ran out of budget on *host_id*: a turn just answered on one.

    Ids are compared whole, so an answer on one catalog's route doesn't clear another's.

    :returns: Whether a mark was cleared.
    """
    ids = {_route_id(model) for model in models if model}
    if not host_id or not ids:
        return False
    with _budget_lock:
        cleared = [e for e in _budget_exhausted if e[0] == host_id and _route_id(e[2]) in ids]
        for entry in cleared:
            del _budget_exhausted[entry]
    return bool(cleared)


def _has_budget_marks(host_id: str | None) -> bool:
    with _budget_lock:
        return any(key[0] == host_id for key in _budget_exhausted)


def same_model(a: str, b: str, rows: Iterable[Any] = ()) -> bool:
    """Whether model ids *a* and *b* name one model, an alias through the host's *rows*.

    Two gateway routes are one model only when their whole ids match: another
    catalog's route of the same model bills elsewhere. An id without a catalog
    matches any route of its model.
    """

    def spellings(model: str) -> set[str]:
        found = {_route_id(model)}
        for row in rows:
            if isinstance(row, Mapping) and _route_id(str(row.get("id") or "")) in found:
                found.add(_route_id(str(row.get("model") or "")))
        return {spelling for spelling in found if spelling}

    for x in spellings(a):
        for y in spellings(b):
            if x == y:
                return True
            if (x.count(".") < 2 or y.count(".") < 2) and _model_key(x) == _model_key(y):
                return True
    return False


# 'Budget "name" has reached its limit', quoted either way or not at all.
_REFUSED_BUDGET = re.compile(
    r"\bbudget\s+(?:[\"'`](?P<quoted>[^\"'`]+)[\"'`]|(?P<bare>[\w.-]+))\s+(?:\([^)]*\)\s*)?has\b",
    re.IGNORECASE,
)
# A Claude model id, bare or as a gateway route ("catalog.schema.claude-..."). A
# match must name a model family, so "claude-code" isn't taken for a model.
_REFUSED_MODEL = re.compile(r"\b(?:[a-z0-9_]+\.)*claude-[a-z0-9-]*[a-z0-9]", re.IGNORECASE)
_MODEL_FAMILIES = frozenset(_FAMILY_RANK)


def refused_budget(text: str | None) -> str | None:
    """The budget a gateway refusal names, e.g. ``"shared"``, or ``None`` when it names none."""
    found = _REFUSED_BUDGET.search(text or "")
    return (found.group("quoted") or found.group("bare")) if found else None


def _budget_token(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def attribute_budget_refusal(
    text: str | None, model: str | None, rows: Iterable[Any] = ()
) -> tuple[str | None, bool]:
    """Which model a budget refusal is about, and whether that is certain.

    A gateway refusal names a budget, which can be another route's or a shared
    one, so it says nothing certain about the session's model unless it names
    the model or the budget its route bills to (the route's catalog, or its
    catalog and schema). Only a certain model is passed over host-wide; an
    uncertain one only moves the refused session.

    :param text: The gateway's refusal text.
    :param model: The session's model.
    :param rows: The host's model rows, so an alias such as ``"opus"`` matches
        the model it runs.
    :returns: The model refused (a model the text names, else *model*), and
        whether the text ties the refusal to it.
    """
    text = text or ""
    budget = _REFUSED_BUDGET.search(text)
    rest = text if budget is None else text[: budget.start()] + text[budget.end() :]
    named = next(
        (
            match.group(0)
            for match in _REFUSED_MODEL.finditer(rest)
            if _MODEL_FAMILIES & set(re.split(r"[^a-z]+", match.group(0).lower()))
        ),
        None,
    )
    if named is not None:
        # The session's own spelling, when it's the same model, is the one skipped.
        rows = list(rows)
        same = model is not None and same_model(named, model, rows)
        return (model if same else named), True
    if budget is None or model is None:
        return model, False
    name = _budget_token(budget.group("quoted") or budget.group("bare") or "")
    parts = model.split(".")
    if len(parts) < 3 or not name:
        return model, False
    return model, name in {_budget_token(parts[0]), _budget_token(".".join(parts[:2]))}


def budget_exhausted_models(host_id: str | None, harness: str | None) -> frozenset[str]:
    """The models of *harness* recently seen out of budget on *host_id*, lowercased."""
    if not host_id or not harness:
        return frozenset()
    cutoff = time.monotonic() - BUDGET_EXHAUSTED_SKIP_S
    with _budget_lock:
        for key in [key for key, seen in _budget_exhausted.items() if seen < cutoff]:
            del _budget_exhausted[key]
        return frozenset(
            model for host, kind, model in _budget_exhausted if host == host_id and kind == harness
        )


def is_budget_exhausted(host_id: str | None, harness: str | None, model: str | None) -> bool:
    """Whether *model* was recently seen out of budget on *host_id* for *harness*."""
    return bool(model) and model.lower() in budget_exhausted_models(host_id, harness)


def budget_refused_at(
    host_id: str | None, harness: str | None, project_id: str | None, model: str | None
) -> float | None:
    """Unix time *model* was last refused for budget on the host or in the agent, if recently."""
    if not model:
        return None
    key = model.lower()
    seen = agent_spent_since(project_id).get(key)
    if key in budget_exhausted_models(host_id, harness):
        with _budget_lock:
            on_host = _budget_exhausted.get((host_id or "", harness or "", key))
        if on_host is not None and (seen is None or on_host > seen):
            seen = on_host
    return None if seen is None else time.time() - (time.monotonic() - seen)


#: How long a model that never answered a run is passed over on its host. Much
#: shorter than the budget skip, so one bad minute doesn't drop a model for good.
UNRESPONSIVE_SKIP_S = 30 * 60
# (host id, harness, lowercased model) -> monotonic time it was seen unresponsive.
_unresponsive: dict[tuple[str, str, str], float] = {}


def note_model_unresponsive(host_id: str | None, harness: str | None, model: str | None) -> None:
    """Remember that *model* never answered on *host_id*, so launches there pass it over."""
    if host_id and harness and model:
        _unresponsive[(host_id, harness, model.lower())] = time.monotonic()


def skipped_models(host_id: str | None, harness: str | None) -> frozenset[str]:
    """The models a launch on *host_id* passes over: out of budget, or recently unresponsive."""
    if not host_id or not harness:
        return frozenset()
    cutoff = time.monotonic() - UNRESPONSIVE_SKIP_S
    for key in [key for key, seen in _unresponsive.items() if seen < cutoff]:
        del _unresponsive[key]
    unresponsive = frozenset(
        model for host, kind, model in _unresponsive if host == host_id and kind == harness
    )
    return budget_exhausted_models(host_id, harness) | unresponsive


#: How long the model an agent last answered on is preferred for its new sessions.
ANSWERED_MODEL_TTL_S = 24 * 60 * 60
# Agent project id -> (concrete model a session there last answered on, monotonic time).
# A host can list a newer model it can't serve; one the agent's chat just answered on
# is known to work, so its runs and workers start there too.
_answered_models: dict[str, tuple[str, float]] = {}


def note_model_answered(project_id: str | None, model: str | None) -> None:
    """Remember that a session in agent project *project_id* just answered on *model*."""
    if project_id and model:
        _answered_models[project_id] = (_model_key(model), time.monotonic())


def answered_model(project_id: str | None) -> str | None:
    """The model an agent's session last answered on, lowercased, or ``None``."""
    entry = _answered_models.get(project_id) if project_id else None
    if entry is None:
        return None
    model, seen = entry
    if time.monotonic() - seen > ANSWERED_MODEL_TTL_S:
        _answered_models.pop(project_id or "", None)
        return None
    return model


# Agent project id -> {lowercased model: monotonic time a session there was refused on it}.
# A refusal that doesn't name its model isn't passed over host-wide, as it may be about a
# budget the model doesn't bill to; the agent's own sessions bill as the refused one did,
# so its new sessions and runs pass the model over until one answers on it.
_agent_spent: dict[str, dict[str, float]] = {}


def note_agent_budget_refusal(project_id: str | None, model: str | None) -> None:
    """Remember that a session of agent project *project_id* was refused on *model* for budget."""
    if project_id and model:
        with _budget_lock:
            _agent_spent.setdefault(project_id, {})[model.lower()] = time.monotonic()


def agent_spent_models(project_id: str | None) -> frozenset[str]:
    """The models an agent's sessions were recently refused on for budget, lowercased."""
    return frozenset(agent_spent_since(project_id))


def agent_spent_since(project_id: str | None) -> dict[str, float]:
    """Each model an agent's sessions were recently refused on, with when (monotonic)."""
    if not project_id:
        return {}
    cutoff = time.monotonic() - BUDGET_EXHAUSTED_SKIP_S
    with _budget_lock:
        spent = _agent_spent.get(project_id)
        if not spent:
            return {}
        for model in [model for model, seen in spent.items() if seen < cutoff]:
            del spent[model]
        return dict(spent)


def _forget_agent_spent(project_id: str | None, models: Iterable[str]) -> None:
    if not project_id:
        return
    ids = {_route_id(model) for model in models if model}
    with _budget_lock:
        spent = _agent_spent.get(project_id)
        for model in [model for model in spent or () if _route_id(model) in ids]:
            del spent[model]


def _answered_row(rows: list[Any], model: str | None, skip: frozenset[str]) -> str | None:
    """The id of the host's row that runs *model*, unless it's skipped."""
    if model is None:
        return None
    matches = [
        row
        for row in rows
        if isinstance(row, Mapping)
        and isinstance(row.get("id"), str)
        and row["id"]
        and _model_key(str(row.get("model") or row["id"])) == model
        and not _is_exhausted(row, skip)
    ]
    return str(max(matches, key=_rank)["id"]) if matches else None


def is_model_spent(rows: Iterable[Any], model: str, skip: frozenset[str]) -> bool:
    """Whether *model* runs a row the host skips, so a pick must move off it.

    A row the host lists under the alias's own id decides for the alias. Otherwise
    a family alias such as ``"opus"`` runs the newest row of its family, and a
    concrete id counts as spent when any row naming it is.

    :param rows: The host's model-options rows for the harness.
    :param model: A concrete id or a family alias, in any case.
    :param skip: Lowercased models to pass over.
    """
    from omnigent.models.claude_model_vocabulary import claude_model_alias

    if not skip:
        return False
    if model.lower() in skip:
        return True
    # A suffixed alias such as "opus[1m]" names the same family as "opus".
    key = _model_key(model)
    mappings = [row for row in rows if isinstance(row, Mapping)]
    # A row the host lists under the alias's own id decides for the alias.
    own = [row for row in mappings if row.get("id") and _model_key(str(row["id"])) == key]
    if own:
        return any(_is_exhausted(row, skip) for row in own)
    concrete = [
        row
        for row in mappings
        if any(row.get(k) and _model_key(str(row[k])) == key for k in ("id", "model"))
    ]
    if concrete:
        return any(_is_exhausted(row, skip) for row in concrete)
    # Otherwise the alias runs the newest row of its family.
    family = [
        row
        for row in mappings
        if claude_model_alias(str(row.get("model") or row.get("id") or ""), env={}) == key
    ]
    return bool(family) and _is_exhausted(max(family, key=_rank), skip)


def _is_exhausted(row: Mapping[str, Any], skip: frozenset[str]) -> bool:
    # A family alias such as "opus" runs its concrete model, so either name counts.
    names = [str(row.get(key) or "").lower() for key in ("id", "model")]
    if any(name in skip for name in names):
        return True
    # A skipped id without a catalog names its model on every route, as same_model does.
    uncatalogued = {_model_key(model) for model in skip if "." not in model}
    return any(name and _model_key(name) in uncatalogued for name in names)


def pick_default_model(
    harness: str, rows: Iterable[Any], *, skip: frozenset[str] = frozenset()
) -> str | None:
    """The model an agent's session of *harness* starts on, from the host's rows.

    :param harness: E.g. ``"claude-native"``.
    :param rows: The host's model-options rows for *harness*.
    :param skip: Lowercased models to pass over, such as ones out of budget.
    :returns: The row id, or ``None`` to leave the harness on its own default.
    """
    rows = [row for row in rows if isinstance(row, Mapping)]
    usable = [row for row in rows if not _is_exhausted(row, skip)]
    if harness.startswith("claude"):
        named = [row for row in usable if _names_a_default(row)]
        # With every named default out of budget, the harness's own default would
        # be one of them, so the strongest model left runs instead.
        if named or not any(_names_a_default(row) for row in rows if row not in usable):
            full = [row for row in usable if _is_full(row)]
            # A lightweight default such as Haiku gives way to a full model the host
            # serves with budget left: agents start on the strongest model offered.
            if named and not _is_full(max(named, key=_rank)) and full:
                return _settled_full_model(full)
            usable = named
        else:
            # The fallback after a budget stop never reaches a version nothing names
            # a default: it may bill to a separate budget the organization keeps off
            # defaults, and a newer version spends faster. Opus 5.5 running out goes
            # to Sonnet 5.5, not Opus 5.6; with nothing else left, the session stays
            # and the person picks.
            usable = [row for row in usable if not _is_opt_in_version(row, rows)]
        # Claude Code runs a Claude model best: another vendor's model it also
        # lists (its rank only guessed) runs only when no full Claude model can.
        claude_full = [row for row in usable if _is_full(row) and _is_full_claude(row)]
        if claude_full:
            usable = claude_full
    return strongest_model(usable)


def _is_opt_in_version(row: Mapping[str, Any], rows: list[Mapping[str, Any]]) -> bool:
    """Whether *row* is a newer version of a family the host also lists an older one of
    (see :func:`_settled_full_model`).

    A row with no version in its name, such as a ``-latest`` id, is compared with nothing:
    it can't be told older or newer than a numbered one.
    """
    family = _claude_family(row)
    version = _rank(row)[2]
    if family is None or not version:
        return False
    return any(
        _claude_family(other) == family and _rank(other)[2] and _rank(other)[2] < version
        for other in rows
    )


def _claude_family(row: Mapping[str, Any]) -> str | None:
    """The row's Claude family, e.g. ``"opus"``, or ``None`` for another vendor's model."""
    name = " ".join(str(row.get(key) or "") for key in ("id", "model", "displayName"))
    return next((token for token in _tokens(name) if token in _FAMILY_RANK), None)


# Fable stays opt-in, so it doesn't count here.
_FULL_CLAUDE_FAMILIES = frozenset({"opus", "sonnet"})


def _is_full_claude(row: Mapping[str, Any]) -> bool:
    name = " ".join(str(row.get(key) or "") for key in ("id", "model", "displayName"))
    return any(token in _FULL_CLAUDE_FAMILIES for token in _tokens(name))


def _names_claude(text: str) -> bool:
    return any(token in _FAMILY_RANK or token.startswith("claude") for token in _tokens(text))


def _is_full(row: Mapping[str, Any]) -> bool:
    return isinstance(row.get("id"), str) and bool(row["id"]) and _rank(row)[0]


def _settled_full_model(rows: list[Mapping[str, Any]]) -> str:
    """The strongest family's earliest listed version among *rows*.

    No default names any of them, and a version newer than another of its family
    is one the host's organization hasn't made a default yet (it may bill
    somewhere a session can't run), so it stays opt-in.
    """
    family = max(_rank(row)[1] for row in rows)
    in_family = [row for row in rows if _rank(row)[1] == family]
    oldest = min(_rank(row)[2] for row in in_family)
    return str(max((row for row in in_family if _rank(row)[2] == oldest), key=_rank)["id"])


async def _usable_rows(harness: str, model_options: Callable[[str], Any]) -> list[Any]:
    from omnigent.models.model_override import validate_model_override

    def usable(row: Any) -> bool:
        try:
            validate_model_override(str(row.get("id") or ""))
        except (AttributeError, ValueError):
            return False
        return True

    return [row for row in await model_options(harness) or () if usable(row)]


def _listed_id(rows: list[Any], model: str) -> str | None:
    """The id to pin for *model* among the host's *rows*, or ``None`` when no row runs it.

    *model* itself when a row lists it exactly, so a saved alias or route keeps its
    spelling. Otherwise the same model under another spelling counts, such as a bare id
    for a gateway route (see :func:`same_model`). Among those, a row whose 1M-context
    marker matches *model* wins, whatever order the host lists them in.
    """
    usable = [row for row in rows if isinstance(row, Mapping) and row.get("id")]
    if any(model in (str(row["id"]), str(row.get("model") or "")) for row in usable):
        return model
    matches: list[tuple[str, str]] = []
    for row in usable:
        for spelling in (str(row["id"]), str(row.get("model") or "")):
            if spelling and same_model(model, spelling, usable):
                matches.append((str(row["id"]), spelling))
                break
    if not matches:
        return None
    wanted = "[1m]" in model
    return next(
        (row_id for row_id, spelling in matches if ("[1m]" in spelling) == wanted),
        matches[0][0],
    )


def launch_effort(
    harness: str, model: str | None, saved_model: str | None, saved_effort: str | None
) -> str | None:
    """The effort a launch on *model* pins: the saved one when it goes with the saved model."""
    goes_with_saved = saved_model is None or (model is not None and same_model(model, saved_model))
    return default_effort(harness, saved=saved_effort if goes_with_saved else None)


def cli_states_configured_default(rows: Iterable[Any]) -> bool:
    """Whether the host's CLI runs a default the user configured, per its catalog rows.

    :param rows: The host's model-options rows for one harness.
    """
    from omnigent.models.model_catalog_store import (
        CONFIGURED_DEFAULT_KEY,
        CONFIGURED_HIDDEN_DEFAULT_KEY,
    )

    return any(
        isinstance(row, Mapping)
        and (
            row.get(CONFIGURED_DEFAULT_KEY) is True
            or isinstance(row.get(CONFIGURED_HIDDEN_DEFAULT_KEY), str)
        )
        for row in rows
    )


async def default_model(
    harness: str,
    model_options: Callable[[str], Any],
    *,
    host_id: str | None = None,
    proven: str | None = None,
    saved: str | None = None,
    avoid: Iterable[str] = (),
) -> str | None:
    """The strongest launchable model the host lists for *harness*, or ``None``.

    :param model_options: Awaitable factory returning the host's rows for a harness.
    :param host_id: The host, so a model recently out of budget there is skipped.
    :param proven: A concrete model known to answer (see :func:`answered_model`);
        it wins when the host lists it.
    :param saved: The model the agent's owner saved as its default. It wins only when
        the host lists it, so a retired pick or another harness's model doesn't fail
        the launch; while the host lists nothing yet, the usual retry applies.
    :param avoid: Models to pass over for this session only, such as the one its
        turn was just refused on.
    """
    try:
        rows = await _usable_rows(harness, model_options)
        listed = _listed_id(rows, saved) if saved is not None else None
        if listed is not None:
            return listed
        skip = skipped_models(host_id, harness) | {model.lower() for model in avoid}
        if harness.startswith("claude") and proven is not None and not _names_claude(proven):
            # An agent's answer on another vendor's model (a fallback, or another
            # harness's session) doesn't make it a Claude session's start.
            proven = None
        return _answered_row(rows, proven, skip) or pick_default_model(harness, rows, skip=skip)
    except Exception:
        _logger.debug("model options unavailable for %s", harness, exc_info=True)
        return None


async def apply_agent_launch_defaults(
    conv: Conversation,
    conversation_store: ConversationStore,
    harness: str | None,
    model_options: Callable[[str], Any],
    *,
    after_harness_switch: bool = False,
) -> None:
    """Pin an agent's session to the strongest model at Medium, once.

    Only fills what is unset, so a model or effort someone picked stays,
    "Default" included. The session is marked only once it has a model; a
    session marked but left with none that nobody chose (a harness switch drops
    the model, and the new harness's host may not list its models in time) is
    pinned again, so it never starts on whatever lightweight model the host
    falls back to. Never raises, so it can't fail a launch.

    :param conv: The session about to launch.
    :param conversation_store: Where the pinned values are saved.
    :param harness: The harness the session runs, e.g. ``"claude-native"``.
    :param model_options: Awaitable factory returning the host's rows for a harness.
    :param after_harness_switch: The switch dropped the old harness's model and
        effort, so pin again whatever the mark says.
    """
    try:
        await _apply(conv, conversation_store, harness, model_options, after_harness_switch)
    except Exception:
        _logger.warning("Couldn't apply an agent session's defaults", exc_info=True)


async def _apply(
    conv: Conversation,
    conversation_store: ConversationStore,
    harness: str | None,
    model_options: Callable[[str], Any],
    after_harness_switch: bool,
) -> None:
    import asyncio

    if harness is None:
        return
    mark = conv.labels.get(DEFAULTS_APPLIED_LABEL_KEY)
    if not after_harness_switch and mark == DEFAULTS_DEFAULT_PICKED:
        return
    if not after_harness_switch and mark is not None and conv.model_override is not None:
        await _move_legacy_pick(conv, conversation_store, harness, model_options)
        return
    if not await asyncio.to_thread(_is_agent_session, conv):
        return
    saved_model, saved_effort = await asyncio.to_thread(saved_for_project, conv.project_id)
    model = (
        None
        if conv.model_override is not None
        else await default_model(
            harness,
            model_options,
            host_id=conv.host_id,
            proven=answered_model(conv.project_id),
            saved=saved_model,
        )
    )
    # A saved effort goes with the saved model; on another model it may not be offered.
    effort = launch_effort(harness, model, saved_model, saved_effort)

    def write() -> _LaunchDefaultUpdates:
        # Re-read: a pick made while the host listed its models wins.
        fresh = conversation_store.get_conversation(conv.id)
        if fresh is None:
            return {}
        updates: _LaunchDefaultUpdates = {}
        if fresh.reasoning_effort is None and effort is not None:
            updates["reasoning_effort"] = effort
        if fresh.model_override is None and model is not None:
            updates["model_override"] = model
        settled = fresh.model_override is not None or model is not None
        if not updates and not settled:
            return {}
        conversation_store.update_conversation_with_changes(
            conv.id,
            **updates,
            label_updates={DEFAULTS_APPLIED_LABEL_KEY: DEFAULTS_APPLIED} if settled else None,
        )
        return updates

    updates = await asyncio.to_thread(write)
    if updates:
        _logger.info(
            "Agent session starts on its default model and effort",
            extra={"session_id": conv.id, **updates},
        )


async def resolve_launch_defaults(
    project_id: str | None,
    harness: str,
    model_options: Callable[[str], Any],
    *,
    host_id: str | None,
    saved: tuple[str | None, str | None],
) -> tuple[str | None, str | None]:
    """The model and effort a launch pins for an agent session, given its saved pair.

    The same rules :func:`_apply` follows: the saved model when the host lists it, else
    the host's strongest model; the saved effort when it goes with that model, else Medium.
    Passing the pair in lets a caller compare the defaults from before and after a save.
    """
    saved_model, saved_effort = saved
    model = await default_model(
        harness,
        model_options,
        host_id=host_id,
        proven=answered_model(project_id),
        saved=saved_model,
    )
    effort = launch_effort(harness, model, saved_model, saved_effort)
    return model, effort


async def move_legacy_auto_pick(
    conv: Conversation,
    conversation_store: ConversationStore,
    harness: str | None,
    model_options: Callable[[str], Any],
) -> str | None:
    """Move a session the earlier rule pinned onto the model the current rule picks.

    Only a pick that still equals what the earlier rule chose from the host's
    list moves; a session on any other model, or on Default, keeps it. Runs
    once per session, and never raises.

    :param conv: The session, e.g. one about to take a message.
    :param harness: The harness it runs, e.g. ``"claude-native"``.
    :param model_options: Awaitable factory returning the host's rows for a harness.
    :returns: The model the session moved to, or ``None`` when it didn't move.
    """
    if harness is None:
        return None
    try:
        return await _move_legacy_pick(conv, conversation_store, harness, model_options)
    except Exception:
        _logger.warning("Couldn't move an agent session's earlier default", exc_info=True)
        return None


async def _move_legacy_pick(
    conv: Conversation,
    conversation_store: ConversationStore,
    harness: str,
    model_options: Callable[[str], Any],
) -> str | None:
    import asyncio

    if conv.labels.get(DEFAULTS_APPLIED_LABEL_KEY) != _LEGACY_DEFAULTS_APPLIED:
        return None
    target: str | None = None
    if conv.model_override is not None and harness.startswith("claude"):
        try:
            rows = await _usable_rows(harness, model_options)
        except Exception:
            _logger.debug("model options unavailable for %s", harness, exc_info=True)
            return None
        if not rows:
            return None  # Ask again once the host lists its models.
        earlier, current = strongest_model(rows), pick_default_model(harness, rows)
        if conv.model_override == earlier and current not in (None, earlier):
            target = current

    def write() -> str | None:
        fresh = conversation_store.get_conversation(conv.id)
        if fresh is None or fresh.labels.get(DEFAULTS_APPLIED_LABEL_KEY) != (
            _LEGACY_DEFAULTS_APPLIED
        ):
            return None
        # Re-read: a pick made while the host listed its models wins.
        moved = (
            target if target is not None and fresh.model_override == conv.model_override else None
        )
        if moved is None:
            conversation_store.update_conversation_with_changes(
                conv.id, label_updates={DEFAULTS_APPLIED_LABEL_KEY: DEFAULTS_APPLIED}
            )
        else:
            conversation_store.update_conversation_with_changes(
                conv.id,
                model_override=moved,
                label_updates={DEFAULTS_APPLIED_LABEL_KEY: DEFAULTS_APPLIED},
            )
        return moved

    moved = await asyncio.to_thread(write)
    if moved is not None:
        _logger.info(
            "Agent session moved off a model its host names no default",
            extra={"session_id": conv.id, "model_override": moved},
        )
    return moved


BUDGET_MOVED_MODEL_LABEL_KEY = "omni_agent.budget_moved_model"
"""A model the session was moved to while its pane may still run the old one.

The next message hands it to the pane in-band, then clears it.
"""
BUDGET_MOVED_FROM_LABEL_KEY = "omni_agent.budget_moved_from"
"""The model, out of budget, that a session was moved off. Kept as a record."""
BUDGET_ANSWERED_LABEL_KEY = "omni_agent.budget_answered"
"""When a session last answered on a model marked out of budget, and the model:
``"<unix seconds> <model>"``. A refusal older than it isn't re-noted on a restart."""
BUDGET_SPENT_MODEL_LABEL_KEY = "omni_agent.budget_spent_model"
"""The model a session's last budget refusal named for certain, so a restarted
server skips it on the host again. Unset when the refusal was uncertain."""


def note_budget_refusal(
    conv: Conversation,
    conversation_store: ConversationStore | None,
    harness: str | None,
    refusal: str | None,
    rows: Iterable[Any] = (),
) -> bool:
    """Record a budget refusal of *conv*'s turn. Blocking; never raises.

    A model the refusal ties itself to is passed over on the session's host and
    kept on the session for a restart; an uncertain one is recorded nowhere.

    :param rows: The host's model rows, to resolve the session's alias.
    :returns: Whether the refusal may be about the session's own model.
    """
    failed = conv.model_override
    blamed, certain = attribute_budget_refusal(refusal, failed, rows)
    if certain:
        note_budget_exhausted(conv.host_id, harness, blamed)
    pending = conv.labels.get(BUDGET_MOVED_MODEL_LABEL_KEY)
    if not certain and pending and pending == failed:
        # The pane still runs the model it moved off; the target hasn't been tried yet.
        note_agent_budget_refusal(conv.project_id, conv.labels.get(BUDGET_MOVED_FROM_LABEL_KEY))
    elif not certain or blamed == failed:
        note_agent_budget_refusal(conv.project_id, failed)
    try:
        if conversation_store is not None and certain and blamed:
            conversation_store.set_labels(conv.id, {BUDGET_SPENT_MODEL_LABEL_KEY: blamed})
        elif conversation_store is not None and BUDGET_SPENT_MODEL_LABEL_KEY in conv.labels:
            conversation_store.delete_label(conv.id, BUDGET_SPENT_MODEL_LABEL_KEY)
        if (
            conversation_store is not None
            and not certain
            and BUDGET_MOVED_FROM_LABEL_KEY in conv.labels
            and not (pending and pending == failed)
        ):
            # Its pane runs the model it moved to, so this refusal came from there: the
            # model it moved off no longer explains the error, and a restart must move it.
            conversation_store.delete_label(conv.id, BUDGET_MOVED_FROM_LABEL_KEY)
    except Exception:
        _logger.warning("Couldn't record session %s's budget refusal", conv.id, exc_info=True)
    return not certain or blamed == failed


async def repin_retired_pick(
    conv: Conversation,
    conversation_store: ConversationStore,
    harness: str | None,
    model_options: Callable[[str], Any],
    retired: str,
) -> str | None:
    """Move an agent's session whose pick its host stopped serving onto the strongest one left.

    The pane already relaunched on its provider's default, which can be a much
    weaker model; the next message hands it the new pick (see
    :data:`BUDGET_MOVED_MODEL_LABEL_KEY`). A pick made since the retirement
    wins. Never raises.

    :param conv: The session whose pick was just retired, e.g. after a relaunch.
    :param harness: The harness it runs, e.g. ``"claude-native"``.
    :param model_options: Awaitable factory returning the host's rows for a harness.
    :param retired: The pick the launch couldn't serve, so it isn't chosen again.
    :returns: The model the session moved to, or ``None`` when it didn't move.
    """
    try:
        return await _repin_retired(conv, conversation_store, harness, model_options, retired)
    except Exception:
        _logger.warning("Couldn't move an agent session off a retired model", exc_info=True)
        return None


async def _repin_retired(
    conv: Conversation,
    conversation_store: ConversationStore,
    harness: str | None,
    model_options: Callable[[str], Any],
    retired: str,
) -> str | None:
    import asyncio

    if harness is None or not await asyncio.to_thread(_is_agent_session, conv):
        return None
    skip = skipped_models(conv.host_id, harness) | {retired.lower()}
    target = pick_default_model(harness, await _usable_rows(harness, model_options), skip=skip)
    if target is None:
        return None

    def write() -> bool:
        fresh = conversation_store.get_conversation(conv.id)
        if fresh is None or fresh.model_override is not None:
            return False
        conversation_store.update_conversation_with_changes(
            conv.id,
            model_override=target,
            label_updates={BUDGET_MOVED_MODEL_LABEL_KEY: target},
        )
        return True

    if not await asyncio.to_thread(write):
        return None
    _logger.info(
        "Agent session moved off a model its host no longer serves",
        extra={"session_id": conv.id, "from_model": retired, "model_override": target},
    )
    return target


def _move_off(
    conversation_store: ConversationStore,
    session_id: str,
    failed: str,
    target: str,
    *,
    pane_may_lag: bool,
) -> bool:
    # Re-read: a pick made while the host listed its models wins.
    fresh = conversation_store.get_conversation(session_id)
    if fresh is None or fresh.model_override != failed:
        return False
    conversation_store.update_conversation_with_changes(session_id, model_override=target)
    labels = {BUDGET_MOVED_FROM_LABEL_KEY: failed}
    if pane_may_lag:
        labels[BUDGET_MOVED_MODEL_LABEL_KEY] = target
    conversation_store.set_labels(session_id, labels)
    return True


async def repin_off_budget_exhausted_model(
    conv: Conversation,
    conversation_store: ConversationStore,
    harness: str | None,
    model_options: Callable[[str], Any],
) -> str | None:
    """Move a session whose last turn ran out of budget onto its harness's default.

    The model a session is pinned to can bill to a budget that's used up; every
    turn on it then fails, whoever picked it. The session moves to the model
    :func:`pick_default_model` picks from the host's list, so its next message
    runs. Never raises.

    :param conv: A session whose last turn failed with ``budget_exhausted``.
    :param harness: The harness it runs, e.g. ``"claude-native"``.
    :param model_options: Awaitable factory returning the host's rows for a harness.
    :returns: The model the session moved to, or ``None`` when it didn't move.
    """
    import asyncio

    failed = conv.model_override
    if harness is None or failed is None:
        return None
    # The harness's own default never moves, so a session already on it
    # stays put while the error from its earlier model is still shown.
    target = await default_model(harness, model_options, host_id=conv.host_id, avoid=(failed,))
    if target is None or target.lower() == failed.lower():
        return None
    try:
        # The caller sends this turn on the new model, so the pane can't lag.
        moved = await asyncio.to_thread(
            _move_off, conversation_store, conv.id, failed, target, pane_may_lag=False
        )
    except Exception:
        _logger.warning("Couldn't move a session off a model out of budget", exc_info=True)
        return None
    if not moved:
        return None
    _logger.info(
        "Session moved off a model whose budget is used up",
        extra={"session_id": conv.id, "model_override": target},
    )
    return target


async def move_sessions_off_budget_exhausted_models(
    sessions: Iterable[Conversation],
    exhausted: Iterable[str],
    conversation_store: ConversationStore,
    harness_of: Callable[[Conversation], str | None],
    model_options: Callable[[str], Any],
    *,
    host_id: str | None = None,
) -> tuple[int, bool]:
    """Move every session pinned to an out-of-budget model onto its harness's default.

    The caller passes only sessions whose own turn was refused: a refusal can name
    a budget the session's model doesn't bill to, so it doesn't move the rest. A
    running pane keeps its model until its next message, which switches it (see
    :data:`BUDGET_MOVED_MODEL_LABEL_KEY`). No turn is resent.
    A session moves to the strongest model left once every refused model is
    passed over; with none left, it stays put. Never raises.

    :param sessions: Candidate sessions, e.g. one host's refused sessions.
    :param exhausted: Model ids whose budget is used up, in any case.
    :param harness_of: Blocking lookup of a session's harness.
    :param model_options: Awaitable factory returning the host's rows for a harness.
    :param host_id: The host the sessions run on, so its out-of-budget picks are skipped.
    :returns: How many sessions moved, and whether every harness's default was read.
    """
    import asyncio

    spent = {model.lower() for model in exhausted}
    targets: dict[str, str | None] = {}
    host_rows: dict[str, list[Any]] = {}
    moved = 0
    read_every_default = True
    for conv in sessions:
        failed = conv.model_override
        if failed is None or failed.lower() not in spent:
            continue
        try:
            harness = await asyncio.to_thread(harness_of, conv)
            if harness is None:
                continue
            if harness not in targets:
                listed = list(await model_options(harness) or ())
                host_rows[harness] = listed

                async def listed_rows(_harness: str, listed: list[Any] = listed) -> list[Any]:
                    return listed

                # A refused session's model is passed over even when its host isn't
                # told to skip it, as after a refusal that didn't name it.
                targets[harness] = await default_model(
                    harness, listed_rows, host_id=host_id, avoid=spent
                )
            named = conv.labels.get(BUDGET_SPENT_MODEL_LABEL_KEY)
            if named and not same_model(named, failed, host_rows[harness]):
                # The refusal named another model, so this one stays, as on a live refusal.
                continue
            target = targets[harness]
            if target is None or target.lower() in spent:
                # A host that listed its models but has none left isn't read again.
                read_every_default = read_every_default and (
                    target is not None or bool(host_rows[harness])
                )
                continue
            if await asyncio.to_thread(
                _move_off, conversation_store, conv.id, failed, target, pane_may_lag=True
            ):
                moved += 1
        except Exception:
            _logger.warning(
                "Couldn't move session %s off a model out of budget", conv.id, exc_info=True
            )
            read_every_default = False
    return moved, read_every_default


# Sessions whose budget fallback is in progress in this process.
_falling_back: set[str] = set()


async def fall_back_from_exhausted_budget(
    conv: Conversation,
    conversation_store: ConversationStore,
    harness: str | None,
    model_options: Callable[[str], Any],
    refusal: str | None = None,
) -> str | None:
    """Move a session whose model ran out of budget to the harness's next default.

    When the refusal ties itself to a model (see :func:`attribute_budget_refusal`),
    that model is recorded for the host, so later picks skip it; otherwise only this
    session moves off its model. A session moves once; a second refusal leaves the
    choice to the person. Its next message hands the pane the new model (see
    :data:`BUDGET_MOVED_MODEL_LABEL_KEY`).
    Never raises.

    :param conv: The session whose turn the gateway refused.
    :param harness: The harness it runs, e.g. ``"claude-native"``.
    :param model_options: Awaitable factory returning the host's rows for a harness.
    :param refusal: The gateway's refusal text.
    :returns: The model the session moved to, or ``None`` when it didn't move.
    """
    try:
        return await _fall_back(conv, conversation_store, harness, model_options, refusal)
    except Exception:
        _logger.warning("Couldn't move an agent session off a model out of budget", exc_info=True)
        return None


async def _fall_back(
    conv: Conversation,
    conversation_store: ConversationStore,
    harness: str | None,
    model_options: Callable[[str], Any],
    refusal: str | None,
) -> str | None:
    import asyncio

    failed = conv.model_override
    if harness is None or failed is None:
        return None
    try:
        rows = await _usable_rows(harness, model_options)
    except Exception:
        _logger.debug("model options unavailable for %s", harness, exc_info=True)
        rows = []
    if not await asyncio.to_thread(
        note_budget_refusal, conv, conversation_store, harness, refusal, rows
    ):
        # The refusal names another model: this session's model isn't the one spent.
        return None
    if BUDGET_FALLBACK_LABEL_KEY in conv.labels or conv.id in _falling_back:
        return None
    # Two refusals reported together must not both move and continue the session.
    _falling_back.add(conv.id)
    try:
        return await _move(conv, conversation_store, harness, model_options, failed)
    finally:
        _falling_back.discard(conv.id)


async def _move(
    conv: Conversation,
    conversation_store: ConversationStore,
    harness: str,
    model_options: Callable[[str], Any],
    failed: str,
) -> str | None:
    import asyncio

    target = await default_model(
        harness,
        model_options,
        host_id=conv.host_id,
        avoid=(failed, *agent_spent_models(conv.project_id)),
    )
    if target is None or target.lower() == failed.lower():
        return None

    def write() -> bool:
        fresh = conversation_store.get_conversation(conv.id)
        # Re-read: a pick made meanwhile, or a fallback already taken, wins.
        if (
            fresh is None
            or fresh.model_override != failed
            or BUDGET_FALLBACK_LABEL_KEY in fresh.labels
        ):
            return False
        conversation_store.update_conversation_with_changes(
            conv.id,
            model_override=target,
            label_updates={
                BUDGET_FALLBACK_LABEL_KEY: failed,
                BUDGET_FALLBACK_TARGET_LABEL_KEY: target,
                BUDGET_MOVED_FROM_LABEL_KEY: failed,
                BUDGET_MOVED_MODEL_LABEL_KEY: target,
            },
        )
        return True

    if not await asyncio.to_thread(write):
        return None
    _logger.info(
        "Agent session moved off a model out of budget",
        extra={"session_id": conv.id, "from_model": failed, "model_override": target},
    )
    return target


def undo_budget_fallback(conversation_store: ConversationStore, session_id: str) -> str | None:
    """Put a session the budget fallback moved back on the model it moved off.

    For a person's retry once that model's budget is back: its next message runs there, and a
    refusal on it may fall back once again, so a fallback that ran out too doesn't hold it. A
    fallback recorded before its target was moves back when the session's last refusal named
    the model it's on. A session on a model picked since the fallback keeps it.

    :returns: The model the session is back on, or ``None`` when it didn't move.
    """
    keys = (BUDGET_FALLBACK_LABEL_KEY, BUDGET_FALLBACK_TARGET_LABEL_KEY)
    conv = conversation_store.get_conversation(
        session_id, label_keys=(*keys, BUDGET_SPENT_MODEL_LABEL_KEY)
    )
    if conv is None or BUDGET_FALLBACK_LABEL_KEY not in conv.labels:
        return None
    original = conv.labels[BUDGET_FALLBACK_LABEL_KEY]
    # Where the fallback went, or, before that was recorded, the model last refused.
    on = conv.labels.get(BUDGET_FALLBACK_TARGET_LABEL_KEY) or conv.labels.get(
        BUDGET_SPENT_MODEL_LABEL_KEY
    )
    current = conv.model_override
    moved = bool(
        original
        and on
        and current
        and current.lower() == on.lower()
        and current.lower() != original.lower()
    )
    if moved:
        assert current is not None
        conversation_store.update_conversation_with_changes(
            session_id,
            model_override=original,
            label_updates={
                # The pane runs the spent model until its next message switches it.
                BUDGET_MOVED_MODEL_LABEL_KEY: original,
                # The error still shown is the model it left's, not the one it's back on.
                BUDGET_SPENT_MODEL_LABEL_KEY: current,
            },
        )
        # The refusal it records was the original model's, whose budget is back.
        conversation_store.delete_label(session_id, BUDGET_MOVED_FROM_LABEL_KEY)
        clear_budget_exhausted(conv.host_id, [original])
    for key in keys:
        if key in conv.labels:
            conversation_store.delete_label(session_id, key)
    return original if moved else None


# Text Claude Code writes in place of a reply when the model call failed.
_CLI_ERROR_REPLY = re.compile(r"\A\s*(?:Please run /login\s*·\s*)?API Error\b")
# Session id -> the reply item last credited, so a later idle (after a model
# switch, say) can't credit the new model with an old reply.
_credited_replies: dict[str, str] = {}
_CREDITED_REPLIES_MAX = 4096


def reset_answered_models() -> None:
    """Forget every recorded answer, as when a server starts."""
    _answered_models.clear()
    with _budget_lock:
        _agent_spent.clear()
    _credited_replies.clear()


def _model_key(model: str) -> str:
    """*model* spelled for comparison: lowercased, without a context marker or catalog prefix."""
    key = model.strip().lower().removesuffix("[1m]")
    at = key.find("claude-")
    return key[at:] if at > 0 else key


def _is_error_reply(text: str) -> bool:
    from omnigent.runner.launch_failure import (
        is_budget_exhausted_reply,
        is_model_endpoint_disabled_error,
        plain_budget_api_error,
    )

    return bool(
        _CLI_ERROR_REPLY.match(text)
        or is_model_endpoint_disabled_error(text)
        or plain_budget_api_error(text) is not None
        # The bridge shows a budget refusal as this plain line in place of the reply.
        or is_budget_exhausted_reply(text)
    )


def _latest_reply(conversation_store: ConversationStore, conversation_id: str) -> Any | None:
    """The newest assistant message after the last user message, or ``None``."""
    from omnigent.entities.conversation import MessageData

    page = conversation_store.list_items(conversation_id, limit=20, order="desc", type="message")
    for item in page.data:
        data = item.data
        if not isinstance(data, MessageData) or data.is_meta:
            continue
        return item if data.role == "assistant" else None
    return None


def note_answered_turn(conversation_store: ConversationStore, conversation_id: str) -> None:
    """Record the model a session answered on, once its turn ended with a reply.

    The model's budget mark on the session's host is cleared, and an agent's
    session also records the model for its agent's next launches.

    Wired as a turn-ended and run-succeeded hook, so it runs on the live-state
    worker and must stay quick. A reply that is Claude Code's own error text
    doesn't count, and each reply is credited once. Never raises.

    :param conversation_store: Where the session is read.
    :param conversation_id: The session whose turn just ended.
    """
    try:
        conv = conversation_store.get_conversation(conversation_id)
        model = None if conv is None else conv.reported_model or conv.model_override
        if conv is None or model is None:
            return
        agent_session = bool(conv.project_id) and _is_agent_session(conv)
        fell_back = BUDGET_FALLBACK_LABEL_KEY in conv.labels
        # Any session's answer clears its host's budget mark and its fallback record;
        # only agents track the rest.
        if not agent_session and not fell_back and not _has_budget_marks(conv.host_id):
            return
        reply = _latest_reply(conversation_store, conversation_id)
        if reply is None or _credited_replies.get(conversation_id) == reply.id:
            return
        from omnigent.server.routes._sessions.helpers import _message_text

        text = _message_text(reply.data.content)
        if not text or _is_error_reply(text):
            return
        if len(_credited_replies) >= _CREDITED_REPLIES_MAX:
            _credited_replies.clear()
        _credited_replies[conversation_id] = reply.id
        # An answer proves the model has budget on this host, whatever a refusal said.
        # The request spells the route when the pane still runs it.
        answered = [model]
        if conv.model_override and _model_key(conv.model_override) == _model_key(model):
            answered.append(conv.model_override)
        if clear_budget_exhausted(conv.host_id, answered):
            # Kept on the session, so a restart doesn't re-note an older refusal.
            conversation_store.set_labels(
                conversation_id, {BUDGET_ANSWERED_LABEL_KEY: f"{int(time.time())} {answered[-1]}"}
            )
        if fell_back:
            # It answered since its fallback, so a later refusal is a new budget stop that
            # may fall back again, not a second refusal in a row that leaves it to the person.
            for key in (BUDGET_FALLBACK_LABEL_KEY, BUDGET_FALLBACK_TARGET_LABEL_KEY):
                conversation_store.delete_label(conversation_id, key)
        if agent_session:
            _forget_agent_spent(conv.project_id, answered)
            note_model_answered(conv.project_id, model)
    except Exception:
        _logger.debug("couldn't record %s's answering model", conversation_id, exc_info=True)
