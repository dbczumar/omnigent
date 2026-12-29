"""Who started a session's live turn, as the server records it for automation review.

The label holds ``"person:<time>"`` when a person's own message started the turn in
their chat with an agent, ``"pending:<time>"`` once any other input has gone to the
session, and ``"other"`` after the turn ends. Only the server writes it.
"""

from __future__ import annotations

TURN_PERSON_STARTED_LABEL_KEY = "omnigent.turn_person_started"

_PERSON = "person"
_PENDING = "pending"
TURN_SOURCE_OTHER = "other"


def person_mark(now: float) -> str:
    """The label value for a turn a person's message started at *now*."""
    return f"{_PERSON}:{now:.3f}"


def pending_mark(now: float) -> str:
    """The label value after a non-person input reached the session at *now*."""
    return f"{_PENDING}:{now:.3f}"


def _parse(value: str | None) -> tuple[str, float] | None:
    if value is None:
        return None
    kind, sep, stamp = value.partition(":")
    if not sep or kind not in (_PERSON, _PENDING):
        return None
    try:
        return kind, float(stamp)
    except ValueError:
        return None


def person_started(value: str | None) -> bool:
    """Whether the label says a person's own message started the live turn."""
    parsed = _parse(value)
    return parsed is not None and parsed[0] == _PERSON


def pending_since(value: str | None) -> float | None:
    """When a non-person input last reached the session, if the label says one did."""
    parsed = _parse(value)
    return parsed[1] if parsed is not None and parsed[0] == _PENDING else None


def marked_at(value: str | None) -> float | None:
    """When a person or pending mark was written, or ``None`` for any other value."""
    parsed = _parse(value)
    return parsed[1] if parsed is not None else None
