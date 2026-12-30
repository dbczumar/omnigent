"""Product text never limits what an agent does by someone's rank or title.

Who an agent may send to as a person is that person's call, set in their own words when
they give a job, in their preferences or in the agent's mandate. A rank rule in built-in
text would apply one person's habit to every user, so this scans every string the
package ships (guidance, tool descriptions, prompts) and every bundled skill file.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import omnigent

_PACKAGE_ROOT = Path(omnigent.__file__).parent

#: Bundled skill folders, read as text whatever their file type.
_SKILL_DIRS = (
    _PACKAGE_ROOT / "omni_agents" / "system_skills",
    _PACKAGE_ROOT / "resources" / "skills",
    _PACKAGE_ROOT / "onboarding" / "agent" / "skills",
)

#: Words that name a person's rank. "Level" and "title" alone are left out: product text
#: uses them for access levels, log levels and ticket titles, even "whose level".
_RANK_WORDS = re.compile(
    r"(?i:\b(?:directors?|vice[- ]presidents?|senior[- ]staff|staff engineers?"
    r"|principal engineers?|distinguished engineers?|seniority|c-suite|job titles?"
    r"|reporting chain|management chain"
    r"|senior (?:people|persons?|recipients?|leaders?|leadership|engineers?|managers?))\b)"
    r"|\bS?VPs?\b"
)


def _string_literals(path: Path) -> list[tuple[int, str]]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    return [
        (node.lineno, node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    ]


def rank_rules_in(text: str) -> list[str]:
    return [match.group(0) for match in _RANK_WORDS.finditer(text)]


def test_the_pattern_catches_a_rank_rule_and_spares_everyday_words() -> None:
    assert rank_rules_in("To a director, VP, Senior Staff or above, draft it first.") == [
        "director",
        "VP",
        "Senior Staff",
    ]
    assert rank_rules_in("Draft it first for senior people.") == ["senior people"]
    assert rank_rules_in("an Editor's access level, the log level, the ticket's title") == []
    assert rank_rules_in("a grant whose level is Manager, or an unknown level") == []
    assert rank_rules_in("the working directory and a service principal") == []


def test_no_shipped_string_or_skill_has_a_rank_rule() -> None:
    found = [
        f"{path.relative_to(_PACKAGE_ROOT)}:{line}: {word}"
        for path in sorted(_PACKAGE_ROOT.rglob("*.py"))
        for line, text in _string_literals(path)
        for word in rank_rules_in(text)
    ]
    for skill_dir in _SKILL_DIRS:
        assert skill_dir.is_dir(), skill_dir
        for path in sorted(p for p in skill_dir.rglob("*") if p.is_file()):
            try:
                lines = path.read_text(encoding="utf-8").splitlines()
            except UnicodeDecodeError:  # an image or other binary asset
                continue
            for line, text in enumerate(lines, 1):
                found += [
                    f"{path.relative_to(_PACKAGE_ROOT)}:{line}: {word}"
                    for word in rank_rules_in(text)
                ]
    assert found == [], (
        "Product text must not limit sends or other work by rank or title; only the person "
        "sets that, in their own words:\n" + "\n".join(found)
    )
