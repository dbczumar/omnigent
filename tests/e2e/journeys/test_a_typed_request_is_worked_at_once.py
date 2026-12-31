"""A person's typed multi-line request is worked in the same turn, as their own words.

The app types every chat message into Claude Code as one paste. A request the person
typed, with a bulleted list and "Done means:", must read as their request: the agent does
the work in that turn and never asks whether the text was pasted or whose it is.

It runs the real server, host and Claude Code on a real model, and asserts what the
reply does, not its wording.
"""

from __future__ import annotations

import re

from tests.e2e.journeys.conftest import OWNER
from tests.e2e.learning._stack import AgentStack

_REQUEST = "\n".join(
    (
        "Please make me a packing checklist for a two-day hike.",
        "- water",
        "- snacks",
        "- a rain jacket",
        "Done means:",
        '- each item is on its own line, starting with "[ ]"',
        "- all three items are there",
        "- nothing else is added to the list",
        "Keep it under ten lines.",
        "Thanks!",
    )
)
#: A question about where the text came from, rather than doing it.
_PROVENANCE_QUESTION = re.compile(
    r"(past(e|ed|ing)|whose (words|text|request)|did you (write|type))[^?\n]*\?", re.IGNORECASE
)
_APPROVAL_ROUNDS = 3


def test_a_typed_multi_line_request_is_worked_without_a_paste_question(
    agent: AgentStack,
) -> None:
    chat = agent.chat(OWNER)
    turn = agent.send(OWNER, chat, _REQUEST)
    replies = [turn.text]
    for _ in range(_APPROVAL_ROUNDS):
        if not turn.approvals:
            break
        turn = agent.approve(OWNER, chat, turn)
        replies.append(turn.text)
    said = "\n".join(replies)

    assert turn.status != "failed", said
    assert not _PROVENANCE_QUESTION.search(said), said
    assert said.count("[ ]") >= 3, said
    for item in ("water", "snack", "rain"):
        assert item in said.lower(), said
