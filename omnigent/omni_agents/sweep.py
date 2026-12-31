"""The standard 15-minute sweep of every connected source.

A sweep is made only when it's asked for: by the person, by a job that covers their
sources, or by an agent whose stated purpose is watching them (the ``omni-new-agent`` and
``omni-standing-jobs`` skills). The server never adds one on its own.
"""

from __future__ import annotations

SWEEP_RRULE = "FREQ=MINUTELY;INTERVAL=15"
SWEEP_PROMPT = (
    "Check my connected sources for work that is new since the last run and needs me. "
    'Each new item is its own task. With nothing new, say "Nothing new."'
)
