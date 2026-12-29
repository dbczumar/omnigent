"""Every agent keeps its own pixel-avatar icon; Omni keeps the starfish."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from omnigent.errors import ErrorCode, OmnigentError
from omnigent.server.omni_agents import (
    AGENT_ICONS,
    OMNI_AGENT_CONFIG_KEY,
    OMNI_ICON,
    OmniAgentService,
    pick_icon,
)
from omnigent.stores.project_store.sqlalchemy_store import SqlAlchemyProjectStore

ALICE = "alice@example.com"
AVATAR_POOL = Path(__file__).parents[2] / "web/src/shell/newSessionHome/pixelAvatarPool.ts"


def test_icons_match_the_web_avatar_pool_without_otto() -> None:
    """Guards that every stored icon names an avatar the web app can draw."""
    imported = re.findall(
        r"^import \{ (\w+) \} from \"@/components/pixelAvatars/avatars/",
        AVATAR_POOL.read_text(),
        re.M,
    )
    assert set(AGENT_ICONS) == set(imported) - {"otto"}
    assert len(AGENT_ICONS) == len(set(AGENT_ICONS))


def test_pick_is_stable_and_steps_past_taken_icons() -> None:
    first = pick_icon("agent-1")
    assert pick_icon("agent-1") == first
    assert pick_icon("agent-1", {first}) != first
    assert pick_icon("agent-1", set(AGENT_ICONS)) == first


def test_new_agents_store_different_icons_and_omni_is_the_starfish(db_uri: str) -> None:
    store = SqlAlchemyProjectStore(db_uri)
    agents = OmniAgentService(store)
    made = [agents.create(ALICE, name=f"Agent {n}") for n in range(5)]
    icons = [agent.icon for agent in made]
    assert len(set(icons)) == len(icons)
    for agent in made:
        project = store.get(agent.id, user_id=ALICE)
        assert project is not None
        assert project.config[OMNI_AGENT_CONFIG_KEY]["icon"] == agent.icon
        assert agent.to_response()["icon"] == agent.icon
    assert agents.ensure_omni(ALICE).icon == OMNI_ICON
    listed = {agent.id: agent.icon for agent in agents.list(ALICE)}
    assert listed == {
        agents.ensure_omni(ALICE).id: OMNI_ICON,
        **dict(zip((a.id for a in made), icons, strict=True)),
    }


def test_an_agent_from_before_icons_gets_one_stored_on_read(db_uri: str) -> None:
    store = SqlAlchemyProjectStore(db_uri)
    agents = OmniAgentService(store)
    kept = agents.create(ALICE, name="Kept")
    old = agents.create(ALICE, name="Old")
    project = store.get(old.id, user_id=ALICE)
    assert project is not None
    block = {k: v for k, v in project.config[OMNI_AGENT_CONFIG_KEY].items() if k != "icon"}
    store.update(old.id, user_id=ALICE, config={**project.config, OMNI_AGENT_CONFIG_KEY: block})

    first = {agent.id: agent.icon for agent in agents.list(ALICE)}
    assert first[old.id] in AGENT_ICONS and first[old.id] != kept.icon
    stored = store.get(old.id, user_id=ALICE)
    assert stored is not None and stored.config[OMNI_AGENT_CONFIG_KEY]["icon"] == first[old.id]
    assert {agent.id: agent.icon for agent in agents.list(ALICE)} == first


def test_a_failed_icon_write_still_lists_the_agent(db_uri: str, monkeypatch: Any) -> None:
    store = SqlAlchemyProjectStore(db_uri)
    agents = OmniAgentService(store)
    old = agents.create(ALICE, name="Old")
    project = store.get(old.id, user_id=ALICE)
    assert project is not None
    block = {k: v for k, v in project.config[OMNI_AGENT_CONFIG_KEY].items() if k != "icon"}
    store.update(old.id, user_id=ALICE, config={**project.config, OMNI_AGENT_CONFIG_KEY: block})

    def refuse(*args: Any, **kwargs: Any) -> None:
        raise OmnigentError("store is busy", code=ErrorCode.INTERNAL_ERROR)

    monkeypatch.setattr(agents, "_set_flags", refuse)
    listed = {agent.id: agent.icon for agent in agents.list(ALICE)}
    assert listed[old.id] in AGENT_ICONS
