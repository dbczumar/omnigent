"""A shared project's response marks an Omni Agent's backing project, whatever its name."""

from __future__ import annotations

from omnigent.entities import Project
from omnigent.server.auth import LEVEL_READ
from omnigent.server.routes.projects import shared_project_response

AGENT_PROJECT_ID = "f5d2322d85bf4c0e9a1b7e3d6c2a8f01"


def _project(project_id: str, name: str, config: dict) -> Project:
    return Project(
        id=project_id,
        name=name,
        user_id="bob@example.com",
        created_at=1,
        updated_at=None,
        config=config,
    )


def test_shared_agent_project_is_marked_with_its_id_even_without_a_display_name() -> None:
    agent = _project(
        AGENT_PROJECT_ID,
        AGENT_PROJECT_ID,
        {"omni_agent": {"name": "UX test"}, "lead": "Dana"},
    )

    response = shared_project_response(agent, LEVEL_READ)

    assert response["omni_agent_id"] == AGENT_PROJECT_ID
    assert response["shared"] is True
    # The header keeps only its own config keys, so the agent block itself is not sent.
    assert "omni_agent" not in response["config"]


def test_shared_ordinary_project_is_not_marked() -> None:
    project = _project("a" * 32, "Shared launch plan", {"lead": "Dana"})

    assert shared_project_response(project, LEVEL_READ)["omni_agent_id"] is None
