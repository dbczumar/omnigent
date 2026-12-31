"""E2E: a permission card nobody answered keeps its outcome across a reload.

Approval cards are never persisted, so a refresh sees only the tool call and
its result. When Stop cancelled the prompt, or the prompt expired, the hook's
denial reason in that result is the only trace left; the card used to vanish
on reload, leaving a bare failed tool row.
"""

from __future__ import annotations

import json

import pytest
from playwright.sync_api import Page, expect

from omnigent.native.permission_denials import (
    STOPPED_PERMISSION_REQUEST_REASON,
    UNANSWERED_PERMISSION_REQUEST_REASON,
)

_APPROVAL_CARD = '[data-testid="approval-card"]'


@pytest.mark.timeout(90)
def test_stopped_and_expired_permission_cards_survive_a_reload(
    page: Page,
    seeded_session: tuple[str, str],
) -> None:
    """The cancelled Write card and the expired Bash card come back on refresh."""
    from omnigent.entities import (
        FunctionCallData,
        FunctionCallOutputData,
        MessageData,
        NewConversationItem,
    )
    from tests.e2e_ui.conftest import seed_committed_items

    base_url, session_id = seeded_session

    def _item(response_id: str, type_: str, data: object) -> object:
        return NewConversationItem(type=type_, response_id=response_id, data=data)

    def _gated_call(
        response_id: str, call_id: str, name: str, args: dict, output: str
    ) -> list[object]:
        return [
            _item(
                response_id,
                "function_call",
                FunctionCallData(
                    agent="claude-native-ui",
                    name=name,
                    arguments=json.dumps(args),
                    call_id=call_id,
                ),
            ),
            _item(
                response_id,
                "function_call_output",
                FunctionCallOutputData(call_id=call_id, output=output),
            ),
        ]

    def _user(response_id: str, text: str) -> object:
        return _item(
            response_id,
            "message",
            MessageData(role="user", content=[{"type": "input_text", "text": text}]),
        )

    seed_committed_items(
        session_id,
        [
            _user("resp_stopped", "Write the notes."),
            *_gated_call(
                "resp_stopped",
                "call_write",
                "Write",
                {"file_path": "/tmp/notes.md", "content": "hello"},
                STOPPED_PERMISSION_REQUEST_REASON,
            ),
            _user("resp_expired", "List the files."),
            *_gated_call(
                "resp_expired",
                "call_bash",
                "Bash",
                {"command": "ls"},
                UNANSWERED_PERMISSION_REQUEST_REASON,
            ),
        ],
    )

    page.goto(f"{base_url}/c/{session_id}")
    expect(page.get_by_text("List the files.")).to_be_visible(timeout=30_000)

    cards = page.locator(f'{_APPROVAL_CARD}[data-state="responded"]')
    expect(cards).to_have_count(2, timeout=15_000)
    stopped, expired = cards.nth(0), cards.nth(1)
    expect(stopped).to_contain_text("Write")
    expect(stopped).to_contain_text("Cancelled")
    expect(stopped).not_to_contain_text("Rejected")
    expect(expired).to_contain_text("Bash")
    expect(expired).to_contain_text("Prompt expired")

    page.reload()
    expect(page.get_by_text("List the files.")).to_be_visible(timeout=30_000)
    expect(cards).to_have_count(2, timeout=15_000)
    expect(cards.nth(0)).to_contain_text("Cancelled")


# What Claude Code records when Stop's Escape dismisses its permission prompt
# before the hook's stopped reason reaches it: its own rejection, then the
# interrupt record.
_CLAUDE_REJECTED = (
    "The user doesn't want to proceed with this tool use. The tool use was rejected "
    "(eg. if it was a file edit, the new_string was NOT written to the file). "
    "STOP what you are doing and wait for the user to tell you how to proceed."
)
_CLAUDE_INTERRUPTED = "[Request interrupted by user for tool use]"


@pytest.mark.timeout(90)
def test_cards_a_stop_dismissed_in_claudes_terminal_reload_as_cancelled(
    page: Page,
    seeded_session: tuple[str, str],
) -> None:
    """A stopped Bash card and plan card read Cancelled after a refresh, not gone or rejected."""
    from omnigent.entities import (
        FunctionCallData,
        FunctionCallOutputData,
        MessageData,
        NewConversationItem,
    )
    from tests.e2e_ui.conftest import seed_committed_items

    base_url, session_id = seeded_session

    def _item(response_id: str, type_: str, data: object) -> object:
        return NewConversationItem(type=type_, response_id=response_id, data=data)

    def _user(response_id: str, text: str) -> object:
        return _item(
            response_id,
            "message",
            MessageData(role="user", content=[{"type": "input_text", "text": text}]),
        )

    def _stopped_call(response_id: str, call_id: str, name: str, args: dict) -> list[object]:
        return [
            _item(
                response_id,
                "function_call",
                FunctionCallData(
                    agent="claude-native-ui",
                    name=name,
                    arguments=json.dumps(args),
                    call_id=call_id,
                ),
            ),
            _item(
                response_id,
                "function_call_output",
                FunctionCallOutputData(call_id=call_id, output=_CLAUDE_REJECTED),
            ),
            _user(response_id, _CLAUDE_INTERRUPTED),
        ]

    seed_committed_items(
        session_id,
        [
            _user("resp_bash", "Count the lines."),
            *_stopped_call("resp_bash", "call_bash", "Bash", {"command": "wc -l notes.md"}),
            _user("resp_plan", "Plan the fix."),
            *_stopped_call(
                "resp_plan", "call_plan", "ExitPlanMode", {"plan": "1. Read it\n2. Fix it"}
            ),
            _user("resp_next", "Now just list the files."),
        ],
    )

    cards = page.locator(f'{_APPROVAL_CARD}[data-state="responded"]')

    def _expect_both_cancelled() -> None:
        expect(page.get_by_text("Now just list the files.")).to_be_visible(timeout=30_000)
        expect(cards).to_have_count(2, timeout=15_000)
        bash, plan = cards.nth(0), cards.nth(1)
        expect(bash).to_contain_text("Bash")
        expect(bash).to_contain_text("Cancelled")
        expect(plan).to_contain_text("Cancelled")
        expect(plan).not_to_contain_text("rejected")

    page.goto(f"{base_url}/c/{session_id}")
    _expect_both_cancelled()
    page.reload()
    _expect_both_cancelled()
