"""An Omni Agent task's category: one short label for the kind of work it is.

The agent names it from the work, so the set grows only when a new kind of work shows
up. A name that matches one already on the board, ignoring case and spacing, takes that
spelling, so "on-call" and "On-call" stay one category.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

#: The ticket label that holds a task's category.
CATEGORY_LABEL = "category"

#: The longest category name: it reads as a chip in a Tasks row.
CATEGORY_MAX_CHARS = 40

#: How many of the board's newest tickets name the categories in use. The kinds of work
#: an agent does now show in its recent tasks; a category nothing recent uses can go.
RECENT_TICKETS = 100


def category_key(name: str) -> str:
    """*name* as categories compare: case and spacing ignored."""
    return " ".join(name.split()).casefold()


def ticket_category(labels: Iterable[Mapping[str, Any]]) -> str | None:
    """The category a ticket's labels name, or ``None``."""
    for label in labels:
        if label.get("key") == CATEGORY_LABEL:
            return label.get("value") or None
    return None


def categories_in_use(label_sets: Iterable[Iterable[Mapping[str, Any]]]) -> list[str]:
    """The distinct categories across these tickets' labels, first spelling kept, sorted."""
    seen: dict[str, str] = {}
    for labels in label_sets:
        name = ticket_category(labels)
        if name is not None:
            seen.setdefault(category_key(name), name)
    return sorted(seen.values(), key=str.casefold)


def settled_category(name: str, in_use: Iterable[str]) -> str:
    """*name* with its spacing collapsed, or the spelling of the category it matches."""
    tidy = " ".join(name.split())
    return next((used for used in in_use if category_key(used) == category_key(tidy)), tidy)
