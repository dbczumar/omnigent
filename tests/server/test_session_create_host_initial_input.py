"""A create bound to a host saves its first input, like a managed one."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from omnigent.server.schemas import SessionCreateRequest

_INPUT = {
    "type": "message",
    "data": {"role": "user", "content": [{"type": "input_text", "text": "hi"}]},
}


def test_a_host_create_may_carry_its_first_input() -> None:
    body = SessionCreateRequest.model_validate(
        {"agent_id": "agent", "host_id": "host", "initial_input": _INPUT}
    )
    assert body.initial_input is not None


@pytest.mark.parametrize(
    "options",
    [
        # No runner is launched for it, so nothing would deliver the saved input.
        {},
        {"host_id": "host", "initial_items": [_INPUT]},
    ],
    ids=["no-host", "with-initial-items"],
)
def test_a_first_input_nothing_launches_for_is_refused(options: dict[str, Any]) -> None:
    with pytest.raises(ValidationError, match="initial_input requires"):
        SessionCreateRequest.model_validate(
            {"agent_id": "agent", "initial_input": _INPUT, **options}
        )
