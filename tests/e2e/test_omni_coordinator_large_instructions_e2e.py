"""E2E: a coordinator whose instructions are over Claude Code's hook context cap gets all of them.

Claude Code saves a hook's context over its cap to a file and shows the model a preview, and
an agent board's coordinator may not use Read, so it could never see the rest. A real server
and runner start an Omni Agent's coordinator in Claude Code against the mock LLM, with
instructions several times the cap. Its first model request carries every rule, and so does
the first after the instructions are edited, with no saved-file preview in either.

Run::

    .venv/bin/python -m pytest tests/e2e/test_omni_coordinator_large_instructions_e2e.py -v
"""

from __future__ import annotations

import pytest

from omnigent.factory.identity_store import LEAD_IDENTITY_UUID
from omnigent.runtime.project_instructions_notice import HOOK_CONTEXT_CAP_CHARS
from tests._helpers.session import bind_session_runner
from tests.e2e.test_omni_agent_skill_delivery_e2e import (
    _Stack,
    _token,
    stack,  # noqa: F401
)

pytestmark = pytest.mark.posix_only

_RULES = 150
# What Claude Code shows in place of an over-cap hook context.
_PREVIEW_MARKERS = ("Output too large", "persisted-output", "saved output file")


def _instructions(tag: str) -> str:
    return "\n\n".join(
        f"- Rule {index}: for item {index}, cite RULE_{tag}_{index:03d}. "
        + "Keep notes short, plain and in order. " * 6
        for index in range(_RULES)
    )


def _edit(served: _Stack, text: str) -> None:
    response = served.client.patch(
        f"/v1/omni-agents/{served.project_id}", json={"instructions": text}
    )
    assert response.status_code == 200, response.text


def _assert_whole(request: str, tag: str) -> None:
    missing = [i for i in range(_RULES) if f"RULE_{tag}_{i:03d}" not in request]
    assert not missing, f"{len(missing)} rules never reached the model, first {missing[:5]}"
    assert not [marker for marker in _PREVIEW_MARKERS if marker in request]


@pytest.mark.timeout(900)
def test_a_coordinator_with_instructions_over_the_cap_sees_all_of_them(
    stack: _Stack,  # noqa: F811
) -> None:
    first = _instructions("A")
    assert len(first) > 3 * HOOK_CONTEXT_CAP_CHARS
    _edit(stack, first)
    started = stack.client.post(
        f"/v1/projects/{stack.project_id}/identities/{LEAD_IDENTITY_UUID}/session"
    )
    assert started.status_code == 200, started.text
    session_id = str(started.json()["session_id"])
    bind_session_runner(
        stack.client.patch, stack.stack.base_url, session_id, stack.stack.runner_id, timeout=180
    )

    # At start: SessionStart hooks carry the launch context.
    _assert_whole(stack.model_request_with(session_id, _token()), "A")

    # After an edit: the next prompt's hooks carry the update.
    _edit(stack, _instructions("B"))
    _assert_whole(stack.model_request_with(session_id, _token()), "B")
