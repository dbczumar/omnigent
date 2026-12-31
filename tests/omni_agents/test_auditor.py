"""An Omni Agent's auditor: it's added once, stays out of the other roles' guidance, and its
guidance is its own."""

from __future__ import annotations

import logging
from types import SimpleNamespace
from typing import Any

import pytest

from omnigent.errors import ErrorCode, OmnigentError
from omnigent.factory.identity_store import BACK_OFFICE_IDENTITY_UUID, ProjectIdentity
from omnigent.factory.role_guidance import (
    TICKET_WORK_INSTRUCTIONS,
    WORKER_CONFLICTS_SECTION,
    for_session,
)
from omnigent.omni_agents.auditor import (
    AUDITOR_INSTRUCTIONS,
    AUDITOR_SECTION,
    ensure_auditor,
)
from omnigent.omni_agents.back_office import BACK_OFFICE_SECTION
from omnigent.planes.project_records import AUDITOR_IDENTITY_UUID, AUDITOR_NAME
from omnigent.stores.project_store import FACTORY_CONFIG_KEY

PROJECT = "c" * 32
ROUTER = "d" * 32


class _Identities:
    def __init__(self, *, exists: bool = False, error: Exception | None = None) -> None:
        self.present = exists
        self.error = error
        self.created: list[dict[str, Any]] = []

    def identity_exists(self, project_id: str, identity_id: str) -> bool:
        return self.present

    def create_identity(self, project_id: str, **fields: Any) -> None:
        if self.error is not None:
            raise self.error
        self.created.append({"project_id": project_id, **fields})
        self.present = True


def _project(retired: bool = False) -> Any:
    settings: dict[str, Any] = {"enabled": True}
    if retired:
        settings["retired_roles"] = {AUDITOR_IDENTITY_UUID: {"retired_at": 1, "reason": "x"}}
    return SimpleNamespace(id=PROJECT, user_id="alice", config={FACTORY_CONFIG_KEY: settings})


def _factory(identities: _Identities) -> Any:
    return SimpleNamespace(identities=identities)


def test_ensure_auditor_adds_the_auditor_once() -> None:
    identities = _Identities()
    factory = _factory(identities)
    assert ensure_auditor(factory, _project())
    assert ensure_auditor(factory, _project())
    assert len(identities.created) == 1
    created = identities.created[0]
    assert created["identity_id"] == AUDITOR_IDENTITY_UUID
    assert created["name"] == AUDITOR_NAME
    assert created["instructions"] == AUDITOR_INSTRUCTIONS
    assert created["actor_user_id"] == "alice"


def test_ensure_auditor_is_skipped_while_it_is_retired() -> None:
    identities = _Identities()
    assert not ensure_auditor(_factory(identities), _project(retired=True))
    assert identities.created == []


def test_ensure_auditor_accepts_a_race_that_another_visit_won() -> None:
    identities = _Identities(
        error=OmnigentError("exists", code=ErrorCode.ALREADY_EXISTS),
    )
    identities.present = False

    def create(project_id: str, **fields: Any) -> None:
        identities.present = True
        raise OmnigentError("exists", code=ErrorCode.ALREADY_EXISTS)

    identities.create_identity = create  # type: ignore[method-assign]
    assert ensure_auditor(_factory(identities), _project())


def test_ensure_auditor_logs_and_continues_when_it_cannot_be_added(
    caplog: pytest.LogCaptureFixture,
) -> None:
    identities = _Identities(error=OmnigentError("no room", code=ErrorCode.INVALID_INPUT))
    with caplog.at_level(logging.WARNING):
        assert not ensure_auditor(_factory(identities), _project())
    assert "Couldn't add the auditor" in caplog.text


def _identity(identity_id: str) -> ProjectIdentity:
    return ProjectIdentity(
        project_id=PROJECT,
        id=identity_id,
        name="role",
        instructions="",
        session_overrides={},
        active_session_id=None,
        created_by_session_id=None,
        created_at=0,
        updated_at=None,
    )


def _guidance(identity_id: str) -> str:
    return for_session(_identity(identity_id), router_id=ROUTER, agent_board=True, settings={})


#: The heading ticket-work guidance opens with, which the other roles' guidance carries.
TICKET_WORK_HEADING = TICKET_WORK_INSTRUCTIONS.splitlines()[0]


def test_the_auditor_gets_its_own_section_and_no_ticket_work_text() -> None:
    text = _guidance(AUDITOR_IDENTITY_UUID)
    assert AUDITOR_SECTION in text
    assert TICKET_WORK_HEADING not in text
    assert WORKER_CONFLICTS_SECTION not in text
    assert BACK_OFFICE_SECTION not in text


def test_other_roles_do_not_get_the_auditor_section() -> None:
    assert AUDITOR_SECTION not in _guidance(BACK_OFFICE_IDENTITY_UUID)
    assert AUDITOR_SECTION not in _guidance("e" * 32)
    # A worker still gets its ticket-work text and its branch rules.
    worker = _guidance("e" * 32)
    assert TICKET_WORK_HEADING in worker
    assert WORKER_CONFLICTS_SECTION in worker


def test_the_auditor_section_is_a_bounded_plain_method() -> None:
    assert len(AUDITOR_SECTION) <= 2_500
    assert AUDITOR_SECTION.startswith("## Auditor")
    # Ids and ticket numbers never go in prompt text.
    assert "T-" not in AUDITOR_SECTION
    assert "omnigent_factory__ticket_create" in AUDITOR_SECTION
