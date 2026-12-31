"""How big an Omni Agent session's startup text is, part by part.

A session launches with every provider's text joined (see
:func:`omnigent.server.session_instructions.current_session_instructions`): Omni's
guidance, then Factory's notice, the agent's rules (its mandate), a role's
instructions, its saved working state, the shared memory index, the board guidance,
the agent's skills and the preferences of the person the session works with or for:
the order in which they win when they conflict.
All of it is re-read on every launch, so it's measured as a whole against
:data:`STARTUP_TEXT_BUDGET_TOKENS`.
"""

from __future__ import annotations

from dataclasses import dataclass

from omnigent.omni_agents.mandate_edits import estimate_tokens
from omnigent.omni_agents.preferences import PREFERENCES_HEADING, WHO_HEADING
from omnigent.omni_agents.skills import SKILLS_HEADING
from omnigent.runtime.project_instructions_notice import (
    AGENT_MANDATE_HEADING,
    PROJECT_MANDATE_HEADING,
)

#: The whole startup text's budget, in estimated tokens. With every part at its usual
#: largest, the agent's Lead measures about 13,700 and its front lead about 7,100; the
#: Lead's board guidance is the largest part.
STARTUP_TEXT_BUDGET_TOKENS = 16_000

#: Each part's heading, in launch order, and where its project text ends, so a heading
#: quoted inside that text isn't taken for the next part.
_PARTS: tuple[tuple[str, tuple[str, ...], str | None], ...] = (
    ("omni_guidance", ("## Omni Agent\n",), None),
    ("factory_notice", ("## Factory project notice\n",), None),
    ("mandate", (PROJECT_MANDATE_HEADING, AGENT_MANDATE_HEADING), "</project_mandate>"),
    ("role_instructions", ("## Project identity: ",), "</project_identity_instructions>"),
    ("working_state", ("## Saved role working state\n",), "ROLE_WORKING_STATE>>>"),
    ("memory_index", ("## Shared project memory index\n",), "PROJECT_MEMORY_INDEX>>>"),
    ("start_guidance", ("## Work start guidance\n",), "</project_start_guidance>"),
    ("board_guidance", ("## Lead skill\n", "## Router\n", "## Working on tickets\n"), None),
    ("skills", (SKILLS_HEADING,), "SKILLS>>>"),
    ("preferences", (WHO_HEADING, PREFERENCES_HEADING), "PREFERENCES>>>"),
)


@dataclass(frozen=True)
class StartupTextSize:
    """The startup text's size in UTF-8 bytes and estimated tokens, with its parts'."""

    bytes: int
    estimated_tokens: int
    #: Each part found, in launch order, as (bytes, estimated tokens).
    parts: dict[str, tuple[int, int]]

    @property
    def over_budget(self) -> bool:
        return self.estimated_tokens > STARTUP_TEXT_BUDGET_TOKENS

    def summary(self) -> str:
        """One line per part and the total, for a log or a report."""
        lines = [
            f"{name}: {size:,} bytes, ~{tokens:,} tokens"
            for name, (size, tokens) in self.parts.items()
        ]
        lines.append(
            f"total: {self.bytes:,} bytes, ~{self.estimated_tokens:,} tokens "
            f"(budget {STARTUP_TEXT_BUDGET_TOKENS:,})"
        )
        return "\n".join(lines)


def _heading_at(text: str, heading: str, start: int) -> int:
    """Where *heading* opens a block at or after *start*, or -1."""
    if start == 0 and text.startswith(heading):
        return 0
    found = text.find("\n\n" + heading, start)
    return -1 if found < 0 else found + 2


def startup_text_size(text: str) -> StartupTextSize:
    """Measure *text*, a session's whole startup text, and each part found in it.

    Text before the first known part counts as ``other``, and a part this module doesn't
    know counts toward the part before it, so no text goes unmeasured.
    """
    starts: list[tuple[int, str]] = []
    cursor = 0
    for name, headings, closing in _PARTS:
        found = [at for heading in headings if (at := _heading_at(text, heading, cursor)) >= 0]
        if not found:
            continue
        at = min(found)
        starts.append((at, name))
        cursor = at + 1
        if closing is not None and (end := text.find(closing, at)) >= 0:
            cursor = end + len(closing)
    if not starts or starts[0][0] != 0:
        starts.insert(0, (0, "other"))
    parts: dict[str, tuple[int, int]] = {}
    for index, (at, name) in enumerate(starts):
        end = starts[index + 1][0] if index + 1 < len(starts) else len(text)
        piece = text[at:end].strip("\n")
        parts[name] = (len(piece.encode()), estimate_tokens(piece))
    return StartupTextSize(
        bytes=len(text.encode()), estimated_tokens=estimate_tokens(text), parts=parts
    )
