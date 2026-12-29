"""E2E: two people share an Omni Agent, and each one's preferences stay theirs.

Drives a real ``omnigent server`` subprocess (Factory and memory on, header auth) over
HTTP as Alice, who owns the agent, and Bob, an Editor. Proves:

- each chat's preferences land in its own person's memory, at the one fixed path;
- Bob's remark about how the agent works goes to his preferences: his chat can't
  change the mandate;
- the owner's one-time review of the newly shared agent is recorded once, and only
  from the owner's chat.

Which sessions load each person's preferences at launch is covered through the real
app in ``tests/server/test_omni_agent_preferences.py``.
"""

from __future__ import annotations

import httpx

from omnigent.omni_agents.guidance import MANDATE_TOOL_NAME
from omnigent.omni_agents.memory import preferences_path
from omnigent.omni_agents.preferences import SHARE_REVIEW_TOOL_NAME
from tests.e2e.test_omni_agent_memory_audience_e2e import _own
from tests.e2e.test_omni_agent_person_scope_e2e import factory_server  # noqa: F401
from tests.server.routes.test_factory_identity_sessions import ALICE
from tests.server.routes.test_factory_routes import BOB
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_scope import _session, _shared_agent


async def test_each_persons_preferences_stay_theirs(
    factory_server: tuple[httpx.AsyncClient, str],  # noqa: F811
) -> None:
    client, db_uri = factory_server
    project_id = await _shared_agent(client, db_uri)
    alice = _session(db_uri, project_id, ALICE)
    bob = _session(db_uri, project_id, BOB)
    path = preferences_path(project_id)

    for thread, likes in ((alice, "Be terse with me."), (bob, "Explain each step.")):
        failed, text = await _call(
            client, thread, "memory_write", parse_json=False, path="preferences", text=likes
        )
        assert not failed, text
    assert await _own(client, ALICE, path) == "Be terse with me."
    assert await _own(client, BOB, path) == "Explain each step."

    # An Editor's feedback is personal: the mandate isn't his to change.
    failed, text = await _call(
        client,
        bob,
        MANDATE_TOOL_NAME,
        parse_json=False,
        operation="add_bullet",
        section="Rules",
        text="Explain each step.",
    )
    assert failed and "Editor" in text and "preferences" in text, text

    # The review of the newly shared agent is the owner's, and happens once.
    failed, text = await _call(client, bob, SHARE_REVIEW_TOOL_NAME, parse_json=False)
    assert failed and "only the owner's chat" in text, text
    failed, text = await _call(client, alice, SHARE_REVIEW_TOOL_NAME, parse_json=False)
    assert not failed and text.startswith("Recorded"), text
    failed, text = await _call(client, alice, SHARE_REVIEW_TOOL_NAME, parse_json=False)
    assert failed and "no share review is waiting" in text, text
