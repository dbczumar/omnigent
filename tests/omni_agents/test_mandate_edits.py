from __future__ import annotations

import re
from datetime import UTC, datetime

import pytest

from omnigent.errors import ErrorCode, OmnigentError
from omnigent.omni_agents.mandate_edits import (
    EDIT_FINGERPRINT_PATTERN,
    MANDATE_MAX_BYTES,
    MANDATE_TARGET_BYTES,
    MANDATE_TARGET_TOKENS,
    MandateEdit,
    MandateHistory,
    apply_mandate_edit,
    detect_duplicate_bullet,
    edit_fingerprint,
    edit_mandate,
    estimate_tokens,
    is_blocked_by_undo,
    mandate_size,
    over_target_note,
    undo_mandate_edit,
    validate_mandate_size,
)

MANDATE = """\
Be direct and brief.

## Autonomy
- Rebase open pull requests without asking.
- Never merge without a green test run.

## Voice
- Plain words.
"""


def _apply(**kwargs: str) -> str:
    return apply_mandate_edit(MANDATE, MandateEdit(**kwargs))


def _invalid(**kwargs: str) -> OmnigentError:
    with pytest.raises(OmnigentError) as caught:
        _apply(**kwargs)
    assert caught.value.code == ErrorCode.INVALID_INPUT
    return caught.value


def test_replace_bullet_changes_only_that_bullet() -> None:
    result = _apply(operation="replace_bullet", bullet="green test", text="Merge when green.")
    assert "- Merge when green." in result
    assert "green test run" not in result
    assert (
        result.replace("- Merge when green.", "- Never merge without a green test run.") == MANDATE
    )


def test_add_bullet_appends_to_the_section() -> None:
    result = _apply(operation="add_bullet", section="Voice", text="- No jargon.")
    assert "## Voice\n- Plain words.\n- No jargon.\n" in result


def test_add_bullet_needs_a_section_when_there_are_sections() -> None:
    _invalid(operation="add_bullet", text="x")


def test_add_bullet_starts_a_list_in_an_empty_section() -> None:
    result = apply_mandate_edit(
        "## Rules\nSome prose.\n",
        MandateEdit(operation="add_bullet", section="Rules", text="One."),
    )
    assert result == "## Rules\nSome prose.\n\n- One.\n"


def test_numbered_list_continues_its_numbering() -> None:
    result = apply_mandate_edit(
        "1. First\n2. Second\n", MandateEdit(operation="add_bullet", text="Third")
    )
    assert result == "1. First\n2. Second\n3. Third\n"


def test_remove_bullet() -> None:
    result = _apply(operation="remove_bullet", bullet="Rebase open")
    assert "Rebase" not in result
    assert "- Never merge" in result


def test_remove_bullet_with_nested_bullets_is_refused() -> None:
    mandate = "## R\n- Parent\n  - Child\n"
    with pytest.raises(OmnigentError, match="bullets under it"):
        apply_mandate_edit(mandate, MandateEdit(operation="remove_bullet", bullet="Parent"))


def test_ambiguous_and_missing_bullets_are_refused() -> None:
    assert "More than one" in _invalid(operation="remove_bullet", bullet="e").message
    assert "No bullet" in _invalid(operation="remove_bullet", bullet="nothing like it").message


def test_duplicate_bullet_is_refused() -> None:
    error = _invalid(operation="add_bullet", section="Voice", text="plain   WORDS.")
    assert "already there" in error.message
    assert detect_duplicate_bullet(MANDATE, "- plain words.")
    assert not detect_duplicate_bullet(MANDATE, "Fancy words.")


def test_section_operations() -> None:
    replaced = _apply(operation="replace_section", section="Voice", text="- Warm.")
    assert "## Voice\n- Warm.\n" in replaced
    assert "Plain words" not in replaced
    added = _apply(operation="add_section", section="Sources", text="- Cite them.")
    assert added.endswith("## Voice\n- Plain words.\n\n## Sources\n- Cite them.\n")
    removed = _apply(operation="remove_section", section="autonomy")
    assert "Autonomy" not in removed
    assert "## Voice" in removed
    assert "already headed" in _invalid(operation="add_section", section="Voice", text="x").message
    assert "No section" in _invalid(operation="replace_section", section="Nope", text="x").message


def test_opening_operations() -> None:
    replaced = _apply(operation="replace_opening", text="Be thorough.")
    assert replaced.startswith("Be thorough.\n\n## Autonomy")
    removed = _apply(operation="remove_opening")
    assert removed.startswith("## Autonomy")
    with pytest.raises(OmnigentError, match="unheaded"):
        apply_mandate_edit("## A\n- x\n", MandateEdit(operation="remove_opening"))


def test_headings_inside_code_fences_are_ignored() -> None:
    mandate = "## A\n```\n## B\n- not a bullet\n```\n- real\n"
    with pytest.raises(OmnigentError, match="No section"):
        apply_mandate_edit(mandate, MandateEdit(operation="remove_section", section="B"))
    result = apply_mandate_edit(mandate, MandateEdit(operation="remove_bullet", bullet="real"))
    assert "- not a bullet" in result


def test_naming_a_skill_in_a_rule_is_allowed() -> None:
    result = _apply(operation="add_bullet", section="Voice", text="Use the `release-check` skill.")
    assert "`release-check` skill" in result


def test_crlf_mandates_keep_their_line_endings() -> None:
    mandate = "## A\r\n- one\r\n"
    result = apply_mandate_edit(
        mandate, MandateEdit(operation="add_bullet", section="A", text="two")
    )
    assert result == "## A\r\n- one\r\n- two\r\n"


def test_size_and_over_target_note() -> None:
    assert MANDATE_TARGET_TOKENS == 1_500
    assert estimate_tokens("abcd" * 10) == 10
    assert over_target_note(MANDATE) is None
    big = "- " + "x" * MANDATE_TARGET_BYTES
    assert mandate_size(big).over_target
    note = over_target_note(big)
    assert note is not None and "1,500-token target" in note
    assert validate_mandate_size(MANDATE).estimated_tokens == estimate_tokens(MANDATE)
    with pytest.raises(OmnigentError):
        validate_mandate_size("x" * 40_000)


NOW = datetime(2026, 1, 1, tzinfo=UTC)


def test_every_edit_is_a_revision() -> None:
    history = MandateHistory(mandate=MANDATE)
    edit = MandateEdit(operation="add_bullet", section="Voice", text="No jargon.")
    revision = edit_mandate(history, edit, actor="auditor", reason="jargon complaints", now=NOW)
    assert history.revisions == [revision]
    assert revision.before_text == MANDATE
    assert revision.after_text == history.mandate
    assert (revision.actor, revision.reason, revision.created_at, revision.undone) == (
        "auditor",
        "jargon complaints",
        NOW,
        False,
    )


def test_undo_reverts_and_blocks_redo() -> None:
    history = MandateHistory(mandate=MANDATE)
    edit = MandateEdit(operation="add_bullet", section="Voice", text="No jargon.")
    revision = edit_mandate(history, edit, actor="auditor", reason="r")
    undone = undo_mandate_edit(
        history, revision.revision_id, "pat", reason="I like jargon", now=NOW
    )
    assert history.mandate == MANDATE
    assert undone.undone
    assert history.revisions == [undone]
    record = history.do_not_redo[edit_fingerprint(edit)]
    assert (record.undone_by, record.reason, record.undone_at) == ("pat", "I like jargon", NOW)
    # The same change, however it is spaced or cased, is blocked.
    respaced = MandateEdit(operation="add_bullet", section=" voice ", text="no   jargon.")
    assert is_blocked_by_undo(history, respaced)
    with pytest.raises(OmnigentError) as caught:
        edit_mandate(history, respaced, actor="auditor", reason="again")
    assert caught.value.code == ErrorCode.CONFLICT
    assert history.mandate == MANDATE
    # A person deliberately redoing it clears the block.
    edit_mandate(history, edit, actor="pat", reason="changed my mind", redo_undone=True)
    assert not is_blocked_by_undo(history, edit)
    assert "- No jargon." in history.mandate


def _undone_by_pat() -> tuple[MandateHistory, MandateEdit]:
    history = MandateHistory(mandate=MANDATE)
    edit = MandateEdit(operation="add_bullet", section="Voice", text="No jargon.")
    revision = edit_mandate(history, edit, actor="auditor", reason="r")
    undo_mandate_edit(history, revision.revision_id, "pat", reason="I like jargon", now=NOW)
    return history, edit


@pytest.mark.parametrize("actor", ["auditor", "sam", ""])
def test_only_the_undoer_or_a_manager_may_redo_an_undone_edit(actor: str) -> None:
    history, edit = _undone_by_pat()
    with pytest.raises(OmnigentError) as caught:
        edit_mandate(history, edit, actor=actor, reason="again", redo_undone=True)
    assert caught.value.code == ErrorCode.FORBIDDEN
    assert is_blocked_by_undo(history, edit)
    assert history.mandate == MANDATE


def test_a_manager_may_redo_someone_elses_undone_edit() -> None:
    history, edit = _undone_by_pat()
    edit_mandate(
        history, edit, actor="sam", reason="approved", redo_undone=True, actor_is_manager=True
    )
    assert not is_blocked_by_undo(history, edit)
    assert "- No jargon." in history.mandate


def test_manager_flag_alone_does_not_skip_the_redo_request() -> None:
    history, edit = _undone_by_pat()
    with pytest.raises(OmnigentError) as caught:
        edit_mandate(history, edit, actor="sam", reason="again", actor_is_manager=True)
    assert caught.value.code == ErrorCode.CONFLICT


def test_fingerprint_is_a_lowercase_sha256_hex_digest_and_deterministic() -> None:
    edit = MandateEdit(operation="replace_bullet", section="Voice", bullet="Plain", text="Brief.")
    fingerprint = edit_fingerprint(edit)
    assert re.fullmatch(r"[0-9a-f]{64}", fingerprint)
    assert EDIT_FINGERPRINT_PATTERN.fullmatch(fingerprint)
    # The self-auditor's persistent do-not-redo records accept 32-64 hex chars.
    assert re.fullmatch(r"[0-9a-f]{32,64}", fingerprint)
    assert fingerprint == edit_fingerprint(MandateEdit(**edit.model_dump()))
    respaced = MandateEdit(
        operation="replace_bullet", section=" VOICE ", bullet="plain", text="brief. "
    )
    assert edit_fingerprint(respaced) == fingerprint
    assert edit_fingerprint(edit.model_copy(update={"text": "Briefer."})) != fingerprint


def test_undo_keeps_later_edits() -> None:
    history = MandateHistory(mandate=MANDATE)
    first = edit_mandate(
        history,
        MandateEdit(operation="replace_bullet", bullet="Rebase", text="Rebase only my PRs."),
        actor="auditor",
        reason="r",
    )
    edit_mandate(
        history,
        MandateEdit(operation="add_bullet", section="Voice", text="No jargon."),
        actor="pat",
        reason="r",
    )
    undo_mandate_edit(history, first.revision_id, "pat")
    assert "- Rebase open pull requests without asking." in history.mandate
    assert "- No jargon." in history.mandate


def test_undo_refuses_when_later_edits_changed_the_same_rule() -> None:
    history = MandateHistory(mandate=MANDATE)
    first = edit_mandate(
        history,
        MandateEdit(operation="replace_bullet", bullet="Rebase", text="Rebase mine."),
        actor="auditor",
        reason="r",
    )
    edit_mandate(
        history,
        MandateEdit(operation="replace_bullet", bullet="Rebase mine", text="Rebase none."),
        actor="pat",
        reason="r",
    )
    with pytest.raises(OmnigentError) as caught:
        undo_mandate_edit(history, first.revision_id, "pat")
    assert caught.value.code == ErrorCode.CONFLICT


def test_undo_twice_and_unknown_revisions_are_refused() -> None:
    history = MandateHistory(mandate=MANDATE)
    revision = edit_mandate(
        history, MandateEdit(operation="remove_bullet", bullet="Plain"), actor="a", reason="r"
    )
    undo_mandate_edit(history, revision.revision_id, "pat")
    assert "- Plain words." in history.mandate
    with pytest.raises(OmnigentError, match="already undone"):
        undo_mandate_edit(history, revision.revision_id, "pat")
    with pytest.raises(OmnigentError) as caught:
        undo_mandate_edit(history, "nope", "pat")
    assert caught.value.code == ErrorCode.NOT_FOUND


def test_no_op_edit_is_refused() -> None:
    history = MandateHistory(mandate=MANDATE)
    with pytest.raises(OmnigentError, match="doesn't change"):
        edit_mandate(
            history,
            MandateEdit(operation="replace_bullet", bullet="Plain", text="Plain words."),
            actor="a",
            reason="r",
        )
    assert history.revisions == []


def test_hard_limit_matches_the_project_store() -> None:
    from omnigent.factory.project_settings import PROJECT_MANDATE_MAX_BYTES

    assert MANDATE_MAX_BYTES == PROJECT_MANDATE_MAX_BYTES
