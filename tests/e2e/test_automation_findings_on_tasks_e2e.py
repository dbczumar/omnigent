"""Journey case: a watch run's findings show on the Tasks page, each with its trigger and source.

Seed a watch check that lists two items (MATCH lines), with a Slack-style source link on
each. Each item's run answers in one line. Then a judge model, given only the Tasks page's
text, must name both items, their sources and what's next, at 90% or better against the
seeded truth. The case fails on a base without the item-to-task rule and passes with it.

The case belongs to the journey suite. It is skipped until that harness is on this
branch and a judge model is wired to it, so this file adds no model credentials.
"""

from __future__ import annotations

import pytest

JUDGE_THRESHOLD = 0.9


@pytest.mark.skip(
    reason="blocked: the journey harness and a judge model are not on this branch yet"
)
def test_watch_findings_are_named_on_the_tasks_page() -> None:
    raise AssertionError("runs only once the journey harness supplies the judge")
