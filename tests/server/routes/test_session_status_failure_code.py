"""A relayed failed status is classified with the typed evidence it carries."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from unittest.mock import Mock

import httpx
import pytest

from omnigent.runtime import session_stream
from omnigent.server.routes._sessions import helpers, orchestration
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore

_CLAUDE_BUDGET_TEXT = 'API Error: 403 Budget "example" has reached its limit of $1.'


async def _relay_failed_status(
    store: SqlAlchemyConversationStore, session_id: str, failure_context: dict[str, object]
) -> dict[str, str] | None:
    class StatusStream(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            event = {
                "type": "session.status",
                "status": "failed",
                # What the runner's program-status path sends for a Claude Code 403.
                "error": {"code": "native_turn_error", "message": _CLAUDE_BUDGET_TEXT},
                "failure_context": failure_context,
            }
            yield f"data: {json.dumps(event)}\n\n".encode()
            yield b"data: [DONE]\n\n"

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, stream=StatusStream())),
        base_url="http://runner",
    ) as runner:
        await orchestration._relay_runner_stream_once(session_id, runner, store)
    return helpers._last_task_error_from_labels(store.get_conversation(session_id).labels)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("failure_context", "expected_code"),
    [
        (
            {
                "native_harness": "claude-native",
                "failure_source": "claude_program_status",
                "detail_source": "program_status_error",
                "http_status": 403,
                "native_error_message": _CLAUDE_BUDGET_TEXT,
            },
            "budget_exhausted",
        ),
        # The same text without typed harness evidence stays a generic turn error.
        ({"http_status": 403, "native_error_message": _CLAUDE_BUDGET_TEXT}, "native_turn_error"),
    ],
)
async def test_relayed_failure_is_classified_with_its_failure_context(
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
    failure_context: dict[str, object],
    expected_code: str,
) -> None:
    monkeypatch.setattr(session_stream, "publish", Mock())
    store = SqlAlchemyConversationStore(db_uri)
    session_id = store.create_conversation().id
    try:
        error = await _relay_failed_status(store, session_id, failure_context)
    finally:
        orchestration._relinquish_session_live_state(session_id)
        session_stream.close(session_id)

    assert error is not None
    assert error["code"] == expected_code
