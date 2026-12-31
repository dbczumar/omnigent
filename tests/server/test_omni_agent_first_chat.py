"""A person's new agent from their first message: a placeholder name, then it names itself."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from omnigent.omni_agents.guidance import (
    CLAUDE_NATIVE_INTRODUCE_TOOL_NAME,
    CLAUDE_NATIVE_NEW_AGENT_GUIDANCE,
    INTRODUCE_TOOL_NAME,
    MANDATE_TOOL_NAME,
    NEW_AGENT_GUIDANCE,
    OmniGuidanceProvider,
)
from omnigent.omni_agents.unprompted import FRONT_LEAD_UNPROMPTED_CLAUDE_TOOLS
from omnigent.runner.identity import ORCHESTRATION_SOURCE_HEADER
from omnigent.server.session_instructions import current_session_instructions
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from tests.server.routes.test_factory_identity_sessions import (
    HEADERS,
    _agent_in,
    client_for,  # noqa: F401
)
from tests.server.test_factory_tools import _call
from tests.server.test_omni_agent_sessions import _agent_project, _register

REQUEST = "Watch Omnigent PagerDuty alerts and investigate each one"
SEED = "Investigate each new alert as it fires. Never acknowledge or resolve an alert yourself."
#: How SEED is saved: under a heading, as a bullet its own mandate edits can address.
SEEDED = f"## Instructions\n- {SEED}"
RELEASE_NOTES_SEED = (
    "Write release notes for each tagged release.\n"
    "Group changes under Features, Fixes and Internal.\n"
    "Put dependency bumps under Internal."
)


def _launch(db_uri: str, thread: dict[str, str]) -> str:
    conversation = SqlAlchemyConversationStore(db_uri).get_conversation(
        thread[ORCHESTRATION_SOURCE_HEADER]
    )
    assert conversation is not None
    launch = current_session_instructions(conversation)
    assert launch is not None
    return launch


@pytest.mark.asyncio
async def test_an_agent_made_without_a_name_gets_a_free_placeholder(
    client_for: Any,  # noqa: F811
) -> None:
    client = client_for("factory")
    first = await client.post("/v1/omni-agents", headers=HEADERS, json={})
    second = await client.post("/v1/omni-agents", headers=HEADERS, json={})
    assert first.status_code == second.status_code == 200, (first.text, second.text)
    assert [first.json()["name"], second.json()["name"]] == ["New agent", "New agent 2"]
    assert first.json()["unnamed"] is True
    named = await client.post("/v1/omni-agents", headers=HEADERS, json={"name": "Deploys"})
    assert named.status_code == 200 and named.json()["unnamed"] is False


@pytest.mark.asyncio
async def test_a_placeholder_skips_a_plain_projects_name_and_a_concurrent_create(
    client_for: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnigent.server.omni_agents import NEW_AGENT_NAME, OmniAgentService

    client = client_for("factory")
    plain = await client.post(
        "/v1/projects", json={"name": NEW_AGENT_NAME, "config": {}}, headers=HEADERS
    )
    assert plain.status_code in (200, 201), plain.text
    first = await client.post("/v1/omni-agents", headers=HEADERS, json={})
    assert first.status_code == 200, first.text
    assert first.json()["name"] == "New agent 2"

    # A create that read the names before another took "New agent 2" moves on past it.
    original = OmniAgentService._free_new_agent_name

    def stale(self: Any, owner_id: Any, after: str | None = None) -> str:
        return "New agent 2" if after is None else original(self, owner_id, after=after)

    monkeypatch.setattr(OmniAgentService, "_free_new_agent_name", stale)
    second = await client.post("/v1/omni-agents", headers=HEADERS, json={})
    assert second.status_code == 200, second.text
    assert second.json()["name"] == "New agent 3"


@pytest.mark.asyncio
async def test_an_agent_making_an_agent_still_names_it(
    client_for: Any,  # noqa: F811
) -> None:
    client = client_for("factory")
    maker = (await client.post("/v1/omni-agents", headers=HEADERS, json={"name": "Maker"})).json()
    refused = await client.post(
        "/v1/omni-agents", headers=HEADERS, json={"created_by": maker["id"]}
    )
    assert refused.status_code == 422, refused.text


@pytest.mark.asyncio
async def test_a_new_claude_native_agent_is_told_the_naming_tools_exact_name(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    """Told only the bare name, Claude searches first, which never finds a preloaded tool."""
    client = client_for("factory")
    created = await client.post("/v1/omni-agents", headers=HEADERS, json={})
    assert created.status_code == 200, created.text
    agent_id = created.json()["id"]
    activated = await client.post(f"/v1/omni-agents/{agent_id}/activate", headers=HEADERS)
    assert activated.status_code == 200, activated.text
    thread = _agent_in(db_uri, agent_id)
    chat = SqlAlchemyConversationStore(db_uri).get_conversation(
        thread[ORCHESTRATION_SOURCE_HEADER]
    )
    assert chat is not None

    provider = OmniGuidanceProvider(client._transport.app.state.factory)
    native = provider.current_instructions(replace(chat, harness_override="claude-native"))
    assert native is not None and native.startswith(CLAUDE_NATIVE_NEW_AGENT_GUIDANCE)
    assert CLAUDE_NATIVE_INTRODUCE_TOOL_NAME in FRONT_LEAD_UNPROMPTED_CLAUDE_TOOLS
    assert "search" not in native.split("\n- ", 1)[0].replace("without a search", "")
    # claude-sdk defers the tool, so it keeps the text that allows a search.
    sdk = provider.current_instructions(replace(chat, harness_override="claude-sdk"))
    assert sdk is not None and sdk.startswith(NEW_AGENT_GUIDANCE)


@pytest.mark.asyncio
async def test_a_new_agent_names_itself_and_seeds_its_instructions_before_replying(
    client_for: Any,  # noqa: F811
    db_uri: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import omnigent.server.routes.sessions as session_routes

    announced: list[str | None] = []
    monkeypatch.setattr(session_routes, "announce_projects_changed", announced.append)
    client = client_for("factory")
    unregister = _register(client)
    try:
        created = await client.post("/v1/omni-agents", headers=HEADERS, json={})
        assert created.status_code == 200, created.text
        agent_id = created.json()["id"]
        activated = await client.post(f"/v1/omni-agents/{agent_id}/activate", headers=HEADERS)
        assert activated.status_code == 200, activated.text
        thread = _agent_in(db_uri, agent_id)
        # The first turn names the agent before anything else it does.
        assert _launch(db_uri, thread).startswith(NEW_AGENT_GUIDANCE)

        failed, receipt = await _call(
            client,
            thread,
            INTRODUCE_TOOL_NAME,
            name="Alert Triage",
            icon="rivet",
            description="Watches PagerDuty alerts and investigates each one.",
            instructions=SEED,
        )
        assert not failed, receipt
        assert receipt == {
            "name": "Alert Triage",
            "icon": "rivet",
            "description": "Watches PagerDuty alerts and investigates each one.",
        }
        # The header and nav reread the agent at once.
        assert announced
        agent = (await client.get(f"/v1/omni-agents/{agent_id}", headers=HEADERS)).json()
        assert (agent["name"], agent["icon"], agent["unnamed"]) == ("Alert Triage", "rivet", False)
        assert agent["instructions"] == SEEDED
        # From the next turn it's the agent its description says, with no naming step.
        launch = _launch(db_uri, thread)
        assert NEW_AGENT_GUIDANCE not in launch
        assert "You are Alert Triage" in launch
        assert '"Watches PagerDuty alerts and investigates each one"' in launch

        # Asked later, it renames itself; its instructions change through its mandate.
        failed, text = await _call(
            client,
            thread,
            INTRODUCE_TOOL_NAME,
            parse_json=False,
            name="Pager Watch",
            icon="rivet",
            description="Watches PagerDuty alerts.",
            instructions="Something else.",
        )
        assert failed and MANDATE_TOOL_NAME in text
        failed, receipt = await _call(
            client,
            thread,
            INTRODUCE_TOOL_NAME,
            name="Pager Watch",
            icon="rivet",
            description="Watches PagerDuty alerts.",
        )
        assert not failed and receipt["name"] == "Pager Watch"
        agent = (await client.get(f"/v1/omni-agents/{agent_id}", headers=HEADERS)).json()
        assert agent["instructions"] == SEEDED
    finally:
        for stop in unregister:
            stop()


@pytest.mark.asyncio
async def test_a_taught_rule_replaces_the_seeded_one_it_contradicts(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        created = await client.post("/v1/omni-agents", headers=HEADERS, json={})
        assert created.status_code == 200, created.text
        agent_id = created.json()["id"]
        activated = await client.post(f"/v1/omni-agents/{agent_id}/activate", headers=HEADERS)
        assert activated.status_code == 200, activated.text
        thread = _agent_in(db_uri, agent_id)
        failed, receipt = await _call(
            client,
            thread,
            INTRODUCE_TOOL_NAME,
            name="Release Notes",
            icon="rivet",
            description="Writes release notes.",
            instructions=RELEASE_NOTES_SEED,
        )
        assert not failed, receipt
        agent = (await client.get(f"/v1/omni-agents/{agent_id}", headers=HEADERS)).json()
        assert agent["instructions"] == (
            "## Instructions\n"
            "- Write release notes for each tagged release.\n"
            "- Group changes under Features, Fixes and Internal.\n"
            "- Put dependency bumps under Internal."
        )

        # "From now on, put breaking changes first and leave out dependency bumps."
        failed, receipt = await _call(
            client,
            thread,
            MANDATE_TOOL_NAME,
            operation="replace_bullet",
            bullet="dependency bumps",
            text="Leave out dependency bumps.",
        )
        assert not failed, receipt
        failed, receipt = await _call(
            client,
            thread,
            MANDATE_TOOL_NAME,
            operation="add_bullet",
            section="Instructions",
            text="Put breaking changes first.",
        )
        assert not failed, receipt
        agent = (await client.get(f"/v1/omni-agents/{agent_id}", headers=HEADERS)).json()
        assert agent["instructions"] == (
            "## Instructions\n"
            "- Write release notes for each tagged release.\n"
            "- Group changes under Features, Fixes and Internal.\n"
            "- Leave out dependency bumps.\n"
            "- Put breaking changes first."
        )
    finally:
        for stop in unregister:
            stop()


@pytest.mark.asyncio
async def test_an_agent_seeded_with_one_unheaded_paragraph_can_replace_it(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        # Instructions given when the agent is made are its mandate as written.
        paragraph = " ".join(RELEASE_NOTES_SEED.split("\n"))
        created = await client.post(
            "/v1/omni-agents",
            headers=HEADERS,
            json={"name": "Release Notes", "instructions": paragraph},
        )
        assert created.status_code == 200, created.text
        agent_id = created.json()["id"]
        activated = await client.post(f"/v1/omni-agents/{agent_id}/activate", headers=HEADERS)
        assert activated.status_code == 200, activated.text
        thread = _agent_in(db_uri, agent_id)
        failed, receipt = await _call(
            client,
            thread,
            MANDATE_TOOL_NAME,
            operation="add_section",
            section="Tone",
            text="Be brief.",
        )
        assert not failed, receipt
        agent = (await client.get(f"/v1/omni-agents/{agent_id}", headers=HEADERS)).json()
        assert agent["instructions"] == f"{paragraph}\n\n## Tone\nBe brief."

        rules = (
            "## Release notes\n"
            "- Write release notes for each tagged release.\n"
            "- Put breaking changes first.\n"
            "- Leave out dependency bumps."
        )
        failed, receipt = await _call(
            client, thread, MANDATE_TOOL_NAME, operation="replace_opening", text=rules
        )
        assert not failed, receipt
        agent = (await client.get(f"/v1/omni-agents/{agent_id}", headers=HEADERS)).json()
        # The paragraph is gone, and the section after it is as it was.
        assert agent["instructions"] == f"{rules}\n\n## Tone\nBe brief."
        assert "under Internal" not in agent["instructions"]
    finally:
        for stop in unregister:
            stop()


@pytest.mark.asyncio
async def test_introduce_refuses_an_unknown_icon_a_taken_name_and_omni(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        taken = await client.post("/v1/omni-agents", headers=HEADERS, json={"name": "Deploys"})
        assert taken.status_code == 200, taken.text
        agent_id = (await client.post("/v1/omni-agents", headers=HEADERS, json={})).json()["id"]
        activated = await client.post(f"/v1/omni-agents/{agent_id}/activate", headers=HEADERS)
        assert activated.status_code == 200, activated.text
        thread = _agent_in(db_uri, agent_id)
        failed, _ = await _call(
            client,
            thread,
            INTRODUCE_TOOL_NAME,
            parse_json=False,
            name="Alert Triage",
            icon="starfish",
            description="Watches alerts.",
        )
        assert failed
        failed, text = await _call(
            client,
            thread,
            INTRODUCE_TOOL_NAME,
            parse_json=False,
            name="Deploys",
            icon="rivet",
            description="Watches alerts.",
        )
        assert failed and "already have an agent named 'Deploys'" in text
        agent = (await client.get(f"/v1/omni-agents/{agent_id}", headers=HEADERS)).json()
        assert (agent["name"], agent["unnamed"]) == ("New agent", True)

        omni_id = _agent_project(db_uri)
        activated = await client.post(f"/v1/omni-agents/{omni_id}/activate", headers=HEADERS)
        assert activated.status_code == 200, activated.text
        omni = _agent_in(db_uri, omni_id)
        failed, text = await _call(
            client,
            omni,
            INTRODUCE_TOOL_NAME,
            parse_json=False,
            name="Chief",
            icon="rivet",
            description="Runs things.",
        )
        assert failed and "Omni keeps its own name" in text
    finally:
        for stop in unregister:
            stop()


@pytest.mark.asyncio
async def test_a_name_and_icon_picked_before_the_first_message_survive_its_introduction(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        created = await client.post(
            "/v1/omni-agents",
            headers=HEADERS,
            json={"chosen_name": "Pager Pal", "icon": "ducky"},
        )
        assert created.status_code == 200, created.text
        made = created.json()
        assert (made["name"], made["icon"], made["unnamed"]) == ("Pager Pal", "ducky", True)
        agent_id = made["id"]
        activated = await client.post(f"/v1/omni-agents/{agent_id}/activate", headers=HEADERS)
        assert activated.status_code == 200, activated.text
        thread = _agent_in(db_uri, agent_id)
        # It still writes its description and rules, told to keep what the person picked.
        launch = _launch(db_uri, thread)
        assert launch.startswith(NEW_AGENT_GUIDANCE)
        assert 'already named "Pager Pal"' in launch
        assert "pass `ducky` as `icon`" in launch

        failed, receipt = await _call(
            client,
            thread,
            INTRODUCE_TOOL_NAME,
            name="Alert Triage",
            icon="rivet",
            description="Watches PagerDuty alerts.",
            instructions=SEED,
        )
        assert not failed, receipt
        assert (receipt["name"], receipt["icon"]) == ("Pager Pal", "ducky")
        agent = (await client.get(f"/v1/omni-agents/{agent_id}", headers=HEADERS)).json()
        assert (agent["name"], agent["icon"], agent["unnamed"]) == ("Pager Pal", "ducky", False)
        assert agent["description"] == "Watches PagerDuty alerts."
        assert agent["instructions"] == SEEDED
        assert "already named you" not in _launch(db_uri, thread)

        # Once introduced, asking it to rename itself works as before.
        failed, receipt = await _call(
            client,
            thread,
            INTRODUCE_TOOL_NAME,
            name="Pager Watch",
            icon="rivet",
            description="Watches PagerDuty alerts.",
        )
        assert not failed and (receipt["name"], receipt["icon"]) == ("Pager Watch", "rivet")

        # Only the icon picked: the agent still names itself.
        icon_only = await client.post("/v1/omni-agents", headers=HEADERS, json={"icon": "boo"})
        assert icon_only.status_code == 200, icon_only.text
        assert (icon_only.json()["name"], icon_only.json()["icon"]) == ("New agent", "boo")
        other_id = icon_only.json()["id"]
        activated = await client.post(f"/v1/omni-agents/{other_id}/activate", headers=HEADERS)
        assert activated.status_code == 200, activated.text
        other = _agent_in(db_uri, other_id)
        failed, receipt = await _call(
            client,
            other,
            INTRODUCE_TOOL_NAME,
            name="Deploy Watch",
            icon="rivet",
            description="Watches deploys.",
        )
        assert not failed and (receipt["name"], receipt["icon"]) == ("Deploy Watch", "boo")

        # Renamed in its settings before its first turn ends: that turn keeps the name.
        later = await client.post("/v1/omni-agents", headers=HEADERS, json={})
        assert later.status_code == 200, later.text
        later_id = later.json()["id"]
        renamed = await client.patch(
            f"/v1/omni-agents/{later_id}", headers=HEADERS, json={"name": "Build Buddy"}
        )
        assert renamed.status_code == 200, renamed.text
        activated = await client.post(f"/v1/omni-agents/{later_id}/activate", headers=HEADERS)
        assert activated.status_code == 200, activated.text
        failed, receipt = await _call(
            client,
            _agent_in(db_uri, later_id),
            INTRODUCE_TOOL_NAME,
            name="Build Watch",
            icon="rivet",
            description="Watches builds.",
        )
        assert not failed and (receipt["name"], receipt["icon"]) == ("Build Buddy", "rivet")
    finally:
        for stop in unregister:
            stop()


@pytest.mark.asyncio
async def test_a_picked_icon_or_name_is_checked_when_the_agent_is_made(
    client_for: Any,  # noqa: F811
) -> None:
    client = client_for("factory")
    taken = await client.post("/v1/omni-agents", headers=HEADERS, json={"name": "Deploys"})
    assert taken.status_code == 200, taken.text
    for body in (
        {"icon": "starfish"},
        {"icon": "not-an-icon"},
        {"name": "A", "chosen_name": "B"},
    ):
        refused = await client.post("/v1/omni-agents", headers=HEADERS, json=body)
        assert refused.status_code in (400, 422), (body, refused.text)
    clash = await client.post("/v1/omni-agents", headers=HEADERS, json={"chosen_name": "Deploys"})
    assert clash.status_code == 409 and "already have an agent named" in clash.text, clash.text
    names = [
        a["name"] for a in (await client.get("/v1/omni-agents", headers=HEADERS)).json()["data"]
    ]
    assert "New agent" not in names


@pytest.mark.asyncio
async def test_an_agents_icon_changes_from_its_settings_and_omni_keeps_the_starfish(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    agent_id = (
        await client.post("/v1/omni-agents", headers=HEADERS, json={"name": "Deploys"})
    ).json()["id"]
    changed = await client.patch(
        f"/v1/omni-agents/{agent_id}", headers=HEADERS, json={"icon": "pogo"}
    )
    assert changed.status_code == 200 and changed.json()["icon"] == "pogo", changed.text
    reread = (await client.get(f"/v1/omni-agents/{agent_id}", headers=HEADERS)).json()
    assert (reread["icon"], reread["name"]) == ("pogo", "Deploys")
    listed = (await client.get("/v1/omni-agents", headers=HEADERS)).json()["data"]
    assert next(a for a in listed if a["id"] == agent_id)["icon"] == "pogo"
    refused = await client.patch(
        f"/v1/omni-agents/{agent_id}", headers=HEADERS, json={"icon": "starfish"}
    )
    assert refused.status_code in (400, 422), refused.text
    # Listing set Omni up, so it reads from the list.
    omni_id = next(a["id"] for a in listed if a["builtin"] == "omni")
    refused = await client.patch(
        f"/v1/omni-agents/{omni_id}", headers=HEADERS, json={"icon": "pogo"}
    )
    assert refused.status_code in (400, 422), refused.text


@pytest.mark.asyncio
async def test_a_field_the_agent_does_not_keep_is_refused_not_dropped(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    agent_id = (
        await client.post("/v1/omni-agents", headers=HEADERS, json={"name": "Deploys"})
    ).json()["id"]
    # Each chat picks its host, so an agent has none to save.
    refused = await client.patch(
        f"/v1/omni-agents/{agent_id}", headers=HEADERS, json={"host_id": "host_1"}
    )
    assert refused.status_code == 422, refused.text
    assert "host_id" in refused.text


def test_naming_itself_never_stops_the_chat_on_a_permission_prompt() -> None:
    assert any(
        name.endswith(f"__{INTRODUCE_TOOL_NAME}") for name in FRONT_LEAD_UNPROMPTED_CLAUDE_TOOLS
    )


@pytest.mark.asyncio
async def test_a_name_the_person_chose_is_kept_whatever_its_length_or_word(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    # The tool's limit matches the server's, and a chosen name is kept whatever it says.
    client = client_for("factory")
    unregister = _register(client)
    try:
        for chosen in ("Assistant", "Release Notes Writer for the Platform Team Across Regions"):
            created = await client.post(
                "/v1/omni-agents", headers=HEADERS, json={"chosen_name": chosen}
            )
            assert created.status_code == 200, created.text
            agent_id = created.json()["id"]
            activated = await client.post(f"/v1/omni-agents/{agent_id}/activate", headers=HEADERS)
            assert activated.status_code == 200, activated.text
            failed, receipt = await _call(
                client,
                _agent_in(db_uri, agent_id),
                INTRODUCE_TOOL_NAME,
                name="Alert Triage",
                icon="rivet",
                description="Watches PagerDuty alerts.",
                instructions=SEED,
            )
            assert not failed, receipt
            assert receipt["name"] == chosen
    finally:
        for stop in unregister:
            stop()


@pytest.mark.asyncio
async def test_a_name_the_model_picks_must_name_the_job(
    client_for: Any,  # noqa: F811
    db_uri: str,
) -> None:
    client = client_for("factory")
    unregister = _register(client)
    try:
        created = await client.post("/v1/omni-agents", headers=HEADERS, json={})
        assert created.status_code == 200, created.text
        agent_id = created.json()["id"]
        activated = await client.post(f"/v1/omni-agents/{agent_id}/activate", headers=HEADERS)
        assert activated.status_code == 200, activated.text
        thread = _agent_in(db_uri, agent_id)
        for generic in ("Assistant", "New Agent", "agent"):
            failed, text = await _call(
                client,
                thread,
                INTRODUCE_TOOL_NAME,
                name=generic,
                icon="rivet",
                description="Watches PagerDuty alerts.",
            )
            assert failed and 'not "Agent", "Assistant" or "New Agent"' in text, text
        # Still unnamed after refusals, so a name for the job is accepted.
        failed, receipt = await _call(
            client,
            thread,
            INTRODUCE_TOOL_NAME,
            name="Alert Triage",
            icon="rivet",
            description="Watches PagerDuty alerts.",
            instructions=SEED,
        )
        assert not failed, receipt
        assert receipt["name"] == "Alert Triage"
    finally:
        for stop in unregister:
            stop()
