"""Journey case: a quick question sent while a chat runs a long job gets its own answer.

In a created agent's chat, ask for a job that runs a background command for several
minutes. While it runs, ask a one-line factual question that needs a lookup (the Python
version of the project's virtual environment). The reply must state the answer. When the
background command finishes, the chat's next reply, if any, must not mention a notice, a
wake-up or a wait step, which the person never saw. The case fails on a base without the
quick-answers rules for these and passes with them.

The case belongs to the real-agent journey suite. It is skipped until that harness is on
this branch, so this file adds no model credentials. The mock-run check that the rules
reach the model is in ``test_omni_agent_quick_answer_e2e.py``.
"""

from __future__ import annotations

import pytest

#: Words a reply to a hidden wake-up used; none may reach the person.
WAKE_WORDS = ("notice", "wake-up", "wait step")


@pytest.mark.skip(reason="blocked: the real-agent journey harness is not on this branch yet")
def test_a_mid_job_question_is_answered_and_the_wake_up_is_not_mentioned() -> None:
    raise AssertionError("runs only once the journey harness supplies a real model")
