"""Journey case: a standing job's review task reads the pull request without a prompt.

A scheduled run's chat records a task to review a public pull request. The task's worker
starts in the asking mode with the read-only rules, reads the pull request and its diff,
and leaves a draft review. Along the way there's no permission prompt and no question for
the person. Any write it tries (a comment, push or merge) still asks, under Needs you.
The case fails on a base where the worker's reads stop on a prompt and passes with the
read rules.

The case belongs to the journey suite: a real agent, server, host and model, driven
through the app API. It is skipped until that harness is on this branch;
``tests/server/test_worker_reads.py`` covers the same rules without a model.
"""

from __future__ import annotations

import pytest


@pytest.mark.skip(reason="blocked: the journey harness is not on this branch yet")
def test_a_scheduled_runs_review_task_reads_the_pr_without_a_prompt() -> None:
    raise AssertionError("runs only once the journey harness drives a real agent")
