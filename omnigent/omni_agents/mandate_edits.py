"""Single-rule edits to an Omni Agent's mandate, their history, and Undo.

The mandate is in every session's startup text, so it stays near
:data:`MANDATE_TARGET_TOKENS` of standing rules; past that an edit reports it so the
agent tidies first. Edits address one section by its heading, one bullet by its text,
or the unheaded opening paragraph, and leave every other line as it was. There is no
whole-text write, so a change to one rule can't silently drop the others.

Every edit made through :func:`edit_mandate` is a :class:`MandateRevision`. Undoing one
reverts just that change and records a :class:`DoNotRedoRecord`, so the same edit (for
instance a self-auditor fix) is refused until the person who undid it, or a Manager,
deliberately redoes it.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import uuid
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from omnigent.errors import ErrorCode, OmnigentError
from omnigent.omni_agents.startup_text import MANDATE_TARGET_TOKENS, fenced_lines

#: Roughly four bytes of English text per token, the usual estimate.
BYTES_PER_TOKEN = 4
MANDATE_TARGET_BYTES = MANDATE_TARGET_TOKENS * BYTES_PER_TOKEN
#: The hard limit, the same as the project store's, which checks it again on write.
MANDATE_MAX_BYTES = 32_000

_HEADING = re.compile(r"^(#{1,6})[ \t]+(.*?)(?:[ \t]+#+)?[ \t]*$")
_BULLET = re.compile(r"^([ \t]*)([-*+]|\d+[.)])[ \t]+(.*)$")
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


class MandateEdit(BaseModel):
    """One change: a section by its heading, a bullet by its text, or the opening."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    operation: EditOperation
    #: The heading's text without #s; for bullet edits it narrows the search.
    section: str | None = Field(default=None, max_length=200)
    #: replace_bullet and remove_bullet: the bullet's text, or a part only it contains.
    bullet: str | None = Field(default=None, max_length=2_000)
    #: The new section body, bullet text (no leading "- "), or opening paragraph.
    text: str | None = Field(default=None, max_length=MANDATE_MAX_BYTES)


@dataclass(frozen=True)
class MandateSize:
    bytes: int
    estimated_tokens: int

    @property
    def over_target(self) -> bool:
        return self.bytes > MANDATE_TARGET_BYTES


def estimate_tokens(text: str) -> int:
    """A rough token count: UTF-8 bytes over :data:`BYTES_PER_TOKEN`."""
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


def _invalid(message: str) -> OmnigentError:
    return OmnigentError(message, code=ErrorCode.INVALID_INPUT)


def validate_mandate(text: str) -> str:
    """:raises OmnigentError: ``INVALID_INPUT`` when *text* is over :data:`MANDATE_MAX_BYTES`."""
    if len(text.encode()) > MANDATE_MAX_BYTES:
        raise _invalid(f"The mandate can be at most {MANDATE_MAX_BYTES:,} bytes")
    return text


def _normalized(text: str) -> str:
    return _SPACE.sub(" ", text).strip().casefold()


def _required(value: str | None, name: str, operation: str) -> str:
    if value is None or not value.strip():
        raise _invalid(f"{operation} needs `{name}`")
    return value.replace("\r\n", "\n").strip("\n")


def _bullet_text_argument(value: str | None, operation: str) -> str:
    return _LEADING_MARKER.sub("", _required(value, "text", operation).strip(), count=1)


@dataclass(frozen=True)
class _Span:
    start: int
    end: int


class _Doc:
    """The mandate's lines (``\n``-separated), and which of them are inside a code fence."""

    def __init__(self, mandate: str) -> None:
        self.lines = mandate.split("\n")
        self.fenced = fenced_lines(self.lines)

    def heading(self, index: int) -> re.Match[str] | None:
        return None if index in self.fenced else _HEADING.match(self.lines[index])

    def bullet(self, index: int) -> re.Match[str] | None:
        return None if index in self.fenced else _BULLET.match(self.lines[index])

    def has_headings(self) -> bool:
        return any(self.heading(n) for n in range(len(self.lines)))


def _indent(line: str) -> int:
    return len(line[: len(line) - len(line.lstrip(" \t"))].expandtabs())


def _section(doc: _Doc, heading: str) -> tuple[_Span, _Span]:
    """The section titled *heading*: its whole span, and its own lines before any
    sub-heading."""
    wanted = _normalized(heading.lstrip("#"))
    found = [
        (n, len(m.group(1)))
        for n in range(len(doc.lines))
        if (m := doc.heading(n)) and _normalized(m.group(2)) == wanted
    ]
    if len(found) != 1:
        raise _invalid(f"{'No' if not found else 'More than one'} section is headed {heading!r}")
    start, level = found[0]
    end = own = len(doc.lines)
    for n in range(start + 1, len(doc.lines)):
        if (m := doc.heading(n)) is not None:
            own = min(own, n)
            if len(m.group(1)) <= level:
                end = n
                break
    return _Span(start, end), _Span(start + 1, own)


def _bullet_spans(doc: _Doc, start: int, limit: int) -> tuple[_Span, _Span]:
    """The bullet on line *start*: its own lines, then those with its nested bullets.
    A blank line ends it unless the next text line is indented past its marker."""
    indent = _indent(doc.lines[start])
    own_end: int | None = None
    end = start + 1
    while end < limit:
        line = doc.lines[end]
        if not line.strip():
            following = next((n for n in range(end + 1, limit) if doc.lines[n].strip()), None)
            if following is None or _indent(doc.lines[following]) <= indent:
                break
        elif doc.heading(end) or _indent(line) <= indent:
            break
        elif own_end is None and doc.bullet(end):
            own_end = end
        end += 1
    own_end = end if own_end is None else own_end
    while own_end > start + 1 and not doc.lines[own_end - 1].strip():
        own_end -= 1
    return _Span(start, own_end), _Span(start, end)


def _bullets(doc: _Doc, scope: _Span) -> list[tuple[_Span, _Span]]:
    return [
        _bullet_spans(doc, n, scope.end) for n in range(scope.start, scope.end) if doc.bullet(n)
    ]


def _bullet_text(doc: _Doc, span: _Span) -> str:
    first = doc.bullet(span.start)
    assert first is not None
    return "\n".join(
        [first.group(3), *(doc.lines[n].strip() for n in range(span.start + 1, span.end))]
    )


def _find_bullet(doc: _Doc, scope: _Span, needle: str) -> tuple[_Span, _Span]:
    wanted = _normalized(_LEADING_MARKER.sub("", needle.strip(), count=1))
    spans = _bullets(doc, scope)
    texts = [_normalized(_bullet_text(doc, own)) for own, _ in spans]
    pairs = list(zip(spans, texts, strict=True))
    for matches in ([s for s, t in pairs if t == wanted], [s for s, t in pairs if wanted in t]):
        if len(matches) == 1:
            return matches[0]
        if matches:
            raise _invalid(f"More than one bullet contains {needle!r}; quote more of it")
    raise _invalid(f"No bullet contains {needle!r}")


def _bullet_lines(text: str, indent: str, marker: str) -> list[str]:
    first, *rest = text.strip().split("\n")
    hang = indent + " " * (len(marker) + 1)
    return [
        f"{indent}{marker} {first.strip()}",
        *(hang + ln.strip() if ln.strip() else "" for ln in rest),
    ]


def _trimmed(lines: list[str]) -> list[str]:
    end = len(lines)
    while end and not lines[end - 1].strip():
        end -= 1
    return lines[:end]


def _joined(*blocks: list[str]) -> list[str]:
    """Non-empty *blocks*, each trimmed, with one blank line between them."""
    out: list[str] = []
    for block in map(_trimmed, blocks):
        if block:
            out.extend([*([""] if out else []), *block])
    return out


def _new_heading_level(doc: _Doc) -> int:
    levels = [len(m.group(1)) for n in range(len(doc.lines)) if (m := doc.heading(n))]
    if not levels:
        return 2
    top = min(levels)
    # A lone top heading on the first line is the mandate's title, not a section.
    first = next((n for n, line in enumerate(doc.lines) if line.strip()), None)
    title = first is not None and (m := doc.heading(first)) and len(m.group(1)) == top
    return top + 1 if title and levels.count(top) == 1 and top < 6 else top


def _edit_section(doc: _Doc, edit: MandateEdit) -> list[str]:
    lines, operation = doc.lines, edit.operation
    heading = _required(edit.section, "section", operation).strip().lstrip("#").strip()
    if not heading or "\n" in heading:
        raise _invalid("`section` is one heading's text, on one line")
    if operation == "add_section":
        body = _required(edit.text, "text", operation)
        if any(
            (m := doc.heading(n)) and _normalized(m.group(2)) == _normalized(heading)
            for n in range(len(lines))
        ):
            raise _invalid(f"A section is already headed {heading!r}; edit that one")
        return _joined(lines, [f"{'#' * _new_heading_level(doc)} {heading}", *body.split("\n")])
    span, _ = _section(doc, heading)
    if operation == "remove_section":
        return _joined(lines[: span.start], lines[span.end :])
    body = _required(edit.text, "text", operation)
    return _joined([*lines[: span.start + 1], *body.split("\n")], lines[span.end :])


def _edit_bullet(doc: _Doc, edit: MandateEdit) -> list[str]:
    lines, operation = doc.lines, edit.operation
    scope = _Span(0, len(lines))
    if edit.section is not None and edit.section.strip():
        _, scope = _section(doc, edit.section)
    elif operation == "add_bullet" and doc.has_headings():
        raise _invalid("add_bullet needs `section` when the mandate has sections")
    if operation != "add_bullet":
        own, whole = _find_bullet(doc, scope, _required(edit.bullet, "bullet", operation))
        if operation == "remove_bullet":
            if whole.end > own.end:
                raise _invalid("That bullet has bullets under it; change or remove those first")
            return [*lines[: own.start], *lines[own.end :]]
        match = doc.bullet(own.start)
        assert match is not None
        # Bullets nested under it are rules of their own, so they stay.
        new = _bullet_lines(
            _bullet_text_argument(edit.text, operation), match.group(1), match.group(2)
        )
        return [*lines[: own.start], *new, *lines[own.end :]]
    text = _bullet_text_argument(edit.text, operation)
    spans = _bullets(doc, scope)
    if any(_normalized(_bullet_text(doc, own)) == _normalized(text) for own, _ in spans):
        raise _invalid("That bullet is already there; change it instead of adding it again")
    if spans:
        outer = min(_indent(lines[own.start]) for own, _ in spans)
        last = [whole for own, whole in spans if _indent(lines[own.start]) == outer][-1]
        match = doc.bullet(last.start)
        assert match is not None
        marker = match.group(2)
        if marker[0].isdigit():
            marker = f"{int(marker[:-1]) + 1}{marker[-1]}"
        end = last.end
        while end > last.start + 1 and not lines[end - 1].strip():
            end -= 1
        return [*lines[:end], *_bullet_lines(text, match.group(1), marker), *lines[end:]]
    # No bullets yet: start a list after the section's own text, before any sub-section.
    body = _trimmed(lines[scope.start : scope.end])
    if body and not doc.heading(scope.start + len(body) - 1):
        body.append("")
    tail = lines[scope.end :]
    return [
        *lines[: scope.start],
        *body,
        *_bullet_lines(text, "", "-"),
        *([""] if tail else []),
        *tail,
    ]


def _edit_opening(doc: _Doc, edit: MandateEdit) -> list[str]:
    """Edit the unheaded, non-list paragraph the mandate opens with."""
    lines = doc.lines
    start = next((n for n in range(len(lines)) if lines[n].strip()), None)
    if start is None or doc.heading(start):
        raise _invalid("The mandate doesn't open with an unheaded paragraph")
    if doc.bullet(start):
        raise _invalid("The mandate opens with a list; change its bullets instead")
    end = start + 1
    while end < len(lines) and lines[end].strip() and not doc.heading(end) and not doc.bullet(end):
        end += 1
    if any(n in doc.fenced for n in range(start, end + 1)):
        raise _invalid("The mandate opens with a code block; change the section it's in instead")
    while end < len(lines) and not lines[end].strip():
        end += 1
    if edit.operation == "remove_opening":
        return lines[end:]
    body = _required(edit.text, "text", edit.operation)
    new_doc = _Doc(body)
    taken = {_normalized(m.group(2)) for n in range(end, len(lines)) if (m := doc.heading(n))}
    for n in range(len(new_doc.lines)):
        if (m := new_doc.heading(n)) and _normalized(m.group(2)) in taken:
            raise _invalid(f"A section is already headed {m.group(2)!r}; edit that one")
    return _joined(body.split("\n"), lines[end:])


def apply_mandate_edit(mandate: str, edit: MandateEdit) -> str:
    """*mandate* with *edit* applied, every other line unchanged, validated as a mandate.

    :raises OmnigentError: ``INVALID_INPUT`` when the target is missing or ambiguous, an
        argument is missing, an added bullet is already there, a removed bullet has
        bullets under it, or the result is over the mandate's hard limit.
    """
    crlf = "\r\n" in mandate
    doc = _Doc(mandate.replace("\r\n", "\n"))
    if edit.operation.endswith("_opening"):
        updated = _edit_opening(doc, edit)
    elif edit.operation.endswith("_section"):
        updated = _edit_section(doc, edit)
    else:
        updated = _edit_bullet(doc, edit)
    result = "\n".join(updated).strip("\n")
    if mandate.endswith("\n") and result:
        result += "\n"
    return validate_mandate(result.replace("\n", "\r\n") if crlf else result)


def validate_mandate_size(text: str) -> MandateSize:
    """*text*'s size. :raises OmnigentError: ``INVALID_INPUT`` over the hard limit."""
    return mandate_size(validate_mandate(text))


def detect_duplicate_bullet(text: str, bullet_text: str) -> bool:
    """Whether *text* already has a bullet reading *bullet_text*, ignoring case and spacing."""
    doc = _Doc(text)
    wanted = _normalized(_LEADING_MARKER.sub("", bullet_text.strip(), count=1))
    return any(
        _normalized(_bullet_text(doc, own)) == wanted
        for own, _ in _bullets(doc, _Span(0, len(doc.lines)))
    )


@dataclass(frozen=True)
class MandateRevision:
    """One applied edit, with the text on either side of it."""

    revision_id: str
    before_text: str
    after_text: str
    edit: MandateEdit
    actor: str
    reason: str
    created_at: datetime
    undone: bool = False


@dataclass(frozen=True)
class DoNotRedoRecord:
    """An undone edit, which :func:`edit_mandate` refuses to apply again."""

    edit_fingerprint: str
    reason: str
    undone_by: str
    undone_at: datetime


@dataclass
class MandateHistory:
    """A mandate's current text, every edit made to it, and the edits not to redo."""

    mandate: str
    revisions: list[MandateRevision] = field(default_factory=list)
    do_not_redo: dict[str, DoNotRedoRecord] = field(default_factory=dict)

    def revision(self, revision_id: str) -> MandateRevision:
        found = next((r for r in self.revisions if r.revision_id == revision_id), None)
        if found is None:
            raise OmnigentError(f"No mandate edit {revision_id!r}", code=ErrorCode.NOT_FOUND)
        return found


#: What :func:`edit_fingerprint` returns: a lowercase SHA-256 hex digest, the key format
#: the self-auditor's persistent do-not-redo records use.
EDIT_FINGERPRINT_PATTERN = re.compile(r"[0-9a-f]{64}")


def edit_fingerprint(edit: MandateEdit) -> str:
    """A stable key for *edit*: the same change, however it is spaced or cased.

    It matches :data:`EDIT_FINGERPRINT_PATTERN`, so the self-auditor can store it as is.
    """
    parts = [edit.operation, edit.section, edit.bullet, edit.text]
    payload = json.dumps([p if p is None else _normalized(p) for p in parts])
    return hashlib.sha256(payload.encode()).hexdigest()


def is_blocked_by_undo(history: MandateHistory, edit: MandateEdit) -> bool:
    """Whether someone undid this same edit, so it mustn't be made again unasked."""
    return edit_fingerprint(edit) in history.do_not_redo


def edit_mandate(
    history: MandateHistory,
    edit: MandateEdit,
    *,
    actor: str,
    reason: str,
    redo_undone: bool = False,
    actor_is_manager: bool = False,
    now: datetime | None = None,
) -> MandateRevision:
    """Apply *edit* to *history* as a new revision.

    *redo_undone* is *actor* deliberately redoing an undone edit, which clears its
    :class:`DoNotRedoRecord`. Only the person who undid it may, or a Manager
    (*actor_is_manager*), so nobody else, the self-auditor included, can override an Undo.

    :raises OmnigentError: ``CONFLICT`` for an undone edit without *redo_undone*;
        ``FORBIDDEN`` for *redo_undone* by someone who may not redo it; ``INVALID_INPUT``
        as :func:`apply_mandate_edit`, or for an edit that changes nothing.
    """
    fingerprint = edit_fingerprint(edit)
    blocked = history.do_not_redo.get(fingerprint)
    if blocked is not None:
        if not redo_undone:
            raise OmnigentError(
                f"{blocked.undone_by} undid this change before ({blocked.reason}); "
                "don't make it again unless they ask",
                code=ErrorCode.CONFLICT,
            )
        may_redo = actor_is_manager or (bool(actor) and actor == blocked.undone_by)
        if not may_redo:
            raise OmnigentError(
                f"Only {blocked.undone_by}, who undid this change, or a Manager can redo it",
                code=ErrorCode.FORBIDDEN,
            )
    after = apply_mandate_edit(history.mandate, edit)
    if after == history.mandate:
        raise _invalid("That edit doesn't change the mandate")
    history.do_not_redo.pop(fingerprint, None)
    revision = MandateRevision(
        revision_id=uuid.uuid4().hex,
        before_text=history.mandate,
        after_text=after,
        edit=edit,
        actor=actor,
        reason=reason,
        created_at=now or datetime.now(UTC),
    )
    history.revisions.append(revision)
    history.mandate = after
    return revision


def _reverted(current: str, before: str, after: str) -> str | None:
    """*current* with the one hunk that turned *before* into *after* turned back, or
    ``None`` when later edits changed that hunk or its neighbouring lines."""
    if current == after:
        return before
    old, new, now = before.split("\n"), after.split("\n"), current.split("\n")
    prefix = 0
    while prefix < min(len(old), len(new)) and old[prefix] == new[prefix]:
        prefix += 1
    suffix = 0
    while suffix < min(len(old), len(new)) - prefix and old[-1 - suffix] == new[-1 - suffix]:
        suffix += 1
    lead, trail = new[max(prefix - 1, 0) : prefix], new[len(new) - suffix :][:1]
    needle = [*lead, *new[prefix : len(new) - suffix], *trail]
    hits = [n for n in range(len(now) - len(needle) + 1) if now[n : n + len(needle)] == needle]
    if len(hits) != 1:
        return None
    at = hits[0]
    restored = [*lead, *old[prefix : len(old) - suffix], *trail]
    return "\n".join([*now[:at], *restored, *now[at + len(needle) :]])


def undo_mandate_edit(
    history: MandateHistory,
    revision_id: str,
    actor: str,
    *,
    reason: str | None = None,
    now: datetime | None = None,
) -> MandateRevision:
    """Revert one revision, keeping later edits, and record that it mustn't be redone.

    :raises OmnigentError: ``NOT_FOUND`` for an unknown revision; ``CONFLICT`` when it is
        already undone or later edits changed the same lines.
    """
    revision = history.revision(revision_id)
    if revision.undone:
        raise OmnigentError("That edit is already undone", code=ErrorCode.CONFLICT)
    reverted = _reverted(history.mandate, revision.before_text, revision.after_text)
    if reverted is None:
        raise OmnigentError(
            "Later edits changed the same rule; edit it directly instead",
            code=ErrorCode.CONFLICT,
        )
    history.mandate = validate_mandate(reverted)
    undone = replace(revision, undone=True)
    history.revisions[history.revisions.index(revision)] = undone
    record = DoNotRedoRecord(
        edit_fingerprint=edit_fingerprint(revision.edit),
        reason=reason or f"undid: {revision.reason}",
        undone_by=actor,
        undone_at=now or datetime.now(UTC),
    )
    history.do_not_redo[record.edit_fingerprint] = record
    return undone
