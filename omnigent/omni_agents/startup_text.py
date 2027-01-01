"""The layers an Omni Agent session's startup text is built from, in the order they win.

Startup text is assembled from five layers, always in :class:`StartupLayer` order, each
under its canonical heading. Earlier layers win when two disagree: identity and hard
rules, then the agent's active goals, its mandate, the index of its skills, and last the
memory index and the preferences of the person the session works for.

The always-loaded guidance (the identity layer) has a hard budget,
:data:`ALWAYS_LOADED_GUIDANCE_MAX_CHARS`; :func:`measure_startup_text` checks it and the
layer order, and a CI test runs it over every guidance string the package ships.
"""

from __future__ import annotations

import enum
import itertools
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Protocol

from omnigent.omni_agents.memory import PREFERENCES_MAX_CHARS

#: The hard cap on always-loaded guidance, in characters.
ALWAYS_LOADED_GUIDANCE_MAX_CHARS = 6_000
#: Active goals stay a short grounding block (roughly 300-500 tokens).
GOALS_MAX_CHARS = 2_000
#: The mandate's soft target; :mod:`omnigent.omni_agents.mandate_edits` reports overruns.
MANDATE_TARGET_TOKENS = 1_500
SKILL_INDEX_MAX_CHARS = 1_500


class StartupLayer(enum.IntEnum):
    """A startup-text layer; its value is its position, so earlier layers win."""

    IDENTITY_AND_HARD_RULES = 1
    ACTIVE_GOALS = 2
    AGENT_MANDATE = 3
    SKILL_INDEX = 4
    MEMORY_AND_PREFERENCES = 5

    @property
    def heading(self) -> str:
        return LAYER_HEADINGS[self]


LAYER_HEADINGS: dict[StartupLayer, str] = {
    StartupLayer.IDENTITY_AND_HARD_RULES: "## Identity & Rules",
    StartupLayer.ACTIVE_GOALS: "## Active Goals",
    StartupLayer.AGENT_MANDATE: "## Agent Mandate",
    StartupLayer.SKILL_INDEX: "## Skills",
    StartupLayer.MEMORY_AND_PREFERENCES: "## Memory & Preferences",
}
_LAYER_BY_HEADING = {heading: layer for layer, heading in LAYER_HEADINGS.items()}

_FENCE = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})")
_TOP_HEADING = re.compile(r"^(#{1,2})(?=[ \t])")


class StartupBudgetExceededError(ValueError):
    """The always-loaded guidance is over :data:`ALWAYS_LOADED_GUIDANCE_MAX_CHARS`."""


class StartupLayerOrderError(ValueError):
    """Startup text has a layer out of :class:`StartupLayer` order, or twice."""


@dataclass(frozen=True)
class ActiveGoal:
    """One active goal as the startup text shows it."""

    goal_id: str
    title: str
    success_criteria: str | None = None
    progress: str | None = None
    target_date: str | None = None


class GoalsContextProvider(Protocol):
    """Where the active-goals layer comes from, e.g. the goals store.

    ``person`` is who the session works for, so their personal goals can join the
    agent's shared ones; ``None`` means only the agent's shared goals.
    """

    def active_goals(self, agent_id: str, *, person: str | None) -> Sequence[ActiveGoal]: ...


@dataclass(frozen=True)
class StartupContext:
    """The text of each layer; ``None`` or blank leaves that layer out."""

    identity_and_hard_rules: str | None = None
    active_goals: str | None = None
    agent_mandate: str | None = None
    skill_index: str | None = None
    memory_and_preferences: str | None = None

    def layers(self) -> list[tuple[StartupLayer, str]]:
        """The non-blank layers, in :class:`StartupLayer` order."""
        texts = {
            StartupLayer.IDENTITY_AND_HARD_RULES: self.identity_and_hard_rules,
            StartupLayer.ACTIVE_GOALS: self.active_goals,
            StartupLayer.AGENT_MANDATE: self.agent_mandate,
            StartupLayer.SKILL_INDEX: self.skill_index,
            StartupLayer.MEMORY_AND_PREFERENCES: self.memory_and_preferences,
        }
        return [
            (layer, text.strip()) for layer, text in sorted(texts.items()) if text and text.strip()
        ]


def _scan_fences(lines: Sequence[str]) -> tuple[set[int], str | None]:
    """The indexes of *lines* inside a fenced code block, its fence lines included, and
    the fence still open after the last line, if any."""
    fenced: set[int] = set()
    fence: str | None = None
    for index, line in enumerate(lines):
        match = _FENCE.match(line)
        if fence is None and match is None:
            continue
        fenced.add(index)
        if fence is None:
            fence = match.group(1) if match else None
        elif match and match.group(1)[0] == fence[0] and len(match.group(1)) >= len(fence):
            fence = None
    return fenced, fence


def fenced_lines(lines: Sequence[str]) -> set[int]:
    """The indexes of *lines* inside a fenced code block, its fence lines included."""
    return _scan_fences(lines)[0]


def _nested(body: str) -> str:
    """*body* made safe to sit under a layer heading.

    Its level-1 and level-2 headings are demoted below the layer headings, so a mandate
    section titled "Skills" can't pass for the skill layer, and a code fence it leaves
    open is closed, so it can't swallow the headings of the layers after it.
    """
    lines = body.split("\n")
    fenced, open_fence = _scan_fences(lines)
    nested = [
        "###" + line.lstrip("#") if n not in fenced and _TOP_HEADING.match(line) else line
        for n, line in enumerate(lines)
    ]
    if open_fence is not None:
        nested.append(open_fence)
    return "\n".join(nested)


def assemble_startup_text(ctx: StartupContext) -> str:
    """Every present layer of *ctx*, in :class:`StartupLayer` order, under its heading."""
    sections = [f"{layer.heading}\n\n{_nested(text)}" for layer, text in ctx.layers()]
    return "\n\n".join(sections) + "\n" if sections else ""


def _goal_entry(goal: ActiveGoal) -> str:
    parts = [f"- {goal.title} (goal {goal.goal_id})"]
    if goal.success_criteria:
        parts.append(f"  - Done when: {goal.success_criteria}")
    if goal.progress:
        parts.append(f"  - Progress: {goal.progress}")
    if goal.target_date:
        parts.append(f"  - Target: {goal.target_date}")
    return "\n".join(parts)


def _more_goals(count: int) -> str:
    return f"- ...and {count} more active goals"


def render_active_goals(goals: Iterable[ActiveGoal], *, max_chars: int = GOALS_MAX_CHARS) -> str:
    """*goals* as the active-goals layer: whole goals only, within *max_chars*, and a
    count of the ones left out."""
    goals = list(goals)
    kept: list[str] = []
    for index, goal in enumerate(goals):
        entry = _goal_entry(goal)
        after = len(goals) - index - 1
        reserve = len(_more_goals(after)) + 1 if after else 0
        if len("\n".join([*kept, entry])) + reserve > max_chars:
            kept.append(_more_goals(len(goals) - index))
            break
        kept.append(entry)
    return "\n".join(kept)


def render_skill_index(
    skills: Iterable[tuple[str, str]], *, max_chars: int = SKILL_INDEX_MAX_CHARS
) -> str:
    """``(name, description)`` pairs as the skill-index layer, within *max_chars*.

    A skill that doesn't fit is still named, without its description, so it stays
    loadable; the full description is in the skill itself.
    """
    lines: list[str] = []
    for name, description in skills:
        full = f"- `{name}`: {' '.join(description.split())}"
        line = full if len("\n".join([*lines, full])) <= max_chars else f"- `{name}`"
        lines.append(line)
    return "\n".join(lines)


@dataclass(frozen=True)
class StartupBudgetReport:
    """What :func:`measure_startup_text` found."""

    total_chars: int
    #: Each layer found, in the order it appeared, with its body's length.
    layer_chars: dict[StartupLayer, int] = field(default_factory=dict)
    order: tuple[StartupLayer, ...] = ()
    order_ok: bool = True
    problems: tuple[str, ...] = ()

    @property
    def guidance_chars(self) -> int:
        return self.layer_chars.get(StartupLayer.IDENTITY_AND_HARD_RULES, 0)

    @property
    def guidance_over_budget(self) -> bool:
        return self.guidance_chars > ALWAYS_LOADED_GUIDANCE_MAX_CHARS

    @property
    def ok(self) -> bool:
        return self.order_ok and not self.guidance_over_budget


_SOFT_CAPS = {
    StartupLayer.ACTIVE_GOALS: GOALS_MAX_CHARS,
    StartupLayer.SKILL_INDEX: SKILL_INDEX_MAX_CHARS,
    StartupLayer.MEMORY_AND_PREFERENCES: PREFERENCES_MAX_CHARS,
}


def _split_layers(text: str) -> list[tuple[StartupLayer, str]]:
    found: list[tuple[StartupLayer, list[str]]] = []
    lines = text.split("\n")
    fenced = fenced_lines(lines)
    for n, line in enumerate(lines):
        layer = None if n in fenced else _LAYER_BY_HEADING.get(line.rstrip())
        if layer is not None:
            found.append((layer, []))
        elif found:
            found[-1][1].append(line)
    return [(layer, "\n".join(body).strip()) for layer, body in found]


def measure_startup_text(text: str, *, enforce: bool = False) -> StartupBudgetReport:
    """Check *text*'s layer order and its always-loaded guidance against the budget.

    Soft caps on goals, the skill index and preferences are reported as problems but
    never raise; assembly trims those layers.

    :raises StartupBudgetExceededError: With *enforce*, when the identity layer is over
        :data:`ALWAYS_LOADED_GUIDANCE_MAX_CHARS`.
    :raises StartupLayerOrderError: With *enforce*, when a layer is out of order or
        repeated.
    """
    layers = _split_layers(text)
    order = tuple(layer for layer, _ in layers)
    order_ok = all(a < b for a, b in itertools.pairwise(order))
    layer_chars = {layer: len(body) for layer, body in layers}
    order_problem = "layers out of order or repeated: " + " -> ".join(x.name for x in order)
    guidance = layer_chars.get(StartupLayer.IDENTITY_AND_HARD_RULES, 0)
    budget_problem = (
        f"always-loaded guidance is {guidance:,} chars, over {ALWAYS_LOADED_GUIDANCE_MAX_CHARS:,}"
    )
    problems: list[str] = []
    if not order_ok:
        problems.append(order_problem)
    if guidance > ALWAYS_LOADED_GUIDANCE_MAX_CHARS:
        problems.append(budget_problem)
    for layer, cap in _SOFT_CAPS.items():
        if layer_chars.get(layer, 0) > cap:
            problems.append(f"{layer.name} is {layer_chars[layer]:,} chars, over {cap:,}")
    report = StartupBudgetReport(
        total_chars=len(text),
        layer_chars=layer_chars,
        order=order,
        order_ok=order_ok,
        problems=tuple(problems),
    )
    if enforce:
        if report.guidance_over_budget:
            raise StartupBudgetExceededError(budget_problem)
        if not order_ok:
            raise StartupLayerOrderError(order_problem)
    return report
