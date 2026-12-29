"""Ticket priority: the levels a ticket carries, how they're named and how they order.

The stored value is a small integer, ``0`` for none and ``1`` (Urgent) to ``4`` (Low).
APIs and tools name a level in lowercase (``"urgent"``); text for agents and people
capitalizes it (``"Urgent"``). Work is taken Urgent first, then High, Medium, Low and
last the tickets without a priority.
"""

from __future__ import annotations

from typing import Literal

PRIORITY_NONE = 0
PRIORITY_URGENT = 1
PRIORITY_HIGH = 2
PRIORITY_MEDIUM = 3
PRIORITY_LOW = 4

PriorityName = Literal["none", "urgent", "high", "medium", "low"]

PRIORITY_NAMES: dict[int, PriorityName] = {
    PRIORITY_NONE: "none",
    PRIORITY_URGENT: "urgent",
    PRIORITY_HIGH: "high",
    PRIORITY_MEDIUM: "medium",
    PRIORITY_LOW: "low",
}
_LEVELS: dict[str, int] = {name: level for level, name in PRIORITY_NAMES.items()}

#: How long an Urgent ticket may sit idle before the stall check flags it.
URGENT_STALL_MINUTES = 10


def priority_level(value: object) -> int:
    """The stored level for an API value: a level name, any case, or its number.

    :raises ValueError: For anything else.
    """
    if isinstance(value, bool):
        raise ValueError("priority is a level name")
    if isinstance(value, int) and value in PRIORITY_NAMES:
        return value
    if isinstance(value, str) and value.strip().lower() in _LEVELS:
        return _LEVELS[value.strip().lower()]
    raise ValueError("priority is one of none, urgent, high, medium or low")


def priority_name(level: int) -> PriorityName:
    """The API name for a stored level; an unknown stored value reads as none."""
    return PRIORITY_NAMES.get(level, "none")


def priority_title(level: int) -> str | None:
    """The level as text shows it (``"Urgent"``), or ``None`` without a priority."""
    name = priority_name(level)
    return None if name == "none" else name.capitalize()


def priority_rank(level: int) -> int:
    """The level's place in work order: Urgent first, no priority last."""
    return level if level in PRIORITY_NAMES and level != PRIORITY_NONE else len(PRIORITY_NAMES)


#: How a worker paces a ticket at each level; the gates line holds at every level.
_PACE: dict[int, str] = {
    PRIORITY_URGENT: (
        "Start it now, ahead of other work, and work it through to done. Post on the "
        "ticket after each meaningful step. Raise a blocker the moment you hit it, then carry "
        "on with whatever doesn't depend on it."
    ),
    PRIORITY_HIGH: (
        "Take it next, before Medium, Low and unprioritized work, at the normal pace."
    ),
    PRIORITY_MEDIUM: "Work it at the normal pace.",
    PRIORITY_LOW: "Work it at the normal pace; you may batch it with other Low work.",
    PRIORITY_NONE: "Work it at the normal pace, after the prioritized work.",
}
PRIORITY_GATES = (
    "At every level, never skip or shorten a review, test or approval gate, and never go "
    "over the budget."
)


def priority_pace(level: int) -> str:
    """How to pace a ticket at *level*, with the gates that hold at every level."""
    return f"{_PACE.get(level, _PACE[PRIORITY_NONE])} {PRIORITY_GATES}"


def priority_line(level: int) -> str:
    """``"Priority: Urgent\\n\\n"`` for a turn's text, or empty without a priority."""
    title = priority_title(level)
    return f"Priority: {title}\n\n" if title is not None else ""
