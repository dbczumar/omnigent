"""Small, targeted edits to an Omni Agent's mandate, and its size against a short target.

The mandate is in every one of the agent's sessions' startup text, so it stays short:
about :data:`MANDATE_TARGET_TOKENS` tokens of standing rules. That is a soft target. The
hard limit is still :data:`~omnigent.factory.project_settings.PROJECT_MANDATE_MAX_BYTES`,
and past the target an edit reports it so the agent tidies before adding more.

Edits address one section, by its Markdown heading, one bullet, by its text, or the
unheaded paragraph the mandate opens with, and leave every other line as it was. There
is deliberately no whole-text write, so a change to one rule can't silently drop the
others.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict, Field

from omnigent.errors import ErrorCode, OmnigentError
from omnigent.planes.project_records import PROJECT_MANDATE_MAX_BYTES, validate_mandate

if TYPE_CHECKING:
    from omnigent.omni_agents.scope import ActingFor

#: The mandate's soft size target, in estimated tokens.
MANDATE_TARGET_TOKENS = 1_500
#: Roughly four bytes of English text per token, the usual estimate.
BYTES_PER_TOKEN = 4
#: :data:`MANDATE_TARGET_TOKENS` in UTF-8 bytes, which is what is measured.
MANDATE_TARGET_BYTES = MANDATE_TARGET_TOKENS * BYTES_PER_TOKEN

_HEADING = re.compile(r"^(#{1,6})[ \t]+(.*?)(?:[ \t]+#+)?[ \t]*$")
_BULLET = re.compile(r"^([ \t]*)([-*+]|\d+[.)])[ \t]+(.*)$")
_FENCE = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})")
_LEADING_MARKER = re.compile(r"^[ \t]*(?:[-*+]|\d+[.)])[ \t]+")
_SPACE = re.compile(r"\s+")

EditOperation = Literal[
    "replace_section",
    "add_section",
    "remove_section",
    "replace_bullet",
    "add_bullet",
    "remove_bullet",
    "replace_opening",
    "remove_opening",
]

#: The heading a new agent's starting instructions are seeded under.
SEEDED_INSTRUCTIONS_HEADING = "Instructions"


class MandateEdit(BaseModel):
    """One change to the mandate: a section by its heading, a bullet by its text, or the
    unheaded paragraph it opens with."""

    model_config = ConfigDict(extra="forbid")

    operation: EditOperation = Field(
        description=(
            "replace_section, add_section or remove_section change the section under "
            "`section`; replace_bullet, add_bullet or remove_bullet change one bullet; "
            "replace_opening or remove_opening change the unheaded paragraph the mandate "
            "opens with, before any heading."
        )
    )
    section: str | None = Field(
        default=None,
        max_length=200,
        description=(
            "The section's heading text, without the #s. Required for section edits and "
            "add_section; for bullet edits it narrows the search to that section."
        ),
    )
    bullet: str | None = Field(
        default=None,
        max_length=2_000,
        description=(
            "For replace_bullet and remove_bullet: the bullet's current text, or a part "
            "of it that only that bullet contains."
        ),
    )
    text: str | None = Field(
        default=None,
        max_length=PROJECT_MANDATE_MAX_BYTES,
        description=(
            "The new section body (replace_section, add_section), bullet text without its "
            "leading '- ' (replace_bullet, add_bullet), or the opening paragraph's "
            "replacement (replace_opening), which may be headed bullets."
        ),
    )


@dataclass(frozen=True)
class MandateSize:
    """How big a mandate is against its target."""

    bytes: int
    estimated_tokens: int

    @property
    def over_target(self) -> bool:
        return self.bytes > MANDATE_TARGET_BYTES


def estimate_tokens(text: str) -> int:
    """A rough token count for *text*: its UTF-8 bytes over :data:`BYTES_PER_TOKEN`."""
    return math.ceil(len(text.encode()) / BYTES_PER_TOKEN)


def mandate_size(mandate: str) -> MandateSize:
    return MandateSize(bytes=len(mandate.encode()), estimated_tokens=estimate_tokens(mandate))


def over_target_note(mandate: str) -> str | None:
    """What to tell the agent when *mandate* is past its target, else ``None``."""
    size = mandate_size(mandate)
    if not size.over_target:
        return None
    return (
        f"The mandate is now about {size.estimated_tokens:,} tokens, over its "
        f"{MANDATE_TARGET_TOKENS:,}-token target. Tidy it before adding more: merge rules "
        "that overlap, and move procedures, reference material and facts into memory."
    )


#: A skill name set off as one, next to "skill": `notes` skill, "notes" skill, skill `notes`.
#: The bounded name keeps the search linear in the text's length.
_QUOTED_SKILL = re.compile(
    r"[`\"'\u2018\u201c*]{1,2}[a-z0-9][a-z0-9_-]{0,63}[`\"'\u2019\u201d*]{1,2}\s+skill\b"
    r"|\bskill\s+(?:named\s+|called\s+)?[`\"'\u2018\u201c*]{1,2}[a-z0-9][a-z0-9_-]{0,63}"
    r"[`\"'\u2019\u201d*]",
    re.IGNORECASE,
)
_SKILL_WORD = re.compile(r"\bskills?\b", re.IGNORECASE)
#: Why a rule may not name a skill: the skill list already offers each one.
SKILL_IN_MANDATE_REFUSAL = (
    "Refused: don't name a skill in your mandate. Your skills are listed for you with "
    "when to use each, so no rule is needed to follow one, and a rule naming one goes "
    "stale once it's discarded or deleted. To have a skill used more often, sharpen its "
    "description instead."
)


def mentions_skills(text: str) -> bool:
    """Whether *text* speaks of a skill at all, which :func:`names_a_skill` needs."""
    return _SKILL_WORD.search(text) is not None


def names_a_skill(text: str, skill_names: Iterable[str] = ()) -> bool:
    """Whether *text*, which speaks of a skill, names one: any name set off as a skill's,
    or one of *skill_names* in any case, its hyphens also written as spaces or underscores."""
    if not mentions_skills(text):
        return False
    if _QUOTED_SKILL.search(text):
        return True
    for name in skill_names:
        words = r"[-_\s]+".join(re.escape(part) for part in name.split("-") if part)
        if words and re.search(rf"(?<![\w-]){words}(?![\w-])", text, re.IGNORECASE):
            return True
    return False


def _invalid(message: str) -> OmnigentError:
    return OmnigentError(message, code=ErrorCode.INVALID_INPUT)


def _normalized(text: str) -> str:
    return _SPACE.sub(" ", text).strip().casefold()


def _required(value: str | None, name: str, operation: str) -> str:
    """*value* without surrounding blank lines; its first line keeps its indent."""
    if value is None or not value.strip():
        raise _invalid(f"{operation} needs `{name}`")
    return value.strip("\r\n")


def _bullet_text_argument(value: str | None, operation: str) -> str:
    """The new bullet's text, without a marker the caller included."""
    return _LEADING_MARKER.sub("", _required(value, "text", operation).strip(), count=1)


@dataclass(frozen=True)
class _Span:
    """Lines ``[start, end)`` of the mandate."""

    start: int
    end: int


class _Doc:
    """The mandate's lines, split on ``\n`` only so a line's ``\r`` and any other
    character stay as they were, with which lines are inside a code fence."""

    def __init__(self, mandate: str) -> None:
        self.lines = mandate.split("\n")
        self.eol = "\r" if "\r\n" in mandate else ""
        self.fenced: set[int] = set()
        fence: str | None = None
        for index, line in enumerate(self.lines):
            match = _FENCE.match(line)
            if fence is not None:
                self.fenced.add(index)
                if match and match.group(1)[0] == fence[0] and len(match.group(1)) >= len(fence):
                    fence = None
            elif match:
                self.fenced.add(index)
                fence = match.group(1)

    def text(self, index: int) -> str:
        return self.lines[index].rstrip("\r")

    def heading(self, index: int) -> re.Match[str] | None:
        return None if index in self.fenced else _HEADING.match(self.text(index))

    def bullet(self, index: int) -> re.Match[str] | None:
        return None if index in self.fenced else _BULLET.match(self.text(index))

    def new(self, lines: list[str]) -> list[str]:
        """*lines* written with the mandate's own line ending."""
        return [line + self.eol for line in lines]


def _indent(line: str) -> int:
    stripped = line.lstrip(" \t")
    return len(line[: len(line) - len(stripped)].expandtabs())


def _section(doc: _Doc, heading: str) -> tuple[_Span, _Span, int]:
    """The section titled *heading*: its whole span (heading line and sub-sections), its
    own lines (up to its first sub-heading), and its level."""
    wanted = _normalized(heading.lstrip("#"))
    found = [
        (index, len(match.group(1)))
        for index in range(len(doc.lines))
        if (match := doc.heading(index)) and _normalized(match.group(2)) == wanted
    ]
    if not found:
        raise _invalid(f"No section is headed {heading!r}")
    if len(found) > 1:
        raise _invalid(f"More than one section is headed {heading!r}")
    start, level = found[0]
    end = own = len(doc.lines)
    for index in range(start + 1, len(doc.lines)):
        match = doc.heading(index)
        if match is None:
            continue
        own = min(own, index)
        if len(match.group(1)) <= level:
            end = index
            break
    return _Span(start, end), _Span(start + 1, own), level


def _bullet_spans(doc: _Doc, start: int, limit: int) -> tuple[_Span, _Span]:
    """The bullet on line *start*: its own lines, then its own lines with nested ones.

    Its own lines are its line and any continuation indented past its marker, up to a
    nested bullet. A blank line ends it unless the next text line is indented past it.
    """
    indent = _indent(doc.text(start))
    own_end: int | None = None
    end = start + 1
    while end < limit:
        line = doc.text(end)
        if not line.strip():
            following = next((n for n in range(end + 1, limit) if doc.text(n).strip()), None)
            if following is None or _indent(doc.text(following)) <= indent:
                break
            end += 1
            continue
        if doc.heading(end) or _indent(line) <= indent:
            break
        if own_end is None and doc.bullet(end):
            own_end = end
        end += 1
    if own_end is None:
        own_end = end
    while own_end > start + 1 and not doc.text(own_end - 1).strip():
        own_end -= 1
    return _Span(start, own_end), _Span(start, end)


def _bullets(doc: _Doc, scope: _Span) -> list[tuple[_Span, _Span]]:
    return [
        _bullet_spans(doc, index, scope.end)
        for index in range(scope.start, scope.end)
        if doc.bullet(index)
    ]


def _bullet_text(doc: _Doc, span: _Span) -> str:
    first = doc.bullet(span.start)
    assert first is not None
    rest = (doc.text(n).strip() for n in range(span.start + 1, span.end))
    return "\n".join([first.group(3), *rest])


def _find_bullet(doc: _Doc, scope: _Span, needle: str) -> tuple[_Span, _Span]:
    wanted = _normalized(_LEADING_MARKER.sub("", needle.strip(), count=1))
    spans = _bullets(doc, scope)
    texts = [_normalized(_bullet_text(doc, own)) for own, _ in spans]
    exact = [spans[n] for n, text in enumerate(texts) if text == wanted]
    if len(exact) == 1:
        return exact[0]
    partial = [spans[n] for n, text in enumerate(texts) if wanted in text]
    if len(partial) == 1:
        return partial[0]
    if not partial:
        raise _invalid(f"No bullet contains {needle!r}")
    raise _invalid(f"More than one bullet contains {needle!r}; quote more of it")


def _bullet_lines(text: str, indent: str, marker: str) -> list[str]:
    first, *rest = text.strip().split("\n")
    hang = indent + " " * (len(marker) + 1)
    return [
        f"{indent}{marker} {first.strip()}",
        *(hang + line.strip() if line.strip() else "" for line in rest),
    ]


def _next_marker(marker: str) -> str:
    """The marker after *marker* in its list: the same bullet, or the next number."""
    if marker[0].isdigit():
        return f"{int(marker[:-1]) + 1}{marker[-1]}"
    return marker


def _trimmed(lines: list[str]) -> list[str]:
    """*lines* without trailing blank lines."""
    end = len(lines)
    while end and not lines[end - 1].strip():
        end -= 1
    return lines[:end]


def _joined(*blocks: list[str], blank: str = "") -> list[str]:
    """Non-empty *blocks*, each trimmed, with one *blank* line between them."""
    out: list[str] = []
    for block in blocks:
        block = _trimmed(block)
        if block:
            out.extend([*([blank] if out else []), *block])
    return out


def _new_heading_level(doc: _Doc) -> int:
    levels = [len(match.group(1)) for n in range(len(doc.lines)) if (match := doc.heading(n))]
    if not levels:
        return 2
    top = min(levels)
    # A lone top heading on the first line is the mandate's title, not a section.
    first = next((n for n, line in enumerate(doc.lines) if line.strip()), None)
    title = first is not None and (match := doc.heading(first)) and len(match.group(1)) == top
    if title and levels.count(top) == 1 and top < 6:
        return top + 1
    return top


def _edit_section(doc: _Doc, edit: MandateEdit) -> list[str]:
    lines = doc.lines
    operation = edit.operation
    heading = _required(edit.section, "section", operation).strip().lstrip("#").strip()
    if not heading or "\n" in heading or "\r" in heading:
        raise _invalid("`section` is one heading's text, on one line")
    if operation == "add_section":
        body = _required(edit.text, "text", operation)
        try:
            _section(doc, heading)
        except OmnigentError as exc:
            if not exc.message.startswith("No section"):
                raise
        else:
            raise _invalid(f"A section is already headed {heading!r}; edit that one")
        marks = "#" * _new_heading_level(doc)
        return _joined(lines, doc.new([f"{marks} {heading}", *body.split("\n")]), blank=doc.eol)
    span, _, _ = _section(doc, heading)
    if operation == "remove_section":
        return _joined(lines[: span.start], lines[span.end :], blank=doc.eol)
    body = _required(edit.text, "text", operation)
    return _joined(
        [*lines[: span.start + 1], *doc.new(body.split("\n"))], lines[span.end :], blank=doc.eol
    )


def _edit_bullet(doc: _Doc, edit: MandateEdit) -> list[str]:
    lines = doc.lines
    operation = edit.operation
    scope = _Span(0, len(lines))
    if edit.section is not None and edit.section.strip():
        _, scope, _ = _section(doc, edit.section)
    elif any(doc.heading(n) for n in range(len(lines))):
        if operation == "add_bullet":
            raise _invalid("add_bullet needs `section` when the mandate has sections")
    if operation != "add_bullet":
        own, whole = _find_bullet(doc, scope, _required(edit.bullet, "bullet", operation))
        if operation == "remove_bullet":
            if whole.end > own.end:
                raise _invalid("That bullet has bullets under it; change or remove those first")
            return [*lines[: own.start], *lines[own.end :]]
        match = doc.bullet(own.start)
        assert match is not None
        text = _bullet_text_argument(edit.text, operation)
        # Bullets nested under it are rules of their own, so they stay.
        new = doc.new(_bullet_lines(text, match.group(1), match.group(2)))
        return [*lines[: own.start], *new, *lines[own.end :]]
    text = _bullet_text_argument(edit.text, operation)
    spans = _bullets(doc, scope)
    if any(_normalized(_bullet_text(doc, own)) == _normalized(text) for own, _ in spans):
        raise _invalid("That bullet is already there; change it instead of adding it again")
    if spans:
        outer = min(_indent(doc.text(own.start)) for own, _ in spans)
        _, last = [spans_ for spans_ in spans if _indent(doc.text(spans_[0].start)) == outer][-1]
        match = doc.bullet(last.start)
        assert match is not None
        end = last.end
        while end > last.start + 1 and not doc.text(end - 1).strip():
            end -= 1
        new = doc.new(_bullet_lines(text, match.group(1), _next_marker(match.group(2))))
        return [*lines[:end], *new, *lines[end:]]
    # No bullets yet: start a list after the section's own text, before any sub-section.
    body = _trimmed(lines[scope.start : scope.end])
    if body and not doc.heading(scope.start + len(body) - 1):
        body.append(doc.eol)
    tail = lines[scope.end :]
    new = doc.new(_bullet_lines(text, "", "-"))
    return [*lines[: scope.start], *body, *new, *([doc.eol] if tail else []), *tail]


def _opening(doc: _Doc) -> _Span:
    """The paragraph the mandate opens with: its first lines of text, up to a blank line,
    when no heading comes first and they aren't a list, which bullet edits address."""
    start = next((n for n in range(len(doc.lines)) if doc.text(n).strip()), None)
    if start is None or doc.heading(start):
        raise _invalid("The mandate doesn't open with an unheaded paragraph")
    if doc.bullet(start):
        raise _invalid("The mandate opens with a list; change its bullets instead")
    end = start + 1
    while end < len(doc.lines) and doc.text(end).strip() and not doc.heading(end):
        if doc.bullet(end):
            break
        end += 1
    if any(n in doc.fenced for n in range(start, end + 1)):
        raise _invalid("The mandate opens with a code block; change the section it's in instead")
    return _Span(start, end)


def _edit_opening(doc: _Doc, edit: MandateEdit) -> list[str]:
    span = _opening(doc)
    lines = doc.lines
    rest = span.end
    while rest < len(lines) and not doc.text(rest).strip():
        rest += 1
    if edit.operation == "remove_opening":
        return lines[rest:]
    body = _required(edit.text, "text", edit.operation)
    new_doc = _Doc(body)
    taken = {
        _normalized(match.group(2)) for n in range(rest, len(lines)) if (match := doc.heading(n))
    }
    for n in range(len(new_doc.lines)):
        if (match := new_doc.heading(n)) and _normalized(match.group(2)) in taken:
            raise _invalid(f"A section is already headed {match.group(2)!r}; edit that one")
    return _joined(doc.new(body.split("\n")), lines[rest:], blank=doc.eol)


def seeded_mandate(instructions: str) -> str:
    """A new agent's starting *instructions* as a mandate its own edits can address.

    Text that has a heading keeps its shape. Otherwise it goes under
    :data:`SEEDED_INSTRUCTIONS_HEADING`, and each line of plain prose becomes a bullet, so
    one rule can later change without the rest. Lists, their continuation lines, code
    blocks, tables and quotes stay as written.
    """
    text = instructions.replace("\r\n", "\n").strip()
    doc = _Doc(text)
    if not text or any(doc.heading(n) for n in range(len(doc.lines))):
        return text
    body: list[str] = []
    in_list = False
    for index, line in enumerate(doc.lines):
        if not line.strip():
            in_list = False
            body.append("")
        elif index in doc.fenced or line.lstrip().startswith(("|", ">")):
            body.append(line)
        elif doc.bullet(index):
            in_list = True
            body.append(line)
        elif in_list and line[:1] in (" ", "\t"):
            body.append(line)
        else:
            in_list = False
            body.append(f"- {line.strip()}")
    # Blank lines between prose rules would split them into separate lists.
    compact = [
        line
        for n, line in enumerate(body)
        if line
        or n in doc.fenced
        or not (
            body[n - 1].startswith("- ") and n + 1 < len(body) and body[n + 1].startswith("- ")
        )
    ]
    return f"## {SEEDED_INSTRUCTIONS_HEADING}\n" + "\n".join(compact)


def apply_mandate_edit(mandate: str, edit: MandateEdit) -> str:
    """*mandate* with *edit* applied, every other line unchanged, validated as a mandate.

    :raises OmnigentError: ``INVALID_INPUT`` when the target isn't found or is ambiguous,
        an argument is missing, a bullet being added is already there, a bullet being
        removed has bullets under it, an opening edit finds no unheaded opening paragraph,
        or the result is over the mandate's hard limit.
    """
    doc = _Doc(mandate)
    if edit.operation.endswith("_opening"):
        updated = _edit_opening(doc, edit)
    elif edit.operation.endswith("_section"):
        updated = _edit_section(doc, edit)
    else:
        updated = _edit_bullet(doc, edit)
    result = "\n".join(updated).strip("\r\n")
    if mandate.endswith("\n") and result:
        result += doc.eol + "\n"
    return validate_mandate(result)


#: Why a worker on a task can't change the agent's rules: it acts for the task's requester.
TASK_MANDATE_REFUSAL = (
    "only this agent's Managers can change its rules (its mandate), and the person this "
    "task is for is {role}. Don't change the rule or work around it. Say which rule "
    "stands in the way in your report, and ask one of the agent's Managers to make the "
    "change."
)
#: A session on tasks for no single person, or with none read, has no one's rights to use.
TASK_NO_REQUESTER_MANDATE = (
    "this session works on tasks for no single person, so it can't change the agent's "
    "rules (its mandate). Only a Manager can, and only on a task they asked for."
)
#: The person a task is for has no access to the agent, so the task can't reach its rules.
TASK_NO_ACCESS_MANDATE = (
    "the person this task is for has no access to this agent, so this session can't "
    "change its rules (its mandate). Say so in your report."
)


def level_role(level: int | None) -> str:
    from omnigent.factory.access import LEVEL_NAMES

    return {"Editor": "an Editor", "Viewer": "a Viewer"}.get(
        LEVEL_NAMES.get(level, "") if level is not None else "", "not a Manager"
    )


def access_role(level: int | None) -> str:
    """The person's access on the agent as a phrase, for refusals that name a level."""
    from omnigent.factory.access import LEVEL_NAMES

    return {"Viewer": "a Viewer", "Editor": "an Editor", "Manager": "a Manager"}.get(
        LEVEL_NAMES.get(level, "") if level is not None else "", "someone with no access"
    )


#: Why a worker on a task can't set the agent's description: it acts for the task's requester.
TASK_DESCRIPTION_REFUSAL = (
    "only an Editor or a Manager of this agent can change its description, and the person "
    "this task is for is {role}. Don't change it or work around it. Say which change "
    "stands in the way in your report."
)
#: A session on tasks for no single person can't set the description, as it can't set the mandate.
TASK_NO_REQUESTER_DESCRIPTION = (
    "this session works on tasks for no single person, so it can't change the agent's "
    "description. Only an Editor or a Manager can, on a task they asked for."
)
#: The person a task is for has no access to the agent, so the task can't reach its description.
TASK_NO_ACCESS_DESCRIPTION = (
    "the person this task is for has no access to this agent, so this session can't change "
    "its description. Say so in your report."
)


def worker_description_refusal(acting: ActingFor | None) -> str | None:
    """Why a worker acting with *acting*'s rights may not set the description, or ``None``.

    An Editor may set it, unlike the mandate, which needs a Manager. ``None`` also means the
    session isn't a worker. The reason has no ``Refused:`` prefix; the caller adds it.
    """
    from omnigent.server.auth import LEVEL_EDIT

    if acting is None:
        return None
    if acting.person is None:
        return TASK_NO_REQUESTER_DESCRIPTION
    if acting.level is None:
        return TASK_NO_ACCESS_DESCRIPTION
    if acting.level < LEVEL_EDIT:
        return TASK_DESCRIPTION_REFUSAL.format(role=access_role(acting.level))
    return None


def worker_mandate_refusal(acting: ActingFor | None, *, proposing: bool) -> str | None:
    """Why a worker acting with *acting*'s rights may not write the mandate, or ``None``.

    A write needs a Manager, so an Editor's worker is refused a write but may propose
    one: ``proposing`` lets it through, and the caller files a proposal instead. No
    single requester, or one without access, is refused either way. ``None`` means the
    session isn't a worker. The reason has no ``Refused:`` prefix; the caller adds it.
    """
    from omnigent.server.auth import LEVEL_MANAGE

    if acting is None:
        return None
    if acting.person is None:
        return TASK_NO_REQUESTER_MANDATE
    if acting.level is None:
        return TASK_NO_ACCESS_MANDATE
    if not proposing and acting.level < LEVEL_MANAGE:
        return TASK_MANDATE_REFUSAL.format(role=level_role(acting.level))
    return None
