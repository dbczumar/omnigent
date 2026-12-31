"""Product text never limits what an agent does by someone's rank or title.

Who an agent may send to as a person is that person's call, set in their own words when
they give a job, in their preferences or in the agent's mandate. A rank rule in built-in
text would apply one person's habit to every user, so this scans every string the
package ships (guidance, tool descriptions, prompts), every bundled skill file and the
built-in agents' prompt files.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from pathlib import Path

import omnigent

_PACKAGE_ROOT = Path(omnigent.__file__).parent

#: Folders whose text files are prompts: bundled skills and built-in agents.
_PROMPT_DIRS = (
    _PACKAGE_ROOT / "omni_agents" / "system_skills",
    _PACKAGE_ROOT / "resources" / "skills",
    _PACKAGE_ROOT / "onboarding" / "agent",
    *sorted((_PACKAGE_ROOT / "resources").glob("*/bundle")),
)
_PROMPT_SUFFIXES = {".md", ".txt", ".yaml", ".yml", ".json"}

# Any run of spaces or a line break, so a phrase wrapped across lines still matches.
_GAP = r"[-\s]+"

#: Words that name a person's rank. "Level" and "title" alone are left out: product text
#: uses them for access levels, log levels and ticket titles, even "whose level"; "rank"
#: alone means search ranking there.
_RANK_WORDS = re.compile(
    rf"(?i:\b(?:directors?|vice{_GAP}presidents?|senior{_GAP}staff|staff{_GAP}engineers?"
    rf"|principal{_GAP}engineers?|distinguished{_GAP}engineers?|seniority|executives?"
    rf"|c-suite|job{_GAP}titles?|reporting{_GAP}chain|management{_GAP}chain"
    rf"|leadership{_GAP}team|skip{_GAP}level"
    rf"|(?:anyone|someone|more|most){_GAP}senior|senior{_GAP}to"
    rf"|senior{_GAP}(?:people|persons?|recipients?|leaders?|leadership|engineers?|managers?)"
    rf")\b)"
    r"|\bE?S?VPs?\b|\bC[EOT]Os?\b"
)


def rank_rules_in(text: str) -> list[str]:
    return [" ".join(match.group(0).split()) for match in _RANK_WORDS.finditer(text)]


def _string_literals(path: Path) -> Iterator[tuple[int, str]]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            yield node.lineno, node.value


def _prompt_files() -> Iterator[tuple[Path, str]]:
    for prompt_dir in _PROMPT_DIRS:
        assert prompt_dir.is_dir(), prompt_dir
        for path in sorted(prompt_dir.rglob("*")):
            if not path.is_file() or (path.suffix and path.suffix not in _PROMPT_SUFFIXES):
                continue
            try:
                yield path, path.read_text(encoding="utf-8")
            except UnicodeDecodeError:  # a binary asset
                continue


def test_the_pattern_catches_a_rank_rule_and_spares_everyday_words() -> None:
    assert rank_rules_in("To a director, VP, Senior Staff or above, draft it first.") == [
        "director",
        "VP",
        "Senior Staff",
    ]
    assert rank_rules_in("Draft it first for anyone\nsenior, or a skip-level.") == [
        "anyone senior",
        "skip-level",
    ]
    assert rank_rules_in("the CEO, an EVP or the leadership team") == [
        "CEO",
        "EVP",
        "leadership team",
    ]
    assert rank_rules_in("an Editor's access level, the log level, the ticket's title") == []
    assert rank_rules_in("a grant whose level is Manager, or an unknown level") == []
    assert rank_rules_in("the working directory, a VPN or VPC, a service principal") == []


def test_no_shipped_string_or_prompt_file_has_a_rank_rule() -> None:
    found = [
        f"{path.relative_to(_PACKAGE_ROOT)}:{line}: {word}"
        for path in sorted(_PACKAGE_ROOT.rglob("*.py"))
        for line, text in _string_literals(path)
        for word in rank_rules_in(text)
    ]
    for path, text in _prompt_files():
        for match in _RANK_WORDS.finditer(text):
            line = text.count("\n", 0, match.start()) + 1
            found.append(f"{path.relative_to(_PACKAGE_ROOT)}:{line}: {match.group(0)!r}")
    assert found == [], (
        "Product text must not limit sends or other work by rank or title; only the person "
        "sets that, in their own words:\n" + "\n".join(found)
    )
