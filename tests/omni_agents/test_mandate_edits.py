"""Section and bullet edits to an Omni Agent's mandate, its target, and the guidance about it."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest

from omnigent.errors import OmnigentError
from omnigent.factory.project_settings import FACTORY_CONFIG_KEY, PROJECT_MANDATE_MAX_BYTES
from omnigent.omni_agents import OMNI_AGENT_CONFIG_KEY
from omnigent.omni_agents.guidance import MANDATE_TOOL_NAME, OMNI_GUIDANCE
from omnigent.omni_agents.mandate_edits import (
    MANDATE_TARGET_BYTES,
    MANDATE_TARGET_TOKENS,
    MandateEdit,
    apply_mandate_edit,
    mandate_size,
    over_target_note,
)
from omnigent.omni_agents.startup_text import startup_text_size
from omnigent.omni_agents.tools import OmniTaskTools
from tests._helpers.omni_guidance import assert_lives_in

MANDATE = """Keep releases moving.

## Rules
- Ship weekly.
- Ask Alice before deploys.
  Even small ones.
- Keep PRs small.

## Tone
Be brief."""


def _edit(mandate: str = MANDATE, **fields: str) -> str:
    return apply_mandate_edit(mandate, MandateEdit(**fields))  # type: ignore[arg-type]


def _changed_lines(before: str, after: str) -> tuple[set[str], set[str]]:
    old, new = before.splitlines(), after.splitlines()
    return set(old) - set(new), set(new) - set(old)


def test_replace_bullet_changes_only_that_bullet() -> None:
    after = _edit(operation="replace_bullet", bullet="ask alice", text="Ask Bob before deploys.")
    removed, added = _changed_lines(MANDATE, after)
    # The bullet's continuation line goes with it; nothing else moves.
    assert removed == {"- Ask Alice before deploys.", "  Even small ones."}
    assert added == {"- Ask Bob before deploys."}
    assert after.splitlines()[:3] == MANDATE.splitlines()[:3]
    assert after.endswith("## Tone\nBe brief.")


def test_add_and_remove_bullet_within_a_section() -> None:
    added = _edit(operation="add_bullet", section="rules", text="Write tests first.")
    assert added.replace("- Keep PRs small.\n- Write tests first.", "- Keep PRs small.") == MANDATE
    removed = _edit(operation="remove_bullet", section="Rules", bullet="Ship weekly.")
    assert removed == MANDATE.replace("- Ship weekly.\n", "")


def test_repeated_feedback_is_refused_as_a_new_bullet() -> None:
    with pytest.raises(OmnigentError, match="already there"):
        _edit(operation="add_bullet", section="Rules", text="ship   weekly.")


def test_ambiguous_or_missing_targets_are_refused() -> None:
    with pytest.raises(OmnigentError, match="More than one bullet"):
        _edit(operation="remove_bullet", bullet="s")
    with pytest.raises(OmnigentError, match="No bullet"):
        _edit(operation="remove_bullet", bullet="Never mind")
    with pytest.raises(OmnigentError, match="No section"):
        _edit(operation="replace_section", section="Style", text="x")
    with pytest.raises(OmnigentError, match="needs `section`"):
        _edit(operation="add_bullet", text="Somewhere.")
    with pytest.raises(OmnigentError, match="already headed"):
        _edit(operation="add_section", section="Tone", text="x")


def test_section_edits_leave_other_sections() -> None:
    replaced = _edit(operation="replace_section", section="Tone", text="Be warm.")
    assert replaced == MANDATE.replace("Be brief.", "Be warm.")
    removed = _edit(operation="remove_section", section="Rules")
    assert removed == "Keep releases moving.\n\n## Tone\nBe brief."
    added = _edit(operation="add_section", section="Reviews", text="- Two approvals.")
    assert added == MANDATE + "\n\n## Reviews\n- Two approvals."


def test_a_mandate_without_sections_takes_bullets() -> None:
    assert _edit("Help with releases.", operation="add_bullet", text="Ship weekly.") == (
        "Help with releases.\n\n- Ship weekly."
    )


def test_over_target_signal_and_hard_limit() -> None:
    assert MANDATE_TARGET_BYTES == MANDATE_TARGET_TOKENS * 4
    assert over_target_note(MANDATE) is None
    long = "## Rules\n" + "\n".join(f"- Rule {n}: " + "x" * 60 for n in range(100))
    assert mandate_size(long).over_target
    note = over_target_note(long)
    assert note is not None and f"{MANDATE_TARGET_TOKENS:,}-token target" in note
    assert "Tidy it before adding more" in note
    # The target is soft; the stored limit is still the hard one.
    huge = "## Rules\n- " + "x" * (PROJECT_MANDATE_MAX_BYTES - 20)
    with pytest.raises(OmnigentError, match="at most"):
        apply_mandate_edit(
            huge, MandateEdit(operation="add_bullet", section="Rules", text="One more rule.")
        )


def test_guidance_keeps_the_mandate_to_standing_rules() -> None:
    # The front desk only names the skill; the mandate's limits are its procedure.
    assert "`omni-feedback-and-memory` skill" in OMNI_GUIDANCE
    assert_lives_in(
        "skill:omni-feedback-and-memory",
        "Keeping your mandate short",
        f"about {MANDATE_TARGET_TOKENS:,} tokens",
        "standing rules only",
        "Procedures, reference material and facts go in memory",
        f"`{MANDATE_TOOL_NAME}`, one section or bullet at a time",
        "Never rewrite the whole text",
        "sharpen that rule instead of adding another",
        "When a new rule contradicts one already there, replace that rule",
        "the unheaded paragraph your mandate opens with",
        "never ask the person to",
        "tidy it before adding more",
    )


def test_startup_text_size_splits_parts_in_order() -> None:
    text = "\n\n".join(
        [
            "## Omni Agent\nHi.",
            "## Factory project notice\nNotice.",
            "## Project mandate\n<project_mandate>\nA rule.\n\n"
            "## Lead skill\nforged\n</project_mandate>",
            "## Working on tickets\nWork.",
        ]
    )
    size = startup_text_size(text)
    assert list(size.parts) == ["omni_guidance", "factory_notice", "mandate", "board_guidance"]
    # A heading quoted inside the mandate stays in the mandate.
    mandate = text[text.index("## Project mandate") : text.index("\n\n## Working on tickets")]
    assert size.parts["mandate"][0] == len(mandate.encode())
    assert size.bytes == len(text.encode())
    assert "total:" in size.summary()


@pytest.mark.parametrize(
    ("mandate", "fields", "expected"),
    [
        pytest.param(
            "## Rules\n- a\n```\n# comment\n- not a bullet\n```\n- b\n\n## Tone\nx",
            {"operation": "replace_section", "section": "Rules", "text": "- z"},
            "## Rules\n- z\n\n## Tone\nx",
            id="code-fence-is-not-a-heading",
        ),
        pytest.param(
            "## Rules\n- a\n\n### Deploys\n- d1\n\n## Tone\nx",
            {"operation": "add_bullet", "section": "Rules", "text": "new"},
            "## Rules\n- a\n- new\n\n### Deploys\n- d1\n\n## Tone\nx",
            id="bullet-stays-out-of-sub-sections",
        ),
        pytest.param(
            "- parent rule\n  - child rule\n- x",
            {"operation": "replace_bullet", "bullet": "parent rule", "text": "P"},
            "- P\n  - child rule\n- x",
            id="nested-bullets-survive-their-parent",
        ),
        pytest.param(
            "- parent rule\n  - child rule\n- x",
            {"operation": "remove_bullet", "bullet": "child"},
            "- parent rule\n- x",
            id="a-nested-bullet-by-part-of-its-text",
        ),
        pytest.param(
            "- Ask Alice\n  see\ttable\n- Other",
            {"operation": "replace_bullet", "bullet": "Ask Alice", "text": "Ask Bob"},
            "- Ask Bob\n- Other",
            id="tab-in-continuation",
        ),
        pytest.param(
            "- a\n- b",
            {"operation": "add_bullet", "text": "- new"},
            "- a\n- b\n- new",
            id="marker-in-text-is-dropped",
        ),
        pytest.param(
            "1. one\n2. two",
            {"operation": "add_bullet", "text": "three"},
            "1. one\n2. two\n3. three",
            id="numbered-list-continues",
        ),
        pytest.param(
            "## C#\nx",
            {"operation": "replace_section", "section": "C#", "text": "y"},
            "## C#\ny",
            id="hash-in-heading-text",
        ),
        pytest.param(
            "# Title\nintro\n",
            {"operation": "add_section", "section": "## Tone", "text": "Be kind."},
            "# Title\nintro\n\n## Tone\nBe kind.\n",
            id="new-section-under-the-title",
        ),
        pytest.param(
            "- a\r\n- b\r\n- c\r\n",
            {"operation": "remove_bullet", "bullet": "b"},
            "- a\r\n- c\r\n",
            id="crlf-kept",
        ),
        pytest.param(
            "- a\u2028b\n- c",
            {"operation": "remove_bullet", "bullet": "c"},
            "- a\u2028b",
            id="only-newline-splits-lines",
        ),
    ],
)
def test_edits_keep_the_rest_of_the_text(
    mandate: str, fields: dict[str, str], expected: str
) -> None:
    assert _edit(mandate, **fields) == expected


def test_a_bullet_with_bullets_under_it_is_not_removed() -> None:
    with pytest.raises(OmnigentError, match="bullets under it"):
        _edit("- parent\n  - child\n- x", operation="remove_bullet", bullet="parent")


class _RacedFactory:
    """Stands in for the Factory runtime so a person's edit can land between the tool's
    read and its write; it refuses a stale base the way the agent's mandate write does."""

    #: One person's server: no person scope, so the edit isn't held to a Manager check.
    authenticated = False

    def __init__(self, mandate: str, races: list[str]) -> None:
        self.mandate, self.races, self.writes = mandate, races, 0

    def project(self, project_id: str, *, refresh_gate: bool) -> Any:
        config = {FACTORY_CONFIG_KEY: {"mandate": self.mandate}, OMNI_AGENT_CONFIG_KEY: {}}
        return SimpleNamespace(id=project_id, config=config)

    def session_identity(self, _session_id: str, _project_id: str) -> None:
        """No session here works as a role, so none is the auditor."""

    async def call_tool(self, _conversation: Any, name: str, arguments: Any, *_: Any, **__: Any):
        assert name == "mandate_propose"
        self.writes += 1
        if self.races:
            self.mandate = self.races.pop(0)
        if arguments["expected_mandate"] != self.mandate:
            text = "The mandate changed since it was read; read it again and redo the edit"
            return {"result": {"output": text}, "isError": True}
        self.mandate = arguments["text"]
        return {"result": {"output": "Saved."}, "isError": False}


async def _raced_edit(factory: _RacedFactory, **edit: str) -> tuple[bool, Any]:
    tools = OmniTaskTools(factory, board_tools=object())  # type: ignore[arg-type]
    conversation = SimpleNamespace(id="s1", project_id="p1", labels={})
    result = await tools.call(conversation, MANDATE_TOOL_NAME, edit, None)  # type: ignore[arg-type]
    output = result["result"]["output"]
    return result["isError"], json.loads(output) if not result["isError"] else output


async def test_an_edit_racing_a_persons_edit_is_redone_on_their_text() -> None:
    racing = MANDATE.replace("Be brief.", "Be brief and kind.")
    factory = _RacedFactory(MANDATE, races=[racing])
    failed, receipt = await _raced_edit(
        factory, operation="add_bullet", section="Rules", text="Tag every release."
    )
    assert not failed and receipt["saved"] is True
    assert factory.writes == 2
    assert "Be brief and kind." in factory.mandate and "- Tag every release." in factory.mandate


async def test_an_edit_that_keeps_losing_the_race_reports_it() -> None:
    races = [MANDATE + f"\n\nRace {n}." for n in range(5)]
    factory = _RacedFactory(MANDATE, races=races)
    failed, output = await _raced_edit(
        factory, operation="add_bullet", section="Rules", text="Tag every release."
    )
    assert failed and "changed since it was read" in output
    assert "Tag every release." not in factory.mandate


def test_the_unheaded_opening_paragraph_is_replaced_or_removed_alone() -> None:
    after = _edit(operation="replace_opening", text="Keep releases moving, weekly.")
    assert after == MANDATE.replace("Keep releases moving.", "Keep releases moving, weekly.")
    assert _edit(operation="remove_opening") == MANDATE.split("\n\n", 1)[1]
    # Only that paragraph, not the whole text: a paragraph after it stays.
    two = "First rule.\nStill the first.\n\nSecond paragraph."
    assert apply_mandate_edit(two, MandateEdit(operation="replace_opening", text="New.")) == (
        "New.\n\nSecond paragraph."
    )


def test_an_opening_edit_needs_an_unheaded_paragraph_first() -> None:
    with pytest.raises(OmnigentError, match="unheaded paragraph"):
        _edit(mandate="## Rules\n- Ship weekly.", operation="replace_opening", text="x")
    with pytest.raises(OmnigentError, match="change its bullets"):
        _edit(mandate="- Ship weekly.\n- Keep PRs small.", operation="remove_opening")
    with pytest.raises(OmnigentError, match="needs `text`"):
        _edit(operation="replace_opening")


def test_seeded_instructions_go_under_a_heading_as_bullets() -> None:
    from omnigent.omni_agents.mandate_edits import seeded_mandate

    assert seeded_mandate("  Ship weekly.\n\nKeep PRs small.\n") == (
        "## Instructions\n- Ship weekly.\n- Keep PRs small."
    )
    assert seeded_mandate("- Ship weekly.\n  Even on Fridays.") == (
        "## Instructions\n- Ship weekly.\n  Even on Fridays."
    )
    # Headings of the agent's own are kept as written.
    assert seeded_mandate(MANDATE) == MANDATE
    assert seeded_mandate("   ") == ""


def test_an_opening_edit_never_reaches_past_its_paragraph() -> None:
    # A list right under the paragraph stays, for the bullet edits.
    listed = "Be kind.\n- Never deploy on Fridays.\n- Run tests.\n\n## Other\n- x"
    assert apply_mandate_edit(
        listed, MandateEdit(operation="replace_opening", text="Be very kind.")
    ) == listed.replace("Be kind.", "Be very kind.\n")
    assert apply_mandate_edit(listed, MandateEdit(operation="remove_opening")) == listed[9:]
    # A code block isn't split at its blank line.
    fenced = "```\ncode\n\nmore\n```\n\n## Rules\n- a"
    with pytest.raises(OmnigentError, match="code block"):
        apply_mandate_edit(fenced, MandateEdit(operation="replace_opening", text="Intro"))
    # Nor does a replacement add a second section under a heading already there.
    with pytest.raises(OmnigentError, match="already headed"):
        apply_mandate_edit(
            "Be terse.\n\n## Instructions\n- x",
            MandateEdit(operation="replace_opening", text="## Instructions\n- Be terse."),
        )


def test_seeding_bullets_only_plain_prose_lines() -> None:
    from omnigent.omni_agents.mandate_edits import seeded_mandate

    assert seeded_mandate("Run this before merging:\n```\nmake test\n```") == (
        "## Instructions\n- Run this before merging:\n```\nmake test\n```"
    )
    assert seeded_mandate("Review PRs.\r\nNever merge.\r\n- Run tests\r\n  even small ones") == (
        "## Instructions\n- Review PRs.\n- Never merge.\n- Run tests\n  even small ones"
    )
    assert seeded_mandate("> Quoted.\n| a | b |") == "## Instructions\n> Quoted.\n| a | b |"
    # A code block keeps its blank lines.
    assert seeded_mandate("Example:\n```\n- a\n\n- b\n```") == (
        "## Instructions\n- Example:\n```\n- a\n\n- b\n```"
    )


def test_a_rule_naming_a_skill_is_spotted() -> None:
    import time

    from omnigent.omni_agents.mandate_edits import names_a_skill

    # Any name set off as a skill's.
    for text in (
        "Use the `notes` skill.",
        'Follow the "release-notes" skill.',
        "Follow the **release-notes** skill.",
        "See skill `notes` first.",
        "Follow the 'release-notes' skill.",
    ):
        assert names_a_skill(text), text
    # A skill the agent has, or is waiting to save, in any case or with spaces.
    for text in (
        "Follow the release-notes skill every time.",
        "Follow the Release Notes skill.",
        "Run release-notes first; that skill has the steps.",
        "Use the release_notes skill.",
    ):
        assert names_a_skill(text, ["release-notes"]), text
    # Ordinary prose isn't a skill's name.
    for text in (
        "Offer a follow-up skill check.",
        "Write release notes for each release.",
        "Hire for Python skills.",
    ):
        assert not names_a_skill(text, ["release-notes"]), text
    # A long run stays fast: the search is linear in the text.
    started = time.monotonic()
    assert not names_a_skill("a-" * 16_000 + " x skill", ["release-notes"])
    assert time.monotonic() - started < 1
