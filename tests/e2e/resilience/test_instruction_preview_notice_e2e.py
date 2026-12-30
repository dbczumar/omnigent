"""E2E: a running Claude gets the whole of a mandate edit over one hook's cap, with no notice.

Claude Code shows the model only a preview of hook context over its size cap. An update
over that cap reaches a running Claude in several hook pieces, each under the cap, so a
long mandate edit arrives whole. The chat's "may not see all of the updated instructions"
notice is for an update too long even for those pieces, so it must not appear here.

Runs the resilience lab: a real server with Factory on, the real ``omnigent host``
daemon, the real Claude Code TUI and the shared mock model.
"""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import Callable

from omnigent.runtime.project_instructions_notice import (
    HOOK_CONTEXT_CAP_CHARS,
    INSTRUCTIONS_PREVIEW_ONLY_CODE,
)
from tests.e2e.resilience.lab.lab import Lab
from tests.e2e.resilience.test_instruction_edit_reaches_running_claude_e2e import (
    _claude_pids,
    _edit_rules,
    _omni_agent,
    _turn,
    _turn_requests,
)

_RULE = f"Long rule {uuid.uuid4().hex[:8]}: sign replies as Grace."
_TAIL = f"Last step {uuid.uuid4().hex[:8]}: check the release notes."
# Over one hook's cap, so it has to arrive in pieces, and under the edit's own size limit.
_LONG_RULES = "\n".join(
    [_RULE, *(f"Step {n}: check the release notes." for n in range(400)), _TAIL]
)


def _notices(lab: Lab, session_id: str) -> list[dict[str, object]]:
    return [
        item
        for item in lab.items(session_id)
        if INSTRUCTIONS_PREVIEW_ONLY_CODE in json.dumps(item)
    ]


def test_a_running_claude_gets_a_long_mandate_edit_whole_with_no_preview_notice(
    lab_factory: Callable[..., Lab],
) -> None:
    assert len(_LONG_RULES) > HOOK_CONTEXT_CAP_CHARS
    lab = lab_factory(server_env={"OMNIGENT_FEATURES": "factory"})
    agent = _omni_agent(lab)
    session_id = lab.create_session("claude", project_id=agent)
    _turn(lab, session_id)
    claude = _claude_pids(lab)
    assert claude

    _edit_rules(lab, agent, _LONG_RULES)
    # The server pushes the edit to the runner in the background, with no read-back.
    time.sleep(2.0)  # custom-lint: disable=sleep-then-assert -- no read-back
    after = _turn(lab, session_id)
    # The same Claude process answered, and its model saw the edit through its last line.
    assert claude & _claude_pids(lab)
    followed = _turn_requests(lab, after)
    assert followed and all(_RULE in body and _TAIL in body for body in followed)

    # The runner posts the notice in the background while the edited turn runs, so a later
    # turn and a short watch give a late one time to land before checking that none did.
    _turn(lab, session_id)
    deadline = time.monotonic() + 10
    while not _notices(lab, session_id) and time.monotonic() < deadline:
        time.sleep(0.5)  # custom-lint: disable=sleep-then-assert -- watching for a late post
    assert not _notices(lab, session_id)
