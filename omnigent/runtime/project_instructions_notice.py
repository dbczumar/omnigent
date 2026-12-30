"""Compose project instruction updates for Claude's hidden runtime context."""

import json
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
    + "A replaced section keeps its place and rank. A ### section replaces only its own "
    "subsection. Follow them from now on. " + _SAVED_OUTPUT_PREVIEW_SUFFIX
)
PROJECT_INSTRUCTIONS_SESSION_START_CHANGED_NOTICE = (
    "Omnigent: this session's project instructions changed after it launched. Each section "
    "below replaces the section with the same heading in the guidance Omnigent supplied at "
    "launch "
    + _PRESERVED_CONTEXT_NOTICE
    + "A replaced section keeps its place and rank. A ### section replaces only its own "
    "subsection. Follow them from now on. " + _SAVED_OUTPUT_PREVIEW_SUFFIX
)
PROJECT_INSTRUCTIONS_REST_NOTICE = (
    "Omnigent: more of this session's guidance changed after it launched. The sections "
    "below replace the matching guidance Omnigent supplied earlier "
    + _PRESERVED_CONTEXT_NOTICE
    + "If anything here conflicts with the mandate or role in the other payload, that payload "
    "wins. Follow them from now on. " + _SAVED_OUTPUT_PREVIEW_SUFFIX
)
#: Claude Code saves hook context longer than this and shows the model only a preview.
HOOK_CONTEXT_CAP_CHARS = 10_000
#: Opens a payload the cap would cut. The full payload is saved, so this line tells the model
#: to read it before replying.
SAVED_FULL_TEXT_NOTICE = (
    "Omnigent: the full instructions for this session are longer than this message shows. "
    "They are in the saved output file. Read that whole file before replying.\n\n"
)

#: How many hooks carry each part (binding or rest) of the hidden context. A coordinator
#: can't read files, so text the cap would save to a file must arrive in pieces instead.
HOOK_CONTEXT_CHUNKS = 5
#: Opens each piece of a part sent in several, so the model reads them as one text.
_CHUNK_NOTICE = "Omnigent: this context arrives in {count} blocks; this is block {index}.\n\n"
_CHUNK_BUDGET = HOOK_CONTEXT_CAP_CHARS - len(_CHUNK_NOTICE.format(count=99, index=99))


def _cap_len(text: str) -> int:
    """*text*'s length as Claude Code measures it against its cap: in UTF-16 code units, so
    a character outside the Basic Multilingual Plane counts twice."""
    return len(text) + sum(1 for char in text if ord(char) > 0xFFFF)


#: The most an update carries in one payload. It sits under the cap so a small change to a
#: whole update still arrives inline, and a larger one is split or sent as its changed sections.
INLINE_UPDATE_BUDGET_CHARS = 9_000

#: An Omni Agent's mandate heading. Its rules come first among the agent's layers.
AGENT_MANDATE_HEADING = "## This agent's rules (mandate, set by its Managers)\n"
PROJECT_MANDATE_HEADING = "## Project mandate\n"
#: A project role's instructions. Its heading starts with this prefix, then the role's name.
PROJECT_IDENTITY_HEADING = "## Project identity: "
# The rules that bind most go first, so even a saved-output preview carries them.
_BINDING_HEADINGS = (AGENT_MANDATE_HEADING, PROJECT_MANDATE_HEADING)
_SECTION_BREAK = re.compile(r"\n\n(?=## )")
# Subsections of a "##" section, which an edit to one of them resends alone.
_SUBSECTION_BREAK = re.compile(r"\n\n(?=### )")
# Wrapped project text, such as a mandate, whose own headings don't start a section. Its
# tags and markers are defused inside, so the text can't close the block early.
_WRAPPED_BLOCK = re.compile(r"<([a-z_]+)>\n.*?\n</\1>|<<<([A-Z_]+)\n.*?\n\2>>>", re.DOTALL)
# A fenced code block's "#" lines are code, not headings, so a break inside one is not a break.
# Backtick and tilde fences, indented or not, close with the fence that opened them.
_FENCED_BLOCK = re.compile(r"^[ \t]*(```|~~~).*?^[ \t]*\1[ \t]*$", re.DOTALL | re.MULTILINE)


def _split_at(pattern: re.Pattern[str], text: str) -> list[str]:
    """*text* cut before each *pattern* break that is not inside a wrapped or fenced block."""
    protected = [
        match.span() for regex in (_WRAPPED_BLOCK, _FENCED_BLOCK) for match in regex.finditer(text)
    ]
    starts = [
        0,
        *(
            match.end()
            for match in pattern.finditer(text)
            if not any(a < match.start() < b for a, b in protected)
        ),
    ]
    pieces = (text[a:b] for a, b in zip(starts, [*starts[1:], len(text)], strict=True))
    return [piece.strip("\n") for piece in pieces if piece.strip()]


def _sections(text: str) -> list[str]:
    """The sections of *text*: each "##" section, with a non-binding one cut at its "###"s.

    A mandate or role stays whole, so its subsections keep the binding rules together.
    """
    sections: list[str] = []
    for section in _split_at(_SECTION_BREAK, text):
        # Text before any heading is a notice that frames what follows, so its subsections
        # are still cut off from it.
        if _is_binding(section) and _heading(section) is not None:
            sections.append(section)
        else:
            sections.extend(_split_at(_SUBSECTION_BREAK, section))
    return sections


def _heading(section: str) -> str | None:
    return section.split("\n", 1)[0] if section.startswith(("## ", "### ")) else None


def _section_keys(sections: list[str]) -> list[tuple[str, str] | None]:
    """Each section's identity: its heading under the "##" section it sits in.

    A "###" title can repeat under two "##" parents, so the parent is part of the key. Text
    before any heading has no key, and nothing matches it.
    """
    parent = ""
    keys: list[tuple[str, str] | None] = []
    for section in sections:
        heading = _heading(section)
        if heading is None:
            keys.append(None)
        elif heading.startswith("## "):
            parent = heading
            keys.append(("", heading))
        else:
            keys.append((parent, heading))
    return keys


def _repeats(keys: Sequence[tuple[str, str] | None]) -> bool:
    named = [key for key in keys if key is not None]
    return len(set(named)) != len(named)


def _binding_first(sections: list[str]) -> list[str]:
    binding = [s for s in sections if (s + "\n").startswith(_BINDING_HEADINGS)]
    return binding + [s for s in sections if s not in binding]


def _is_binding(section: str) -> bool:
    """Whether a section is rules that bind most: a mandate, a role, or text before any heading."""
    return (
        _heading(section) is None
        or (section + "\n").startswith(_BINDING_HEADINGS)
        or section.startswith(PROJECT_IDENTITY_HEADING)
    )


def split_binding_sections(text: str) -> tuple[str, str]:
    """Split *text* into its binding sections and the rest, each in its original order.

    Binding sections are the mandates and the role's instructions. Text before the first
    heading, such as the notice that frames them, is binding too.
    """
    binding: list[str] = []
    rest: list[str] = []
    for section in _sections(text):
        (binding if _is_binding(section) else rest).append(section)
    return "\n\n".join(binding), "\n\n".join(rest)


def _inline(payload: str) -> str:
    """The payload, led by a line that points to the saved file when the cap would cut it.

    A payload under the cap is shown whole, so it gets no line. One over the cap is saved in
    full, and the line is what tells the model to read that file.
    """
    if _cap_len(payload) <= HOOK_CONTEXT_CAP_CHARS:
        return payload
    return SAVED_FULL_TEXT_NOTICE + payload


def _pieces(text: str, budget: int) -> list[str]:
    """*text* cut into pieces of at most *budget* (see :func:`_cap_len`) that join back into it.

    Cuts fall between paragraphs where they can, then between lines; a line longer than a
    piece fills the rest of the current one.
    """
    units: list[str] = []
    for paragraph in re.split(r"(?<=\n\n)", text):
        fits = _cap_len(paragraph) <= budget
        units += [paragraph] if fits else re.split(r"(?<=\n)", paragraph)
    pieces = [""]
    used = 0
    for unit in units:
        size = _cap_len(unit)
        while unit:
            if size <= budget - used:
                pieces[-1] += unit
                used += size
                break
            if size > budget:
                cut, taken = 0, 0
                while cut < len(unit) and taken + _cap_len(unit[cut]) <= budget - used:
                    taken += _cap_len(unit[cut])
                    cut += 1
                pieces[-1] += unit[:cut]
                unit, size = unit[cut:], size - taken
            pieces.append("")
            used = 0
    return [piece for piece in pieces if piece]


def hook_chunks(payload: str) -> list[str]:
    """*payload* as the pieces its part's hooks carry, one per hook, in order.

    A payload under the cap is one piece. A longer one is cut into pieces under the cap,
    each saying which block it is, so the model sees all of it without reading a file. Only
    a payload too long for :data:`HOOK_CONTEXT_CHUNKS` pieces has a last piece over the cap,
    which is led by :data:`SAVED_FULL_TEXT_NOTICE`.
    """
    if _cap_len(payload) <= HOOK_CONTEXT_CAP_CHARS:
        return [payload] if payload else []
    pieces = _pieces(payload, _CHUNK_BUDGET)
    if len(pieces) > HOOK_CONTEXT_CHUNKS:
        pieces[HOOK_CONTEXT_CHUNKS - 1 :] = ["".join(pieces[HOOK_CONTEXT_CHUNKS - 1 :])]
    chunks = []
    for index, piece in enumerate(pieces, 1):
        chunk = _CHUNK_NOTICE.format(count=len(pieces), index=index) + piece
        chunks.append(_inline(chunk))
    return chunks


def hook_chunk(payload: str, index: int | None) -> str:
    """The piece of *payload* that hook *index* carries, or, for a hook from before payloads
    were cut (*index* ``None``), the whole payload."""
    if index is None:
        return _inline(payload)
    chunks = hook_chunks(payload)
    return chunks[index] if 0 <= index < len(chunks) else ""


def startup_context_parts(update: str, launch: str) -> tuple[str, str]:
    """The SessionStart context as its binding part and its rest, each for its own hook.

    An update replaces the launch text's binding sections, and a section it resends replaces
    the launch copy under the same heading. Text that fits in one payload stays whole, in its
    original order. Otherwise each part is its own payload, so the binding part is never
    behind the launch text in a preview.

    The line that names removed subsections, which an update ends with, drops those from the
    launch copy.

    :param update: The session's saved update notice and text, or ``""``.
    :param launch: The launch text, or ``""``.
    """
    body, closing_line, removed = _split_removed(update)
    update_sections = _sections(body)
    update_binding = [s for s in update_sections if _is_binding(s)]
    launch_sections = _sections(launch)
    merged = _merge_into_launch(
        update_sections,
        _section_keys(update_sections),
        launch_sections,
        _section_keys(launch_sections),
        removed,
    )
    closing = [closing_line] if closing_line else []
    whole = "\n\n".join([*update_binding, *merged, *closing])
    if len(whole) <= INLINE_UPDATE_BUDGET_CHARS:
        return whole, ""
    binding = [*update_binding, *(s for s in merged if _is_binding(s))]
    rest = [*(s for s in merged if not _is_binding(s)), *closing]
    # Each part is cut into hook pieces by hook_chunks, so it is not capped here.
    return "\n\n".join(binding), "\n\n".join(rest)


def _merge_into_launch(
    update_sections: list[str],
    update_keys: list[tuple[str, str] | None],
    launch_sections: list[str],
    launch_keys: list[tuple[str, str] | None],
    removed: list[str],
) -> list[str]:
    """The launch sections in their place, each replaced by the update's section under its key.

    A section the update doesn't resend stays as the launch wrote it, so an edit to one
    subsection leaves its siblings alone. A launch subsection the update names as removed is
    dropped. A new subsection goes after the last section of its "##" parent, and a new "##"
    goes at the end. A binding update section replaces the launch's binding sections, which
    the update carries first.

    :param removed: The titles from the update's no-longer-apply line, see :func:`_removal_title`.
    """
    if _repeats(update_keys) or (_repeats(launch_keys) and update_sections):
        # A repeated key can't be matched one to one, so the update's sections stand in for
        # the launch's. compose resends the whole text when the launch repeats a key.
        return [s for s in update_sections if not _is_binding(s)]
    update_has_binding = any(_is_binding(s) for s in update_sections)
    # A bare "##" in the update has lost its intro, so it replaces the launch's intro too.
    resent = {
        key: section
        for section, key in zip(update_sections, update_keys, strict=True)
        if key is not None and not _is_binding(section)
    }
    gone = _removed_keys(launch_keys, set(update_keys), removed)
    merged: list[tuple[tuple[str, str] | None, str]] = []
    for section, key in zip(launch_sections, launch_keys, strict=True):
        if (update_has_binding and _is_binding(section)) or key in gone:
            continue
        merged.append((key, resent.get(key, section)))
    launch_key_set = set(launch_keys)
    for section, key in zip(update_sections, update_keys, strict=True):
        if key is None or _is_binding(section) or key in launch_key_set:
            continue
        if key[0]:
            merged.insert(_block_end(merged, key[0]), (key, section))
        else:
            merged.append((key, section))
    return [section for _, section in merged]


def _block_end(merged: list[tuple[tuple[str, str] | None, str]], parent: str) -> int:
    """The index just after *parent*'s block: the "##" section and the subsections under it."""
    end = len(merged)
    for index, (key, _) in enumerate(merged):
        if key is not None and (key == ("", parent) or key[0] == parent):
            end = index + 1
    return end


def _removed_keys(
    launch_keys: list[tuple[str, str] | None],
    update_keys: set[tuple[str, str] | None],
    removed: list[str],
) -> set[tuple[str, str]]:
    """The launch sections that *removed* names and the update doesn't resend.

    A bare title is named only when no section shares it, so it stands for every launch copy
    with that title.
    """
    gone: set[tuple[str, str]] = set()
    for key in launch_keys:
        if key is None or key in update_keys:
            continue
        parent, title = key
        if title in removed or (parent and f"{title} under {parent}" in removed):
            gone.add(key)
    return gone


def _lost_keys(
    keys: list[tuple[str, str] | None], earlier: Sequence[str | None]
) -> list[tuple[str, str]] | None:
    """The sections of the *earlier* texts whose keys *keys* lacks, or ``None`` when they
    can't be matched by heading."""
    removed_keys: list[tuple[str, str]] = []
    for earlier_text in earlier:
        before_keys = _section_keys(_sections(earlier_text or ""))
        if None in before_keys and earlier_text:
            return None
        if len(set(before_keys)) != len(before_keys):
            return None
        removed_keys += [
            key
            for key in before_keys
            if key is not None and key not in keys and key not in removed_keys
        ]
    return removed_keys


def _removal_line(keys: list[tuple[str, str] | None], removed_keys: list[tuple[str, str]]) -> str:
    """The line naming *removed_keys*, or ``""`` when none were removed."""
    if not removed_keys:
        return ""
    titles = [key[1] for key in (*keys, *removed_keys) if key is not None]
    names = [_removal_title(key, titles) for key in removed_keys]
    return _REMOVED_LINE_LEAD + ", ".join(_quoted(name) for name in names) + "."


def _changed_sections(text: str, earlier: Sequence[str | None]) -> tuple[list[str], str] | None:
    """The sections of *text* that some *earlier* text lacks, and a line naming removed ones.

    Returns ``None`` when they can't be matched by heading: text before the first heading,
    a heading used twice, or a change that no section shows.
    """
    current = _sections(text)
    keys = _section_keys(current)
    if None in keys or len(set(keys)) != len(keys):
        return None
    removed_keys = _lost_keys(keys, earlier)
    if removed_keys is None:
        return None
    changed: set[int] = set()
    for earlier_text in earlier:
        before = _sections(earlier_text or "")
        # Compared by (heading, text) pairs: the same body under another parent is a change.
        before_pairs = set(zip(_section_keys(before), before, strict=True))
        changed.update(
            i for i, pair in enumerate(zip(keys, current, strict=True)) if pair not in before_pairs
        )
    if not changed and not removed_keys:
        # Only the order or spacing changed, which no section can say.
        return None
    return _binding_first(_with_parents(current, keys, changed)), _removal_line(keys, removed_keys)


def _whole_text_removal(text: str, launched: tuple[str | None]) -> str:
    """The removal line for a whole-text update: the launched guidance sections *text* lacks.

    Only guidance the process launched with can be named, so sections the launch added on
    its own, such as memory guidance, are never dropped.
    """
    keys = _section_keys(_sections(text))
    if None in keys or len(set(keys)) != len(keys):
        return ""
    removed_keys = _lost_keys(keys, launched)
    return _removal_line(keys, removed_keys or [])


# Opens the line that names the sections an update removed. Each name is a JSON string, so a
# title with a quote in it still reads back as one name.
_REMOVED_LINE_LEAD = "These sections Omnigent supplied earlier no longer apply: "


def _quoted(name: str) -> str:
    return json.dumps(name, ensure_ascii=False)


def _removal_title(key: tuple[str, str], titles: list[str]) -> str:
    """A removed section's name: its title, led by its "##" parent when another section
    shares the title, so the name says which one is gone."""
    parent, title = key
    if parent and titles.count(title) > 1:
        return f"{title} under {parent}"
    return title


def _split_removed(text: str) -> tuple[str, str, list[str]]:
    """*text* without its no-longer-apply line, that line, and the titles it names.

    The line counts only as one paragraph ending in a list of strings. Guidance that quotes
    the lead without that shape is text, so it can't fail the hook. A guidance paragraph that
    is exactly the removal line's form would still be read as it, since the two can't be told
    apart from the text alone.
    """
    start = text.rfind(_REMOVED_LINE_LEAD)
    if start == -1 or (start > 0 and not text[:start].endswith("\n\n")):
        return text, "", []
    line = text[start:]
    if "\n" in line or not line.endswith("."):
        return text, "", []
    try:
        names = json.loads("[" + line[len(_REMOVED_LINE_LEAD) : -1] + "]")
    except ValueError:
        return text, "", []
    if not isinstance(names, list) or not all(isinstance(name, str) for name in names):
        return text, "", []
    return text[:start].rstrip("\n"), line, names


def _with_parents(
    current: list[str], keys: list[tuple[str, str] | None], changed: set[int]
) -> list[str]:
    """The changed sections, each subsection led by its "##" section when that isn't sent.

    A "###" title alone doesn't say which section it belongs to, so the "##" piece goes first.
    That piece is its intro as it stands, or its heading alone when it has none. Sending the
    intro as it is replaces the launch copy with the same text, so only a "##" that really
    lost its intro removes one.
    """
    sent = {keys[i] for i in changed}
    piece_by_key = {key: current[i] for i, key in enumerate(keys) if key is not None}
    out: list[str] = []
    led: set[tuple[str, str]] = set()
    for i in sorted(changed):
        key = keys[i]
        if key is not None and key[0]:
            parent = ("", key[0])
            if parent not in sent and parent not in led:
                out.append(piece_by_key[parent])
                led.add(parent)
        out.append(current[i])
    return out


def _update_parts(notice: str, sections: list[str], tail: str) -> tuple[str, str]:
    """Carry *sections* in one payload when they fit, else binding rules and the rest apart.

    The binding payload keeps the mandate first, so a preview that cuts the rest still shows
    the rules that bind most.
    """
    ordered = _binding_first(sections)
    binding = [s for s in ordered if _is_binding(s)]
    rest = [s for s in ordered if not _is_binding(s)]
    single = notice + "\n\n".join([*ordered, tail] if tail else ordered)
    if len(single) <= INLINE_UPDATE_BUDGET_CHARS:
        return single, ""
    binding_text = notice + "\n\n".join([*binding, tail] if tail else binding)
    rest_text = PROJECT_INSTRUCTIONS_REST_NOTICE + "\n\n".join(rest) if rest else ""
    return binding_text, rest_text


def compose_project_instructions_parts(
    text: str | None, *, earlier: Sequence[str | None] | None = None
) -> tuple[str, str]:
    """Describe the current guidance as a binding payload and a rest payload for two hooks.

    The rest is empty when the binding payload holds everything. A removal is a single
    binding payload with no rest.

    :param earlier: Every text the process may hold now, when known. An update over
        :data:`INLINE_UPDATE_BUDGET_CHARS` then carries only the sections that changed.
    """
    if not text:
        return PROJECT_INSTRUCTIONS_REMOVED_NOTICE, ""
    whole = PROJECT_INSTRUCTIONS_UPDATED_NOTICE + text
    if len(whole) <= INLINE_UPDATE_BUDGET_CHARS:
        return whole, ""
    changed = _changed_sections(text, earlier) if earlier else None
    if changed is not None:
        sections, tail = changed
        return _update_parts(PROJECT_INSTRUCTIONS_CHANGED_SECTIONS_NOTICE, sections, tail)
    return _update_parts(PROJECT_INSTRUCTIONS_UPDATED_NOTICE, _sections(text), "")


def compose_project_instructions_update(
    text: str | None, *, earlier: Sequence[str | None] | None = None
) -> str:
    """Describe the current guidance or its explicit removal, as its binding payload.

    :param earlier: As for :func:`compose_project_instructions_parts`.
    """
    return compose_project_instructions_parts(text, earlier=earlier)[0]


def compose_session_start_update(text: str | None, *, launched: tuple[str | None] | None) -> str:
    """What a SessionStart (after /clear, compaction or resume) adds to the launch prompt.

    The launch prompt keeps its text, so only what changed since launch is added once the
    whole text would be over :data:`INLINE_UPDATE_BUDGET_CHARS`. The hook splits the result
    into binding and rest parts, see :func:`startup_context_parts`.

    :param launched: ``(text,)`` with the text the process launched with, or ``None``
        when it isn't known.
    :returns: The update, or ``""`` when the text is the one it launched with.
    """
    if launched is not None and text == launched[0]:
        return ""
    if not text:
        return PROJECT_INSTRUCTIONS_REMOVED_NOTICE
    removal = _whole_text_removal(text, launched) if launched is not None else ""
    whole = (
        PROJECT_INSTRUCTIONS_SESSION_START_NOTICE + text + (f"\n\n{removal}" if removal else "")
    )
    if len(whole) <= INLINE_UPDATE_BUDGET_CHARS:
        return whole
    changed = _changed_sections(text, launched) if launched is not None else None
    if changed is not None:
        sections, tail = changed
        body = "\n\n".join([*sections, tail] if tail else sections)
        return PROJECT_INSTRUCTIONS_SESSION_START_CHANGED_NOTICE + body
    return PROJECT_INSTRUCTIONS_SESSION_START_NOTICE + "\n\n".join(_binding_first(_sections(text)))


def update_fits_inline(*parts: str) -> bool:
    """Whether Claude Code shows the model every payload of an update in full.

    A payload too long for its hooks' pieces reaches the model only as a saved-file preview.
    """
    return all(
        _cap_len(chunk) <= HOOK_CONTEXT_CAP_CHARS for part in parts for chunk in hook_chunks(part)
    )


def deliver_claude_instructions_update(
    bridge_dir: Path,
    text: str | None,
    *,
    earlier: Sequence[str | None] | None = None,
    launched: tuple[str | None] | None = None,
) -> bool:
    """Reconcile hidden prompt guidance and retain the current version for SessionStart.

    :param earlier: As for :func:`compose_project_instructions_parts`.
    :param launched: As for :func:`compose_session_start_update`.
    :returns: Whether both payloads of the prompt update fit inline, so the model sees all of it.
    """
    from omnigent.harnesses.claude_native.bridge import (
        write_instructions_update,
        write_startup_instructions_update,
    )

    binding, rest = compose_project_instructions_parts(text, earlier=earlier)
    # One atomic write for both parts, so a prompt never reads a binding and a rest from
    # different updates.
    write_instructions_update(bridge_dir, binding, rest)
    # A failure here propagates, so delivery stays pending and the next turn retries.
    write_startup_instructions_update(
        bridge_dir, compose_session_start_update(text, launched=launched)
    )
    return update_fits_inline(binding, rest)
