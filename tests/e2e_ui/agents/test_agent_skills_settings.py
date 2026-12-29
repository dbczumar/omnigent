"""E2E: an agent's Skills section on its Settings page.

The owner sees a skill with Edit and Delete, saves a new description, and deletes
the skill to reach the empty state. A shared Editor sees the same skill read-only.
Skills and sharing go through the real routes on a multi-user server, and the
browser loads the real SPA.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from playwright.sync_api import Browser, Locator, expect

from tests._helpers.browser import user_page
from tests.e2e_ui.collaboration._multi_user_server import (
    ADMIN_EMAIL,
    MultiUserServer,
    spawn_multi_user_server,
)

_OWNER = {"X-Forwarded-Email": ADMIN_EMAIL}
_EDITOR_EMAIL = "sam@ui.test"
_EDITOR = {"X-Forwarded-Email": _EDITOR_EMAIL}
_SKILL = "review-migrations"
_DESCRIPTION = "Checks schema migrations before they ship."
_EDITED_DESCRIPTION = "Checks migration lock times before they ship."
_INSTRUCTIONS = "Read the migration. Check the lock time on the largest table."


@pytest.fixture(scope="module")
def multi_user_server(
    built_spa: None,
    mock_llm_server_url: str,
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[MultiUserServer]:
    """A non-single-user server with Factory on, so agents keep skills and can be shared."""
    server_tmp = tmp_path_factory.mktemp("e2e_ui_agent_skills_settings")
    yield from spawn_multi_user_server(
        mock_llm_server_url, server_tmp, extra_server_env={"OMNIGENT_FEATURES": "factory"}
    )


def _seeded_agent(server: MultiUserServer) -> dict[str, Any]:
    """An owner's agent with its board on and one skill saved, as its owner's chat would."""
    created = httpx.post(
        f"{server.base_url}/v1/omni-agents",
        json={"name": f"Skills agent {uuid.uuid4().hex[:6]}", "description": "Ships releases."},
        headers=_OWNER,
        timeout=30.0,
    )
    created.raise_for_status()
    agent = created.json()
    httpx.post(
        f"{server.base_url}/v1/omni-agents/{agent['id']}/activate", headers=_OWNER, timeout=30.0
    ).raise_for_status()
    httpx.put(
        f"{server.base_url}/v1/omni-agents/{agent['id']}/skills/{_SKILL}",
        json={"description": _DESCRIPTION, "instructions": _INSTRUCTIONS},
        headers=_OWNER,
        timeout=30.0,
    ).raise_for_status()
    return agent


def _skill_detail(
    server: MultiUserServer, agent_id: str, headers: dict[str, str]
) -> dict[str, Any]:
    resp = httpx.get(
        f"{server.base_url}/v1/omni-agents/{agent_id}/skills/{_SKILL}",
        headers=headers,
        timeout=30.0,
    )
    resp.raise_for_status()
    return resp.json()


def _screenshot(section: Locator, name: str) -> None:
    folder = os.environ.get("OMNIGENT_E2E_SCREENSHOT_DIR")
    if folder:
        section.screenshot(path=str(Path(folder) / f"{name}.png"))


@pytest.mark.parametrize(
    ("viewport", "phone"),
    [({"width": 1280, "height": 900}, False), ({"width": 390, "height": 844}, True)],
    ids=["desktop", "phone"],
)
def test_owner_edits_and_deletes_a_skill_on_the_settings_page(
    browser: Browser,
    multi_user_server: MultiUserServer,
    viewport: dict[str, int],
    phone: bool,
) -> None:
    server = multi_user_server
    agent = _seeded_agent(server)
    shot = f"agent-skills-{'phone' if phone else 'desktop'}"

    with user_page(browser, headers=_OWNER, viewport=viewport) as page:
        page.goto(f"{server.public_url}/agents/{agent['id']}")
        section = page.get_by_test_id("agent-settings-skills")
        row = section.get_by_test_id(f"agent-settings-skill-{_SKILL}")
        expect(row).to_contain_text(_DESCRIPTION, timeout=30_000)
        expect(row.get_by_role("button", name="Edit", exact=True)).to_be_visible()
        expect(row.get_by_role("button", name="Delete", exact=True)).to_be_visible()
        if phone:
            box = row.get_by_role("button", name="Edit", exact=True).bounding_box()
            assert box is not None
            assert box["height"] >= 44, box
        _screenshot(section, f"{shot}-list")

        row.get_by_role("button", name="Edit", exact=True).click()
        description = page.get_by_label(f"Description of {_SKILL}")
        description.fill(_EDITED_DESCRIPTION)
        page.get_by_role("button", name="Save skill", exact=True).click()
        expect(row).to_contain_text(_EDITED_DESCRIPTION)
        saved = _skill_detail(server, agent["id"], _OWNER)
        assert saved["description"] == _EDITED_DESCRIPTION, saved
        assert saved["instructions"] == _INSTRUCTIONS, saved

        row.get_by_role("button", name="Delete", exact=True).click()
        row.get_by_role("button", name="Delete skill", exact=True).click()
        expect(section.get_by_test_id("agent-settings-skills-empty")).to_be_visible(timeout=30_000)
        expect(section).to_contain_text(
            "No skills yet. The agent saves skills as it learns procedures."
        )
        _screenshot(section, f"{shot}-empty")

    gone = httpx.get(
        f"{server.base_url}/v1/omni-agents/{agent['id']}/skills", headers=_OWNER, timeout=30.0
    )
    gone.raise_for_status()
    assert gone.json()["data"] == []


def test_an_editor_sees_the_skills_read_only(
    browser: Browser, multi_user_server: MultiUserServer
) -> None:
    server = multi_user_server
    agent = _seeded_agent(server)
    # The editor signs in once so the server knows them, then the owner shares with them.
    httpx.get(f"{server.base_url}/v1/me", headers=_EDITOR, timeout=30.0).raise_for_status()
    shared = httpx.put(
        f"{server.base_url}/v1/projects/{agent['project_id']}/factory/shares/{_EDITOR_EMAIL}",
        json={"level": "editor"},
        headers=_OWNER,
        timeout=30.0,
    )
    shared.raise_for_status()

    with user_page(browser, headers=_EDITOR) as page:
        page.goto(f"{server.public_url}/agents/{agent['id']}")
        row = page.get_by_test_id("agent-settings-skills").get_by_test_id(
            f"agent-settings-skill-{_SKILL}"
        )
        expect(row).to_contain_text(_DESCRIPTION, timeout=30_000)
        expect(row.get_by_role("button")).to_have_count(0)
        expect(page.get_by_test_id("agent-settings-skills")).not_to_contain_text("Edit")
