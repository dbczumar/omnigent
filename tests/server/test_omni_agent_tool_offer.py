"""The Factory gateway offers an Omni Agent's sessions the mandate edit, not the proposal.

Runs through the real server app: a session's ``tools/list`` on the Factory gateway, which
is the list its runner shows the model. An ordinary project's session keeps the proposal.
"""

from __future__ import annotations

from typing import Any

import pytest

from omnigent.omni_agents.guidance import MANDATE_TOOL_NAME
from tests.server.routes.test_factory_identity_sessions import (
    ALICE,
    _agent_in,
    _project_with_identity,
    client_for,  # noqa: F401
)
from tests.server.test_factory_tools import _rpc
from tests.server.test_omni_agent_layer_order import _agent_with_rules
from tests.server.test_omni_agent_scope import _session
from tests.server.test_omni_agent_sessions import _register

pytestmark = pytest.mark.asyncio


async def _offered(client: Any, headers: dict[str, str]) -> set[str]:
    listed = await _rpc(client, headers, "tools/list")
    assert listed.status_code == 200, listed.text
    return {tool["name"] for tool in listed.json()["result"]["tools"]}


async def test_an_agent_boards_session_is_not_offered_the_mandate_proposal(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        project_id = await _agent_with_rules(client, db_uri)
        names = await _offered(client, _session(db_uri, project_id, ALICE))
    finally:
        for stop in unregister:
            stop()
    assert MANDATE_TOOL_NAME in names
    assert "mandate_propose" not in names


async def test_an_ordinary_projects_session_is_still_offered_the_mandate_proposal(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        project_id, _identity = await _project_with_identity(client, db_uri, factory_on=True)
        names = await _offered(client, _agent_in(db_uri, project_id))
    finally:
        for stop in unregister:
            stop()
    assert "mandate_propose" in names
