"""E2E: a person's chat closes only the tickets the person asked about.

A real ``omnigent server`` subprocess with Factory on. The person's chat with their agent
calls ``ticket_update`` through the Factory gateway, as its harness does. Asked only
"What's on my plate today?", its cancel of an open sub-task is refused with a line telling
it to ask first, and the ticket stays open. Once the person answers the chat's question
with a yes, names the ticket, or names it by its title, the same cancel goes through.
"""

from __future__ import annotations

import httpx

from omnigent.entities.conversation import MessageData, NewConversationItem
from omnigent.factory.project_settings import factory_settings
from omnigent.factory.stages import CANCELLED, project_stages
from omnigent.factory.ticket_store import SqlAlchemyProjectTicketStore
from omnigent.omni_agents.automations import AGENT_RUN_BRIEF_MARKER
from omnigent.omni_agents.unasked_close import UNASKED_CLOSE_MESSAGE
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore
from tests.e2e.test_omni_agent_person_scope_e2e import factory_server  # noqa: F401
from tests.server.routes.test_factory_identity_sessions import ALICE
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_scope import _session, _shared_agent, _task


def _say(db_uri: str, chat: dict[str, str], role: str, text: str) -> None:
    kind = "input_text" if role == "user" else "output_text"
    SqlAlchemyConversationStore(db_uri).append(
        chat[ORCHESTRATION_SOURCE_HEADER],
        [
            NewConversationItem(
                type="message",
                response_id=f"turn-{role}-{len(text)}",
                created_by=ALICE if role == "user" else None,
                data=MessageData(
                    role=role,
                    content=[{"type": kind, "text": text}],
                    agent=None if role == "user" else "omni",
                ),
            )
        ],
    )


def _cancelled_stage(db_uri: str, project_id: str) -> str:
    project = SqlAlchemyProjectStore(db_uri).get(project_id, user_id=ALICE)
    assert project is not None
    stages = project_stages(factory_settings(project.config))
    return next(stage.id for stage in stages.end_stages if stage.outcome == CANCELLED)


async def test_a_status_question_cancels_nothing_and_a_named_ticket_still_cancels(
    factory_server: tuple[httpx.AsyncClient, str],  # noqa: F811
) -> None:
    client, db_uri = factory_server
    project_id = await _shared_agent(client, db_uri)
    chat = _session(db_uri, project_id, ALICE)
    tickets = SqlAlchemyProjectTicketStore(db_uri)
    environment = await _task(client, chat, "Set up the dev environment")
    notes = await _task(client, chat, "Draft the release notes")
    review = await _task(client, chat, "Check my open PRs each weekday")
    cancelled = _cancelled_stage(db_uri, project_id)

    def stage(ticket_id: str) -> str:
        stored = tickets.get_ticket(project_id, ticket_id)
        assert stored is not None
        return stored.stage_id

    def number(ticket_id: str) -> int:
        stored = tickets.get_ticket(project_id, ticket_id)
        assert stored is not None
        return stored.number

    async def cancel(ticket_id: str) -> tuple[bool, str]:
        failed, text = await _call(
            client,
            chat,
            "ticket_update",
            parse_json=False,
            ticket_id=ticket_id,
            stage_id=cancelled,
            comment="Its parent was cancelled, so it isn't needed.",
        )
        return failed, text

    opened = stage(environment)
    _say(db_uri, chat, "user", "What's on my plate today?")
    failed, text = await cancel(environment)
    assert failed and text == UNASKED_CLOSE_MESSAGE, text
    assert stage(environment) == opened
    # A non-closing edit in the same turn still goes through.
    failed, text = await _call(
        client, chat, "ticket_update", parse_json=False, ticket_id=notes, title="Draft the notes"
    )
    assert not failed, text

    # A reply that names the ticket but asks about something else isn't a question about it.
    _say(db_uri, chat, "assistant", f"T-{number(environment)} is still open. Anything else?")
    _say(db_uri, chat, "user", "Thanks")
    failed, text = await cancel(environment)
    assert failed and text == UNASKED_CLOSE_MESSAGE, text

    # The chat asked, naming the ticket, and the person said yes.
    _say(
        db_uri,
        chat,
        "assistant",
        f"T-{number(environment)} is still open under a cancelled task. Close it?",
    )
    _say(db_uri, chat, "user", "Yes please")
    failed, text = await cancel(environment)
    assert not failed, text
    assert stage(environment) == cancelled

    # Named by number, then by its title's words.
    _say(db_uri, chat, "user", f"Cancel T-{number(notes)}")
    failed, text = await cancel(notes)
    assert not failed, text
    _say(db_uri, chat, "user", "Close the PR-check task, I don't need it")
    failed, text = await cancel(review)
    assert not failed, text
    assert stage(review) == cancelled

    # An automation's run acts on its brief, not on a reply in the chat.
    certificate = await _task(client, chat, "Renew the certificate")
    _say(db_uri, chat, "user", f"{AGENT_RUN_BRIEF_MARKER}\nTidy the board each morning.")
    failed, text = await cancel(certificate)
    assert not failed, text
    assert stage(certificate) == cancelled
