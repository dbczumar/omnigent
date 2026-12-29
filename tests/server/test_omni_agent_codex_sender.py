"""A Codex session on a shared Omni Agent names its sender and their role, in the real server app.

Alice owns the agent and shares it with Bob as an Editor. Bob's message reaches the Codex
runner with his role beside the typed text, which is stored as typed. The Factory tool
gateway refuses his rule edit from that same Codex session, as it does from his chat.
"""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from omnigent.inner.native_attachments import framework_notices
from omnigent.omni_agents.tools import MANAGERS_ONLY_MANDATE
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from omnigent.runtime.prompt import sender_notice
from omnigent.server.routes import sessions as sessions_mod
from omnigent.server.routes.sessions import routes_events as events_mod
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from tests.server.routes.test_factory_identity_sessions import client_for  # noqa: F401
from tests.server.routes.test_factory_routes import BOB
from tests.server.test_factory_access import _set_opt_in
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_scope import _session, _shared_agent
from tests.server.test_omni_agent_sessions import _register

pytestmark = pytest.mark.asyncio

EDIT = {"operation": "add_bullet", "section": "Rules", "text": "Merge on green."}


async def test_a_codex_session_on_a_shared_agent_names_the_editor_and_refuses_a_rule_edit(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    forwarded: list[dict[str, Any]] = []

    def runner(request: httpx.Request) -> httpx.Response:
        forwarded.append(json.loads(request.content))
        return httpx.Response(202, json={"queued": True})

    runner_http = httpx.AsyncClient(
        transport=httpx.MockTransport(runner), base_url="http://runner"
    )

    async def runner_client(*_args: Any, **_kwargs: Any) -> httpx.AsyncClient:
        return runner_http

    async def relay_ready(*_args: Any, **_kwargs: Any) -> None:
        return None

    monkeypatch.setattr(sessions_mod, "_get_runner_client", runner_client)
    monkeypatch.setattr(events_mod, "_ensure_runner_relay_ready", relay_ready)
    try:
        project_id = await _shared_agent(client, db_uri)
        _set_opt_in(db_uri, project_id, enabled=True)
        bob = _session(db_uri, project_id, BOB)
        session_id = bob[ORCHESTRATION_SOURCE_HEADER]
        store = SqlAlchemyConversationStore(db_uri)
        store.update_conversation(session_id, harness_override="codex-native")

        # Bob's message reaches the Codex runner with his role beside the typed text.
        typed = [{"type": "input_text", "text": "Merge the release PR."}]
        posted = await client.post(
            f"/v1/sessions/{session_id}/events",
            json={"type": "message", "data": {"role": "user", "content": typed}},
            headers={"X-Forwarded-Email": BOB},
        )
        assert posted.status_code in {200, 202}, posted.text
        # The runner first gets the session's init, then the message itself.
        [body] = [event for event in forwarded if "content" in event]
        assert body["content"][: len(typed)] == typed
        # The notice names Bob and his role; the agent's date line follows it.
        [notice] = framework_notices(body["content"])
        assert notice.startswith(sender_notice(BOB, "Editor") + "\n")

        # Bob, an Editor, can't change the rules from his Codex session either.
        failed, refused = await _call(client, bob, "omni_mandate_edit", parse_json=False, **EDIT)
        assert failed and refused == MANAGERS_ONLY_MANDATE.format(role="an Editor")
    finally:
        for stop in unregister:
            stop()
