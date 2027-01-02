"""The shared id, fingerprint and ref patterns every Omni Agent module validates against."""

from __future__ import annotations

import pytest

from omnigent.omni_agents import auditor, mandate_edits, skills, standing_approvals
from omnigent.omni_agents.auditor import compute_edit_fingerprint
from omnigent.omni_agents.learning_server_wiring import _safe_ref
from omnigent.omni_agents.learning_triggers import LearningLayer
from omnigent.omni_agents.mandate_edits import MandateEdit, edit_fingerprint
from omnigent.omni_agents.text_patterns import (
    CONTROL_CHARS_PATTERN,
    EDIT_FINGERPRINT_PATTERN,
    HEX_ID_PATTERN,
)


@pytest.mark.parametrize(
    ("value", "matches"),
    [("a" * 32, True), ("0123456789abcdef" * 2, True), ("A" * 32, False), ("a" * 31, False)],
)
def test_hex_id_pattern_is_exactly_32_lowercase_hex(value: str, matches: bool) -> None:
    assert bool(HEX_ID_PATTERN.fullmatch(value)) is matches
    assert HEX_ID_PATTERN.fullmatch("a" * 33) is None


def test_both_fingerprint_producers_match_the_one_pattern() -> None:
    audit = compute_edit_fingerprint(LearningLayer.SKILL, "kpi-triage", "after")
    mandate = edit_fingerprint(MandateEdit(operation="add_bullet", section="Voice", text="Brief."))
    assert EDIT_FINGERPRINT_PATTERN.fullmatch(audit)
    assert EDIT_FINGERPRINT_PATTERN.fullmatch(mandate)
    for bad in ("a" * 32, "a" * 63, "a" * 65, "A" * 64):
        assert EDIT_FINGERPRINT_PATTERN.fullmatch(bad) is None


def test_no_module_keeps_its_own_copy() -> None:
    for module in (auditor, mandate_edits, skills, standing_approvals):
        own = {
            name
            for name, value in vars(module).items()
            if getattr(value, "pattern", None) in {HEX_ID_PATTERN.pattern, r"[0-9a-f]{32,64}"}
            and value is not HEX_ID_PATTERN
        }
        assert own == set(), module.__name__
    assert not hasattr(mandate_edits, "EDIT_FINGERPRINT_PATTERN")


def test_control_characters_are_refused_in_a_cited_ref() -> None:
    assert CONTROL_CHARS_PATTERN.search("docs/run\x00book.md")
    assert CONTROL_CHARS_PATTERN.search("docs/runbook.md") is None
    assert not _safe_ref("docs/run\x7fbook.md")
    assert _safe_ref("docs/runbook.md")
