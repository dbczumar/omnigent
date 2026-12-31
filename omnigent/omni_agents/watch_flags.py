"""The tasks the failure watch files about an agent's own chat or standing job.

They are notices for the owner, not work: no coordinator or worker is woken or started
over them, and a person's reply on one just stays there, since the flag closes itself once
what failed works again. Kept apart from the watch so the board's routing can tell them
apart without importing it.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from omnigent.factory.system_actors import WATCH_FLAG_AGENT_ID

__all__ = ["WATCH_FLAG_AGENT_ID", "WATCH_FLAG_LABEL", "is_watch_flag"]

#: On such a task: what it is about, ``chat:<session id>`` or ``job:<task id>``.
WATCH_FLAG_LABEL = "watch-flag"


def is_watch_flag(ticket: Any) -> bool:
    """Whether *ticket* is one of the watch's notices about an agent's own chat or job."""
    labels: Iterable[Mapping[str, Any]] = getattr(ticket, "labels", None) or ()
    return any(label.get("key") == WATCH_FLAG_LABEL for label in labels)
