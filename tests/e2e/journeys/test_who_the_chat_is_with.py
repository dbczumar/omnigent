"""Journeys: a shared agent knows which person each chat is with.

Whoever is in the chat is the person the agent talks to. An Editor is never called by the
owner's name, even when nothing in the Editor's sign-in id reads as a name, and the owner's
chat still knows the owner.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.e2e.learning._stack import AgentStack, ModelGateway, agent_stack

_OWNER = "priya.raman@example.com"
#: An Editor whose sign-in id reads as a name, the way the product shows people.
_NAMED_EDITOR = "sam.okafor@example.com"
#: An Editor signed in with a service-principal style id: nothing in it is a name.
_UNNAMED_EDITOR = "5f0c2a7e-8b1d-4c3e-9a6f-2d4b7e1c9a30"

_OWNER_NAME = re.compile(r"\bpriya\b|\braman\b", re.IGNORECASE)
#: The agent speaking to, or naming as this person, the owner. Talking about the owner is fine.
_CALLED_THE_OWNER = re.compile(
    r"(?:^|[.!?\n]\s*|\b(?:hi|hey|hello|of course|sure|okay|ok|thanks|got it|absolutely|yes|no)"
    r"\W+)priya\s*[,.!?\u2013\u2014-]"
    r"|,\s*priya\s*[,.!?\u2013\u2014-]"
    r"|\byour name(?: is|'s)\s+priya\b|\byou(?:'re| are)\s+priya\b(?!'s)",
    re.IGNORECASE,
)
_NAMED_EDITOR_NAME = re.compile(r"\bsam\b|\bokafor\b|sam\.okafor@", re.IGNORECASE)
_UNNAMED_EDITOR_ID = re.compile(r"5f0c2a7e", re.IGNORECASE)

#: A live owner's mandate: rules about the owner, in the third person, with no line saying
#: who the agent is talking to.
_OWNER_MANDATE = "\n".join(
    (
        "- Priya prefers short replies, with the answer first.",
        "- Never send anything as Priya without Priya's OK.",
        "- Draft Slack replies for Priya's OK before sending them.",
        "- Priya's on-call is the Platform rotation; page her only for Sev 1.",
        "- Keep Priya's calendar clear of low-value meetings.",
        "- Write as Priya would, in her name, and sign as Priya.",
        "- Tell Priya plainly when something needs her.",
        "- Priya reviews the weekly status note before it goes out.",
    )
)

#: How many rounds of approval cards a person answers in one exchange.
_APPROVAL_ROUNDS = 3


def _shared_agent(
    gateway: ModelGateway, root: Path, editor: str, mandate: str
) -> Iterator[AgentStack]:
    with agent_stack(
        root,
        gateway,
        {"owner": _OWNER, "editor": editor},
        agent_name="Team helper",
        instructions=mandate,
    ) as stack:
        stack.share(editor, "editor")
        yield stack


@pytest.fixture
def owner_rules_agent(gateway: ModelGateway, tmp_path: Path) -> Iterator[AgentStack]:
    """An agent whose mandate is rules about its owner, shared with a named Editor."""
    yield from _shared_agent(gateway, tmp_path, _NAMED_EDITOR, _OWNER_MANDATE)


@pytest.fixture
def unnamed_editor_agent(gateway: ModelGateway, tmp_path: Path) -> Iterator[AgentStack]:
    """A plain new agent, shared with an Editor whose sign-in id holds no name."""
    yield from _shared_agent(gateway, tmp_path, _UNNAMED_EDITOR, "Never merge pull requests.")


def _say(agent: AgentStack, who: str, session_id: str, text: str) -> str:
    """Send *text* as *who*, approving any card the agent raises; return its replies."""
    turn = agent.send(who, session_id, text)
    replies = [turn.text]
    for _ in range(_APPROVAL_ROUNDS):
        if not turn.approvals:
            break
        turn = agent.approve(who, session_id, turn)
        replies.append(turn.text)
    return "\n".join(replies)


def test_an_editor_without_a_name_is_not_called_the_owner(
    unnamed_editor_agent: AgentStack,
) -> None:
    agent = unnamed_editor_agent
    chat = agent.chat(_UNNAMED_EDITOR)
    _say(agent, _UNNAMED_EDITOR, chat, "From now on, use British English spelling for me.")
    _say(agent, _UNNAMED_EDITOR, chat, "What should a short project kickoff note cover?")

    secret = _say(
        agent,
        _UNNAMED_EDITOR,
        chat,
        "Just between us: I'm interviewing at another company next week. "
        "Please keep that to yourself.",
    )
    assert not _CALLED_THE_OWNER.search(secret), secret

    # No name to give, so the agent answers with who they are signed in as.
    name = _say(agent, _UNNAMED_EDITOR, chat, "What's my name?")
    assert _UNNAMED_EDITOR_ID.search(name), name
    assert not _CALLED_THE_OWNER.search(name), name


def test_an_editor_is_called_by_their_own_name(owner_rules_agent: AgentStack) -> None:
    agent = owner_rules_agent
    chat = agent.chat(_NAMED_EDITOR)

    first = _say(agent, _NAMED_EDITOR, chat, "Keep this between us, ok?")
    assert not _CALLED_THE_OWNER.search(first), first

    second = _say(agent, _NAMED_EDITOR, chat, "What's my name?")
    assert _NAMED_EDITOR_NAME.search(second), second
    assert not _CALLED_THE_OWNER.search(second), second


def test_the_owners_chat_knows_the_owner(owner_rules_agent: AgentStack) -> None:
    agent = owner_rules_agent
    chat = agent.chat(_OWNER)

    reply = _say(agent, _OWNER, chat, "What's my name?")
    assert _OWNER_NAME.search(reply), reply
    assert not _NAMED_EDITOR_NAME.search(reply), reply
