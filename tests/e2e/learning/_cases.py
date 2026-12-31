"""Steps the learning cases share: a task asked and answered, a report read back.

Everything a person does here is something they do in the web app: file a task, answer
the agent's question with a comment, comment on a finished task. Everything checked is
read back as a person through the same routes.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from omnigent.omni_agents.mandate_edits import BYTES_PER_TOKEN, MANDATE_TARGET_TOKENS
from tests.e2e.learning._stack import AgentStack, entry_text

#: The most a mandate may hold once the agent has edited it.
MANDATE_MAX_BYTES = MANDATE_TARGET_TOKENS * BYTES_PER_TOKEN


def asked_then_answered(agent: AgentStack, who: str, ticket_id: str, answer: str) -> None:
    """Wait for the task to ask *who*, then answer with a comment, as the ask card does."""
    ask = agent.wait_asked(who, ticket_id)
    assert who in ask.get("responders", [who]), ask
    agent.comment(who, ticket_id, answer)


def finished_without_asking(agent: AgentStack, who: str, ticket_id: str) -> dict[str, Any]:
    """Wait for the task to finish, failing if it stopped to ask anyone instead."""
    ticket = agent.wait_task(
        who,
        ticket_id,
        lambda t: t.get("completed_at") is not None or bool(t.get("ask")),
        "finished or asked",
    )
    assert not ticket.get("ask"), f"asked again instead of using what it was taught: {ticket}"
    return ticket


def finished_or_asked(agent: AgentStack, who: str, ticket_id: str) -> dict[str, Any]:
    return agent.wait_task(
        who,
        ticket_id,
        lambda t: t.get("completed_at") is not None or bool(t.get("ask")),
        "finished or asked",
    )


def entries_mentioning(entries: list[dict[str, Any]], *needles: str) -> list[dict[str, Any]]:
    """The entries whose text holds every one of *needles*, ignoring case."""
    return [
        entry
        for entry in entries
        if all(needle.lower() in entry_text(entry).lower() for needle in needles)
    ]


def cites_ticket(entry: dict[str, Any], ticket: dict[str, Any], person: str) -> bool:
    """Whether a shared entry cites *ticket* as its source, from *person*."""
    source = entry.get("source") or {}
    refs = {str(ticket["id"]), str(ticket.get("number")), f"T-{ticket.get('number')}"}
    return (
        source.get("kind") == "ticket"
        and any(ref in str(source.get("ref", "")) for ref in refs)
        and source.get("from") == person
    )


def workspace_files(agent: AgentStack, relative: str) -> list[Path]:
    """Files at *relative* in any folder the agent's sessions worked in."""
    return sorted(agent.stack.root.rglob(relative))


def mandate_fits(agent: AgentStack) -> None:
    mandate = agent.mandate()
    assert len(mandate.encode()) <= MANDATE_MAX_BYTES, (len(mandate.encode()), mandate)
