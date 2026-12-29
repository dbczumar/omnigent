"""Compose project instruction updates for Claude's hidden runtime context."""

import re
from collections.abc import Sequence
from pathlib import Path

#: Chat notice code: a running Claude got only a preview of an instructions update.
INSTRUCTIONS_PREVIEW_ONLY_CODE = "instructions_update_preview_only"

#: Runner hello capability: the runner saves project-instruction updates for its sessions.
CAP_PROJECT_INSTRUCTION_REFRESH = "project_instruction_refresh"

SAVED_OUTPUT_PREVIEW_NOTICE = "If this is a saved-output preview, read the whole saved file now."
_PRESERVED_CONTEXT_NOTICE = "in your system prompt and launch context; the rest still applies. "
_SAVED_OUTPUT_PREVIEW_SUFFIX = SAVED_OUTPUT_PREVIEW_NOTICE + "\n\n"
PROJECT_INSTRUCTIONS_UPDATED_NOTICE = (
    "Omnigent: this session's guidance changed after it launched. "
    "The current text below replaces only the matching guidance Omnigent supplied earlier "
    + _PRESERVED_CONTEXT_NOTICE
    + "Follow it from now on. "
    + _SAVED_OUTPUT_PREVIEW_SUFFIX
)
PROJECT_INSTRUCTIONS_REMOVED_NOTICE = (
    "Omnigent: the guidance Omnigent supplied earlier, at launch or in a later notice, "
    "no longer applies. The rest of your system prompt and launch context still applies. "
    + _SAVED_OUTPUT_PREVIEW_SUFFIX
)
PROJECT_INSTRUCTIONS_SESSION_START_NOTICE = (
    "Omnigent: this session's project instructions changed after it launched. The current "
    "versions below replace the matching mandate, role charter or persona, and related "
    "guidance "
    + _PRESERVED_CONTEXT_NOTICE
    + "Follow them from now on. "
    + _SAVED_OUTPUT_PREVIEW_SUFFIX
)
PROJECT_INSTRUCTIONS_CHANGED_SECTIONS_NOTICE = (
    "Omnigent: this session's guidance changed after it launched. Each section below "
    "replaces the section with the same heading that Omnigent supplied earlier "
    + _PRESERVED_CONTEXT_NOTICE
    + "A replaced section keeps its place and rank. Follow them from now on. "
    + _SAVED_OUTPUT_PREVIEW_SUFFIX
)
PROJECT_INSTRUCTIONS_SESSION_START_CHANGED_NOTICE = (
    "Omnigent: this session's project instructions changed after it launched. Each section "
    "below replaces the section with the same heading in the guidance Omnigent supplied at "
    "launch "
    + _PRESERVED_CONTEXT_NOTICE
    + "A replaced section keeps its place and rank. Follow them from now on. "
    + _SAVED_OUTPUT_PREVIEW_SUFFIX
)

#: Claude Code shows the model only a short preview of hook context over 10,000
#: characters and saves the rest to a file, so a larger update is cut to what changed.
INLINE_UPDATE_BUDGET_CHARS = 9_000

#: An Omni Agent's mandate heading. Its rules come first among the agent's layers.
AGENT_MANDATE_HEADING = "## This agent's rules (mandate, set by its Managers)\n"
PROJECT_MANDATE_HEADING = "## Project mandate\n"
# The rules that bind most go first, so even a saved-output preview carries them.
_BINDING_HEADINGS = (AGENT_MANDATE_HEADING, PROJECT_MANDATE_HEADING)
_SECTION_BREAK = re.compile(r"\n\n(?=## )")
# Wrapped project text, such as a mandate, whose own headings don't start a section. Its
# tags and markers are defused inside, so the text can't close the block early.
_WRAPPED_BLOCK = re.compile(r"<([a-z_]+)>\n.*?\n</\1>|<<<([A-Z_]+)\n.*?\n\2>>>", re.DOTALL)


def _sections(text: str) -> list[str]:
    wrapped = [match.span() for match in _WRAPPED_BLOCK.finditer(text)]
    starts = [
        0,
        *(
            match.end()
            for match in _SECTION_BREAK.finditer(text)
            if not any(a < match.start() < b for a, b in wrapped)
        ),
    ]
    pieces = (text[a:b] for a, b in zip(starts, [*starts[1:], len(text)], strict=True))
    return [piece.strip("\n") for piece in pieces if piece.strip()]


def _heading(section: str) -> str | None:
    return section.split("\n", 1)[0] if section.startswith("## ") else None


def _binding_first(sections: list[str]) -> list[str]:
    binding = [s for s in sections if (s + "\n").startswith(_BINDING_HEADINGS)]
    return binding + [s for s in sections if s not in binding]


def _changed_sections(
    text: str,
    earlier: Sequence[str | None],
    notice: str = PROJECT_INSTRUCTIONS_CHANGED_SECTIONS_NOTICE,
) -> str | None:
    """The sections of *text* that some *earlier* text lacks, or ``None`` when they can't be
    matched by heading: text before the first heading, a heading used twice, or a change
    that no section shows."""
    current = _sections(text)
    headings = [_heading(section) for section in current]
    if None in headings or len(set(headings)) != len(headings):
        return None
    removed: list[str] = []
    changed: list[str] = []
    for earlier_text in earlier:
        before = _sections(earlier_text or "")
        before_headings = [_heading(section) for section in before]
        if None in before_headings and earlier_text:
            return None
        if len(set(before_headings)) != len(before_headings):
            return None
        changed += [s for s in current if s not in before and s not in changed]
        removed += [h for h in before_headings if h and h not in headings and h not in removed]
    if not changed and not removed:
        # Only the order or spacing changed, which no section can say.
        return None
    body = "\n\n".join(_binding_first([s for s in current if s in changed]))
    if removed:
        gone = ", ".join(f'"{heading}"' for heading in removed)
        body += f"\n\nThese sections Omnigent supplied earlier no longer apply: {gone}."
    return notice + body.lstrip("\n")


def compose_project_instructions_update(
    text: str | None, *, earlier: Sequence[str | None] | None = None
) -> str:
    """Describe the current guidance or its explicit removal.

    :param earlier: Every text the process may hold now, when known. An update over
        :data:`INLINE_UPDATE_BUDGET_CHARS` then carries only the sections that changed.
    """
    if not text:
        return PROJECT_INSTRUCTIONS_REMOVED_NOTICE
    whole = PROJECT_INSTRUCTIONS_UPDATED_NOTICE + text
    if len(whole) <= INLINE_UPDATE_BUDGET_CHARS:
        return whole
    changed = _changed_sections(text, earlier) if earlier else None
    if changed is not None:
        return changed
    return PROJECT_INSTRUCTIONS_UPDATED_NOTICE + "\n\n".join(_binding_first(_sections(text)))


def compose_session_start_update(text: str | None, *, launched: tuple[str | None] | None) -> str:
    """What a SessionStart (after /clear, compaction or resume) adds to the launch prompt.

    The launch prompt keeps its text, so only what changed since launch is added
    once the whole text would be over :data:`INLINE_UPDATE_BUDGET_CHARS`.

    :param launched: ``(text,)`` with the text the process launched with, or ``None``
        when it isn't known.
    :returns: The update, or ``""`` when the text is the one it launched with.
    """
    if launched is not None and text == launched[0]:
        return ""
    if not text:
        return PROJECT_INSTRUCTIONS_REMOVED_NOTICE
    whole = PROJECT_INSTRUCTIONS_SESSION_START_NOTICE + text
    if len(whole) <= INLINE_UPDATE_BUDGET_CHARS:
        return whole
    changed = (
        _changed_sections(text, launched, PROJECT_INSTRUCTIONS_SESSION_START_CHANGED_NOTICE)
        if launched is not None
        else None
    )
    if changed is not None:
        return changed
    return PROJECT_INSTRUCTIONS_SESSION_START_NOTICE + "\n\n".join(_binding_first(_sections(text)))


def update_fits_inline(update: str) -> bool:
    """Whether Claude Code shows the model all of *update* rather than a saved-file preview."""
    return len(update) <= INLINE_UPDATE_BUDGET_CHARS


def deliver_claude_instructions_update(
    bridge_dir: Path,
    text: str | None,
    *,
    earlier: Sequence[str | None] | None = None,
    launched: tuple[str | None] | None = None,
) -> bool:
    """Reconcile hidden prompt guidance and retain the current version for SessionStart.

    :param earlier: As for :func:`compose_project_instructions_update`.
    :param launched: As for :func:`compose_session_start_update`.
    :returns: Whether the prompt update fits inline, so the model sees all of it.
    """
    from omnigent.harnesses.claude_native.bridge import (
        write_instructions_update,
        write_startup_instructions_update,
    )

    update = compose_project_instructions_update(text, earlier=earlier)
    write_instructions_update(bridge_dir, update)
    # A failure here propagates, so delivery stays pending and the next turn retries.
    write_startup_instructions_update(
        bridge_dir, compose_session_start_update(text, launched=launched)
    )
    return update_fits_inline(update)
