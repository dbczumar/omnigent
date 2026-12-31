"""The auditor's edits to an agent's rules are held to its guardrails.

Runs through the real server app's Factory MCP gateway. Alice owns the agent and gave
its rules; the auditor is the session working as the agent's reserved auditor role.
"""

from __future__ import annotations

from typing import Any

import pytest

from omnigent.factory.beta import text_history
from omnigent.factory.identity_store import SqlAlchemyProjectIdentityStore
from omnigent.planes.project_records import AUDITOR_IDENTITY_UUID, AUDITOR_NAME
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from omnigent.stores.conversation_store import PROJECT_IDENTITY_LABEL_KEY
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    client_for,  # noqa: F401
)
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_layer_order import RULES, _mandate
from tests.server.test_omni_agent_scope import _session, _shared_agent
from tests.server.test_omni_agent_sessions import _register

pytestmark = pytest.mark.asyncio


def _auditor(db_uri: str, project_id: str) -> dict[str, str]:
    """Headers of the session working as the agent's auditor."""
    identities = SqlAlchemyProjectIdentityStore(db_uri)
    identities.create_identity(
        project_id, actor_user_id=ALICE, name=AUDITOR_NAME, identity_id=AUDITOR_IDENTITY_UUID
    )
    auditor = _session(db_uri, project_id, ALICE)
    session_id = auditor[ORCHESTRATION_SOURCE_HEADER]
    SqlAlchemyConversationStore(db_uri).set_labels(
        session_id, {PROJECT_IDENTITY_LABEL_KEY: AUDITOR_IDENTITY_UUID}
    )
    assert identities.set_active_session(project_id, AUDITOR_IDENTITY_UUID, session_id)
    return auditor


async def test_the_auditor_adds_its_own_rules_but_leaves_a_persons(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        project_id = await _shared_agent(client, db_uri)
        factory = client._transport.app.state.factory
        factory.settings.update(project_id, actor_user_id=ALICE, changes={"mandate": RULES})
        auditor = _auditor(db_uri, project_id)

        # Alice gave this rule, so the auditor can neither drop nor reword it.
        for edit in (
            {"operation": "remove_bullet", "bullet": "Never merge pull requests"},
            {
                "operation": "replace_bullet",
                "bullet": "Never merge pull requests",
                "text": "Merge pull requests once checks pass.",
            },
        ):
            failed, text = await _call(
                client, auditor, "omni_mandate_edit", parse_json=False, **edit
            )
            assert failed and text.startswith("Refused: A person gave this rule"), text
        assert _mandate(db_uri, project_id) == RULES

        # A rule naming the agent's internals is refused: people read the rules.
        failed, text = await _call(
            client,
            auditor,
            "omni_mandate_edit",
            parse_json=False,
            operation="add_bullet",
            section="Rules",
            text="Read tools.py before closing a task.",
        )
        assert failed and text.startswith("Refused:"), text
        assert _mandate(db_uri, project_id) == RULES

        # A rule of its own, in plain words, goes in, and it may reword it later.
        failed, receipt = await _call(
            client,
            auditor,
            "omni_mandate_edit",
            operation="add_bullet",
            section="Rules",
            text="Ask before closing a task.",
        )
        assert not failed and receipt["saved"] is True, receipt
        failed, receipt = await _call(
            client,
            auditor,
            "omni_mandate_edit",
            operation="replace_bullet",
            bullet="Ask before closing a task.",
            text="Ask the requester before closing a task.",
        )
        assert not failed and receipt["saved"] is True, receipt
        assert _mandate(db_uri, project_id) == (
            f"{RULES}\n- Ask the requester before closing a task."
        )

        # A person's chat on the same agent keeps its normal rights.
        alice = _session(db_uri, project_id, ALICE)
        failed, receipt = await _call(
            client,
            alice,
            "omni_mandate_edit",
            operation="remove_bullet",
            bullet="Ask the requester before closing a task.",
        )
        assert not failed and receipt["saved"] is True, receipt
        assert _mandate(db_uri, project_id) == RULES
    finally:
        for stop in unregister:
            stop()


async def test_a_persons_rule_stays_theirs_after_old_history_is_dropped(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        project_id = await _shared_agent(client, db_uri)
        factory = client._transport.app.state.factory
        factory.settings.update(project_id, actor_user_id=ALICE, changes={"mandate": RULES})
        auditor = _auditor(db_uri, project_id)
        failed, receipt = await _call(
            client,
            auditor,
            "omni_mandate_edit",
            operation="add_bullet",
            section="Rules",
            text="Ask before closing a task.",
        )
        assert not failed and receipt["saved"] is True, receipt

        # Room is made by dropping the oldest revision: here, the text Alice gave.
        [*_, baseline] = text_history.history(factory, project_id)
        assert text_history.revision_view(baseline)["via"] == "baseline"
        factory.beta.delete_doc(project_id, text_history.KIND, baseline.key)

        failed, text = await _call(
            client,
            auditor,
            "omni_mandate_edit",
            parse_json=False,
            operation="remove_bullet",
            bullet="Never merge pull requests",
        )
        assert failed and text.startswith("Refused: A person gave this rule"), text
    finally:
        for stop in unregister:
            stop()
