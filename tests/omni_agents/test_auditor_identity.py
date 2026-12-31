"""How a session is recognized as an agent's auditor or a person's audit helper.

The guardrails and fixes that build on the auditor tell its calls apart by these ids,
so they must be stable, distinct from every other identity id, and checked against the
role's active session.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import Any

import pytest

from omnigent.omni_agents.auditor import (
    AUDIT_HELPERS_SETTING,
    AuditCaller,
    audit_caller,
    audit_caller_for_identity,
    audit_helper_identity_id,
    audit_helpers,
)
from omnigent.planes.project_records import (
    AUDITOR_IDENTITY_UUID,
    BACK_OFFICE_IDENTITY_UUID,
    LEAD_IDENTITY_UUID,
    identity_key,
)
from omnigent.stores.project_store import FACTORY_CONFIG_KEY

PROJECT = "a" * 32
OTHER_PROJECT = "b" * 32


def test_the_auditor_has_its_own_reserved_id() -> None:
    assert AUDITOR_IDENTITY_UUID not in {LEAD_IDENTITY_UUID, BACK_OFFICE_IDENTITY_UUID}
    assert identity_key(AUDITOR_IDENTITY_UUID) == AUDITOR_IDENTITY_UUID


def test_a_helper_id_is_stable_per_person_and_project() -> None:
    first = audit_helper_identity_id(PROJECT, "ann@example.com")
    assert first == audit_helper_identity_id(PROJECT, "ann@example.com")
    assert first != audit_helper_identity_id(PROJECT, "bob@example.com")
    assert first != audit_helper_identity_id(OTHER_PROJECT, "ann@example.com")
    # A stored id: it parses as one, and its version keeps it apart from generated ids.
    assert identity_key(first) == first
    assert uuid.UUID(hex=first).version == 5


def test_the_auditor_is_recognized_by_its_id() -> None:
    assert audit_caller_for_identity(AUDITOR_IDENTITY_UUID, {}, PROJECT) == AuditCaller(
        kind="auditor", identity_id=AUDITOR_IDENTITY_UUID
    )


def test_a_helper_is_recognized_with_the_person_it_audits_for() -> None:
    helper = audit_helper_identity_id(PROJECT, "ann@example.com")
    settings = {AUDIT_HELPERS_SETTING: {helper: "ann@example.com"}}
    assert audit_caller_for_identity(helper, settings, PROJECT) == AuditCaller(
        kind="helper", identity_id=helper, person_id="ann@example.com"
    )


@pytest.mark.parametrize(
    "identity",
    # A fixed generated-style id, so every test worker collects the same cases.
    [None, LEAD_IDENTITY_UUID, BACK_OFFICE_IDENTITY_UUID, "3f1c2a9e8b7d4c6fa5e4d3c2b1a09876"],
)
def test_other_roles_are_not_audit_callers(identity: str | None) -> None:
    helper = audit_helper_identity_id(PROJECT, "ann@example.com")
    settings = {AUDIT_HELPERS_SETTING: {helper: "ann"}}
    assert audit_caller_for_identity(identity, settings, PROJECT) is None


def test_a_helper_id_not_in_the_settings_is_not_a_helper() -> None:
    assert audit_caller_for_identity(audit_helper_identity_id(PROJECT, "ann"), {}, PROJECT) is None


def test_a_role_recorded_under_someone_elses_name_is_not_their_helper() -> None:
    # Only the id derived for that person on this project counts as their helper.
    other_role = uuid.uuid4().hex
    bobs_helper = audit_helper_identity_id(PROJECT, "bob")
    settings = {AUDIT_HELPERS_SETTING: {other_role: "ann", bobs_helper: "ann"}}
    assert audit_helpers(settings, PROJECT) == {}
    assert audit_caller_for_identity(other_role, settings, PROJECT) is None
    # Nor does a helper from another project.
    elsewhere = audit_helper_identity_id(OTHER_PROJECT, "ann")
    assert audit_helpers({AUDIT_HELPERS_SETTING: {elsewhere: "ann"}}, PROJECT) == {}


def test_a_helper_id_ignores_how_the_project_id_is_spelled() -> None:
    dashed = str(uuid.UUID(hex=PROJECT))
    assert audit_helper_identity_id(dashed, "ann") == audit_helper_identity_id(PROJECT, "ann")
    with pytest.raises(ValueError):
        audit_helper_identity_id("not an id", "ann")


def test_malformed_helper_settings_are_ignored() -> None:
    helper = audit_helper_identity_id(PROJECT, "ann")
    assert audit_helpers({AUDIT_HELPERS_SETTING: ["not", "a", "map"]}, PROJECT) == {}
    assert audit_helpers({AUDIT_HELPERS_SETTING: {helper: "", "bad id": "ann"}}, PROJECT) == {}


class _Factory:
    """Stands in for the Factory runtime's two reads, so the lookup is tested alone."""

    def __init__(self, identity: str | None, config: dict[str, Any] | None) -> None:
        self._identity = identity
        self._config = config

    def session_identity(self, session_id: str, project_id: str) -> str | None:
        return self._identity if project_id == PROJECT else None

    def project(self, project_id: str) -> Any:
        return None if self._config is None else SimpleNamespace(config=self._config)


def test_audit_caller_reads_the_sessions_active_identity() -> None:
    factory: Any = _Factory(AUDITOR_IDENTITY_UUID, {})
    assert audit_caller(factory, "s1", PROJECT) == AuditCaller(
        kind="auditor", identity_id=AUDITOR_IDENTITY_UUID
    )
    # Not the role's active session (or another project's): not the auditor.
    assert audit_caller(_Factory(None, {}), "s1", PROJECT) is None  # type: ignore[arg-type]
    assert audit_caller(factory, "s1", OTHER_PROJECT) is None


def test_audit_caller_reads_helpers_from_the_projects_factory_settings() -> None:
    helper = audit_helper_identity_id(PROJECT, "ann@example.com")
    config = {FACTORY_CONFIG_KEY: {AUDIT_HELPERS_SETTING: {helper: "ann@example.com"}}}
    factory: Any = _Factory(helper, config)
    assert audit_caller(factory, "s1", PROJECT) == AuditCaller(
        kind="helper", identity_id=helper, person_id="ann@example.com"
    )
