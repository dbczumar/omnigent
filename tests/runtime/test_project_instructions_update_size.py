"""An instruction update fits the inline hook context, so the model reads it in full."""

from __future__ import annotations

import re
import shutil
import uuid

from omnigent.harnesses.claude_native.bridge import CLAUDE_INSTRUCTIONS_UPDATE_FILE
from omnigent.runtime.project_instructions_notice import (
    _CHUNK_NOTICE,
    AGENT_MANDATE_HEADING,
    HOOK_CONTEXT_CAP_CHARS,
    HOOK_CONTEXT_CHUNKS,
    INLINE_UPDATE_BUDGET_CHARS,
    PROJECT_INSTRUCTIONS_CHANGED_SECTIONS_NOTICE,
    PROJECT_INSTRUCTIONS_REST_NOTICE,
    PROJECT_INSTRUCTIONS_SESSION_START_CHANGED_NOTICE,
    PROJECT_INSTRUCTIONS_SESSION_START_NOTICE,
    PROJECT_INSTRUCTIONS_UPDATED_NOTICE,
    SAVED_FULL_TEXT_NOTICE,
    _sections,
    compose_project_instructions_parts,
    compose_project_instructions_update,
    compose_session_start_update,
    deliver_claude_instructions_update,
    hook_chunk,
    hook_chunks,
    startup_context_parts,
)

_GUIDANCE = "## Omni Agent\nYou are Omni.\n\n### How you talk\n" + "Be brief. " * 1200
_NOTICE = "## Factory project notice\nThis session is in a Factory project."
_SKILLS = "## This agent's skills\nNone yet."


def _reassembled(chunks: list[str]) -> str:
    """The text *chunks* carry, without the line that opens each."""
    return "".join(
        re.sub(r"Omnigent: this context arrives in \d+ blocks; [^\n]*\n\n", "", c) for c in chunks
    )


def _guidance(rules: str, *, skills: str = _SKILLS) -> str:
    mandate = (
        f"{AGENT_MANDATE_HEADING}Standing rules.\n\n<project_mandate>\n{rules}\n</project_mandate>"
    )
    return "\n\n".join((_GUIDANCE, _NOTICE, mandate, skills))


def test_a_small_update_still_carries_the_whole_text() -> None:
    assert compose_project_instructions_update("Sign as Grace.", earlier=("Sign as Ada.",)) == (
        PROJECT_INSTRUCTIONS_UPDATED_NOTICE + "Sign as Grace."
    )


def test_a_large_update_carries_only_the_changed_section() -> None:
    old, new = _guidance("Sign as Ada."), _guidance("Sign as Grace.")
    assert len(PROJECT_INSTRUCTIONS_UPDATED_NOTICE + new) > INLINE_UPDATE_BUDGET_CHARS

    update = compose_project_instructions_update(new, earlier=(old, old))

    assert update.startswith(PROJECT_INSTRUCTIONS_CHANGED_SECTIONS_NOTICE)
    assert len(update) <= INLINE_UPDATE_BUDGET_CHARS
    assert "Sign as Grace." in update and "Be brief." not in update and _NOTICE not in update


def _twin_notes_guidance(second_notes: str) -> str:
    """Two "##" sections that each hold a "### Notes" subsection under the same title."""
    return "\n\n".join(
        [
            "## First part\nIntro one.",
            "### Notes\n" + "Keep it short. " * 400,
            "## Second part\nIntro two.",
            "### Notes\n" + second_notes,
        ]
    )


def test_a_subsection_title_repeated_under_another_parent_is_matched_by_its_parent() -> None:
    old = _twin_notes_guidance("Keep it short. " * 400)
    new = _twin_notes_guidance("Expand. " * 1400)
    assert len(PROJECT_INSTRUCTIONS_UPDATED_NOTICE + new) > INLINE_UPDATE_BUDGET_CHARS

    binding, rest = compose_project_instructions_parts(new, earlier=(old,))
    update = binding + rest

    assert binding.startswith(PROJECT_INSTRUCTIONS_CHANGED_SECTIONS_NOTICE)
    assert "Expand." in update and "## Second part\n" in update
    # The unchanged "### Notes" under the other parent is not resent.
    assert "Keep it short." not in update and "Intro one." not in update


def test_a_launch_subsection_is_replaced_only_under_the_parent_that_resent_it() -> None:
    launch = _twin_notes_guidance("Keep it short. " * 400)
    update = "## Second part\nIntro two.\n\n### Notes\nExpand."

    binding, rest = startup_context_parts(update, launch)
    context = "\n\n".join(part for part in (binding, rest) if part)

    # Only the "### Notes" under the parent that resent it is replaced.
    assert context.endswith("## Second part\nIntro two.\n\n### Notes\nExpand.")
    assert "## First part\nIntro one.\n\n### Notes\n" + "Keep it short. " * 400 in context


def test_the_mandate_comes_first_and_a_removed_section_is_named() -> None:
    old = _guidance("Sign as Ada.")
    new = _guidance("Sign as Grace.", skills="## Preferences\nShort replies.")

    update = compose_project_instructions_update(new, earlier=(old,))
    body = update.removeprefix(PROJECT_INSTRUCTIONS_CHANGED_SECTIONS_NOTICE)

    assert body.startswith(AGENT_MANDATE_HEADING)
    assert body.index("Sign as Grace.") < body.index("## Preferences")
    assert body.endswith(f'no longer apply: "{_SKILLS.splitlines()[0]}".')


def test_a_revert_after_an_unconfirmed_write_resends_what_that_write_changed() -> None:
    old, written = _guidance("Sign as Ada."), _guidance("Sign as Grace.")

    update = compose_project_instructions_update(old, earlier=(old, written))

    assert "Sign as Ada." in update and "Be brief." not in update


def test_an_unknown_process_text_gets_the_whole_text_with_the_mandate_first() -> None:
    new = _guidance("Sign as Grace.")

    binding, rest = compose_project_instructions_parts(new, earlier=None)

    # The mandate leads its own payload, which fits the cap; the rest follows in another.
    body = binding.removeprefix(PROJECT_INSTRUCTIONS_UPDATED_NOTICE)
    assert body.startswith(AGENT_MANDATE_HEADING) and "Sign as Grace." in body
    assert "Be brief." not in binding and len(binding) <= INLINE_UPDATE_BUDGET_CHARS
    # The guidance is itself over the cap, so the rest arrives in pieces that each fit it,
    # with no saved-output line: a coordinator can't read the saved file.
    assert rest.startswith(PROJECT_INSTRUCTIONS_REST_NOTICE) and "that payload wins" in rest
    chunks = hook_chunks(rest)
    assert len(chunks) > 1
    assert all(len(chunk) <= HOOK_CONTEXT_CAP_CHARS for chunk in chunks)
    assert not any(SAVED_FULL_TEXT_NOTICE in chunk for chunk in chunks)
    assert _reassembled(chunks) == rest


def test_a_mandate_over_the_cap_arrives_whole_in_pieces() -> None:
    rules = "Keep a log of every change. " * 400
    new = _guidance(rules)

    binding, _ = compose_project_instructions_parts(new, earlier=None)

    assert len(binding) > HOOK_CONTEXT_CAP_CHARS
    chunks = hook_chunks(binding)
    assert all(len(chunk) <= HOOK_CONTEXT_CAP_CHARS for chunk in chunks)
    assert chunks[0].startswith("Omnigent: this context arrives in ")
    assert chunks[-1].endswith("</project_mandate>")
    assert _reassembled(chunks) == binding


def test_only_a_part_too_long_for_every_hook_is_saved_to_a_file() -> None:
    rules = "Keep a log of every change.\n" * 3000

    chunks = hook_chunks(rules)

    assert len(chunks) == HOOK_CONTEXT_CHUNKS
    assert all(len(chunk) <= HOOK_CONTEXT_CAP_CHARS for chunk in chunks[:-1])
    # Claude Code shows only a preview of an over-cap payload, so the line comes first.
    assert chunks[-1].startswith(SAVED_FULL_TEXT_NOTICE)
    last = chunks[-1].removeprefix(SAVED_FULL_TEXT_NOTICE)
    assert _reassembled([*chunks[:-1], last]) == rules
    assert hook_chunk(rules, HOOK_CONTEXT_CHUNKS) == ""


def test_text_before_any_heading_gets_the_whole_text() -> None:
    old = "Preamble.\n\n" + _guidance("Sign as Ada.")
    new = "Preamble.\n\n" + _guidance("Sign as Grace.")

    binding, rest = compose_project_instructions_parts(new, earlier=(old,))

    assert binding.startswith(PROJECT_INSTRUCTIONS_UPDATED_NOTICE) and "Sign as Grace." in binding
    assert "Be brief." in rest


def test_headings_inside_the_mandate_stay_in_its_section() -> None:
    old = _guidance("Rules.\n\n## Style\nSign as Ada.")
    new = _guidance("Rules.\n\n## Style\nSign as Grace.")

    update = compose_project_instructions_update(new, earlier=(old,))

    body = update.removeprefix(PROJECT_INSTRUCTIONS_CHANGED_SECTIONS_NOTICE)
    assert body.startswith(AGENT_MANDATE_HEADING)
    assert body.endswith("Sign as Grace.\n</project_mandate>")


def test_a_reordering_alone_gets_the_whole_text() -> None:
    old = _guidance("Sign as Ada.")
    guidance, notice, mandate, skills = old.split("\n\n## ")
    swapped = "\n\n## ".join((guidance, mandate, notice, skills))

    binding, rest = compose_project_instructions_parts(swapped, earlier=(old,))

    assert binding.startswith(PROJECT_INSTRUCTIONS_UPDATED_NOTICE) and "Sign as Ada." in binding
    assert "Be brief." in rest


def test_a_binding_under_the_cap_gets_no_saved_line() -> None:
    new = _guidance("Keep a log. " * 620)

    binding, _ = compose_project_instructions_parts(new, earlier=None)

    # Claude Code shows a payload under its cap whole, so no line is needed.
    assert not binding.startswith(SAVED_FULL_TEXT_NOTICE)
    assert AGENT_MANDATE_HEADING in binding and len(binding) < 10_000


def test_a_session_start_after_a_large_edit_carries_only_what_changed_since_launch() -> None:
    launched = _guidance("Sign as Ada.")
    # A later delivered edit isn't in the launch prompt, so /clear must still carry it.
    current = _guidance("Sign as Grace.", skills="## Preferences\nShort replies.")

    update = compose_session_start_update(current, launched=(launched,))

    assert update.startswith(PROJECT_INSTRUCTIONS_SESSION_START_CHANGED_NOTICE)
    assert len(update) <= INLINE_UPDATE_BUDGET_CHARS
    assert "Sign as Grace." in update and "Short replies." in update
    assert "Be brief." not in update


def test_a_session_start_adds_nothing_when_the_text_is_the_launch_text() -> None:
    launched = _guidance("Sign as Ada.")
    assert compose_session_start_update(launched, launched=(launched,)) == ""


def test_a_session_start_without_the_launch_text_carries_the_whole_text() -> None:
    small = compose_session_start_update("Sign as Grace.", launched=None)
    assert small == PROJECT_INSTRUCTIONS_SESSION_START_NOTICE + "Sign as Grace."
    large = compose_session_start_update(_guidance("Sign as Grace."), launched=None)
    assert large.startswith(PROJECT_INSTRUCTIONS_SESSION_START_NOTICE) and "Be brief." in large


def test_delivery_says_whether_the_model_sees_the_whole_update() -> None:
    from omnigent.harnesses.claude_native.bridge import bridge_dir_for_bridge_id

    bridge = bridge_dir_for_bridge_id(f"size-test-{uuid.uuid4().hex}")
    bridge.mkdir(parents=True, mode=0o700)
    old = _guidance("Sign as Ada.")
    # A change to the long Omni guidance itself can't be cut below the cap, but its pieces
    # fit; only text too long for every piece is left to a saved file.
    over_cap = _guidance("Sign as Ada.").replace("Be brief. ", "Be kind. ")
    too_long = _guidance("Sign as Ada.").replace("Be brief. ", "Be kind. " * 6)

    try:
        assert deliver_claude_instructions_update(
            bridge, _guidance("Sign as Grace."), earlier=(old,), launched=(old,)
        )
        assert deliver_claude_instructions_update(
            bridge, over_cap, earlier=(old,), launched=(old,)
        )
        assert not deliver_claude_instructions_update(
            bridge, too_long, earlier=(old,), launched=(old,)
        )
    finally:
        shutil.rmtree(bridge, ignore_errors=True)


def test_an_identical_body_under_another_parent_is_still_a_change() -> None:
    old = _twin_notes_guidance("Other. " * 400)
    new = _twin_notes_guidance("Keep it short. " * 400)
    assert len(PROJECT_INSTRUCTIONS_UPDATED_NOTICE + new) > INLINE_UPDATE_BUDGET_CHARS

    binding, rest = compose_project_instructions_parts(new, earlier=(old,))
    update = binding + rest

    # The "### Notes" under "## Second part" now reads like the one under "## First part", but
    # its parent changed the match, so it is sent. The unchanged parent's text is not.
    assert binding.startswith(PROJECT_INSTRUCTIONS_CHANGED_SECTIONS_NOTICE)
    assert "## Second part\n" in update and "Keep it short." in update
    assert "Intro one." not in update


def test_a_heading_line_inside_a_code_fence_is_not_a_section_break() -> None:
    text = (
        "## Example\nRun this:\n\n```markdown\n## Not a section\n\n### Nor a subsection\n```"
        "\n\n### Real subsection\nBody."
    )

    assert _sections(text) == [
        "## Example\nRun this:\n\n```markdown\n## Not a section\n\n### Nor a subsection\n```",
        "### Real subsection\nBody.",
    ]


def test_pieces_fit_the_cap_as_claude_code_counts_it() -> None:
    # Claude Code counts UTF-16 units, so each emoji is two against the cap.
    rules = "🚀 Ship it.\n" * 3000

    chunks = hook_chunks(rules)

    assert all(len(c.encode("utf-16-le")) // 2 <= HOOK_CONTEXT_CAP_CHARS for c in chunks)
    assert _reassembled(chunks) == rules


_BOARD_HEADING = "### Working from the board"
_BOARD_PARENT = "## Omni Agent\nYou are Omni."


def _board_guidance(board_chars: int) -> str:
    """Omni guidance whose one "##" section has a "###" subsection of exactly *board_chars*."""
    body = ("Board line. " * board_chars)[:board_chars]
    return f"{_BOARD_PARENT}\n\n{_BOARD_HEADING}\n{body}"


def _delivers_whole(bridge, board_chars: int) -> bool:
    old = _board_guidance(0)
    return deliver_claude_instructions_update(
        bridge, _board_guidance(board_chars), earlier=(old,), launched=(old,)
    )


def _largest_whole_board_chars() -> int:
    """The longest board edit the hooks carry whole, derived from the chunk limits.

    The rest payload fills HOOK_CONTEXT_CAP_CHARS * HOOK_CONTEXT_CHUNKS, less the opening
    line of each hook. The first hooks budget for a two-digit opening; the last one's
    opening is single-digit, so it takes the extra room. Out of that space the rest payload
    spends its notice, the "##" intro that leads the subsection, the blank line between
    sections, and the subsection's heading line.
    """
    budgeted_opening = len(_CHUNK_NOTICE.format(count=99, index=99))
    last_opening = len(_CHUNK_NOTICE.format(count=HOOK_CONTEXT_CHUNKS, index=HOOK_CONTEXT_CHUNKS))
    openings = (HOOK_CONTEXT_CHUNKS - 1) * budgeted_opening + last_opening
    room = HOOK_CONTEXT_CAP_CHARS * HOOK_CONTEXT_CHUNKS - openings
    overhead = (
        len(PROJECT_INSTRUCTIONS_REST_NOTICE)
        + len(_BOARD_PARENT)
        + len("\n\n")
        + len(_BOARD_HEADING)
        + len("\n")
    )
    return room - overhead


def test_an_update_just_under_the_chunked_limit_is_delivered_whole() -> None:
    from omnigent.harnesses.claude_native.bridge import bridge_dir_for_bridge_id

    bridge = bridge_dir_for_bridge_id(f"size-test-{uuid.uuid4().hex}")
    bridge.mkdir(parents=True, mode=0o700)
    try:
        under = _largest_whole_board_chars()
        assert _delivers_whole(bridge, under)
        # The edit is the instructions text itself, so the chunks it is cut into carry it.
        update = bridge / CLAUDE_INSTRUCTIONS_UPDATE_FILE
        assert "Board line." in update.read_text("utf-8")
    finally:
        shutil.rmtree(bridge, ignore_errors=True)


def test_an_update_just_over_the_chunked_limit_is_not_delivered_whole() -> None:
    from omnigent.harnesses.claude_native.bridge import bridge_dir_for_bridge_id

    bridge = bridge_dir_for_bridge_id(f"size-test-{uuid.uuid4().hex}")
    bridge.mkdir(parents=True, mode=0o700)
    try:
        over = _largest_whole_board_chars() + 1
        # Not whole, so the runner posts the preview notice for this update.
        assert not _delivers_whole(bridge, over)
    finally:
        shutil.rmtree(bridge, ignore_errors=True)


def test_a_removed_subsection_title_that_survives_elsewhere_names_its_parent() -> None:
    notes = "Keep it short. " * 700
    launch = _twin_notes_guidance(notes)
    current = f"## First part\nIntro one.\n\n## Second part\nIntro two.\n\n### Notes\n{notes}"
    assert len(PROJECT_INSTRUCTIONS_SESSION_START_NOTICE + current) > INLINE_UPDATE_BUDGET_CHARS

    update = compose_session_start_update(current, launched=(launch,))
    binding, rest = startup_context_parts(update, launch)
    text = binding + rest

    assert '"### Notes under ## First part"' in update
    assert "Intro one.\n\n### Notes" not in text
    assert "## Second part\nIntro two.\n\n### Notes\n" + notes in text
