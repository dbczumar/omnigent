"""Enforce the Omni Agents architecture boundaries.

Three rules, all scoped to the repository tree passed in as ``root``:

* One-way dependency: ``omnigent.factory`` is the lower layer and must never
  import ``omnigent.omni_agents``. The dependency runs the other way.
* No hardcoded people or ranks: product code under ``omnigent.omni_agents``
  must not encode who may receive what based on seniority or rank. Routing
  such rules belongs in data supplied at runtime. Only Python identifiers are
  inspected, so comments, docstrings, and Markdown prose that state the policy
  are not flagged.
* Built-in/MCP tool prefix: registered Omni Agents tool names must use the
  ``sys_`` prefix, never ``omni_``.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from pathlib import Path

RULE_NAME = "omni-agents-architecture"
HINT = (
    "omnigent.factory must not import omnigent.omni_agents: invert the dependency through an "
    "interface that omni_agents implements or injects. Seniority, rank, and send-policy rules "
    "must be configuration supplied at runtime, not hardcoded in omnigent/omni_agents. "
    "Built-in/MCP tools must use the sys_ prefix rather than omni_."
)

# Non-tool string literals that legitimately start with ``omni_`` (DB table
# names and persisted chat card discriminators).
ALLOWED_OMNI_NON_TOOL_STRINGS = frozenset(
    {
        "omni_task_lifecycles",
        "omni_sweep_outcomes",
        "omni_live_watches",
        "omni_category_discoveries",
        "omni_skill_save",
    }
)
FORBIDDEN_OMNI_TOOL_RE = re.compile(
    r"^omni_(?:goal|task|skill|sweep|live_watch|category)_[a-z0-9_]+$"
)

FACTORY_PACKAGE = "omnigent.factory"
OMNI_AGENTS_PACKAGE = "omnigent.omni_agents"
PRODUCT_SUBTREE = Path("omnigent") / "omni_agents"

# Each pattern names a rule shape, not an instance: a rank tier, a seniority
# gate, or a draft-skip keyed on the audience's role. Matched against single
# identifiers, so word boundaries are letters-only: ``_`` separates words here.
RANK_RULE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(?<![A-Za-z])seniority[_-]?(?:rule|gate|threshold|filter)s?(?![A-Za-z])",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?<![A-Za-z])(?:vp|director|manager|executive|c[_-]?level)[_-](?:or|and)[_-]"
        r"(?:above|below)(?![A-Za-z])",
        re.IGNORECASE,
    ),
    re.compile(r"(?<![A-Za-z])skip[_-]draft[_-]for[_-]\w+", re.IGNORECASE),
    re.compile(r"(?<![A-Za-z])rank[_-]?(?:rule|gate|threshold)s?(?![A-Za-z])", re.IGNORECASE),
)


def _within(module: str, package: str) -> bool:
    return module == package or module.startswith(package + ".")


def _imported_modules(tree: ast.AST, module: str, is_package: bool) -> Iterator[tuple[str, int]]:
    """Yield every module name an import statement pulls in, with its line number."""
    package = module if is_package else module.rpartition(".")[0]
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name, node.lineno
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                # Resolve relative imports against the importing package.
                parts = package.split(".")
                parts = parts[: len(parts) - (node.level - 1)]
                base = ".".join(parts + ([base] if base else []))
            yield base, node.lineno
            # ``from omnigent import omni_agents`` names the submodule in the alias.
            for alias in node.names:
                yield f"{base}.{alias.name}", node.lineno


def factory_imports_omni_agents(root: Path) -> list[str]:
    """Flag every import of ``omnigent.omni_agents`` from inside ``omnigent.factory``."""
    factory = root / "omnigent" / "factory"
    if not factory.is_dir():
        return []
    violations: list[str] = []
    for path in sorted(factory.rglob("*.py")):
        relative = path.relative_to(root)
        module_parts = relative.with_suffix("").parts
        is_package = module_parts[-1] == "__init__"
        module = ".".join(module_parts[:-1] if is_package else module_parts)
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        except SyntaxError as error:
            violations.append(
                f"{relative}:{error.lineno or 1}: {RULE_NAME}: cannot parse ({error.msg})"
            )
            continue
        reported_lines: set[int] = set()
        for target, line in _imported_modules(tree, module, is_package):
            # One statement can name the package and a submodule; report it once.
            if _within(target, OMNI_AGENTS_PACKAGE) and line not in reported_lines:
                reported_lines.add(line)
                violations.append(
                    f"{relative}:{line}: {RULE_NAME}: {FACTORY_PACKAGE} must not import "
                    f"{target}; the dependency runs from omni_agents to factory"
                )
    return violations


def _identifiers(tree: ast.AST) -> Iterator[tuple[str, int]]:
    """Yield each name the code defines or uses, with its line number.

    Comments, docstrings, and string literals are not identifiers, so prose that
    states the policy never reaches the pattern match.
    """
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            yield node.name, node.lineno
        elif isinstance(node, ast.Name):
            yield node.id, node.lineno
        elif isinstance(node, ast.Attribute):
            yield node.attr, node.lineno
        elif isinstance(node, (ast.arg, ast.keyword)) and node.arg is not None:
            yield node.arg, node.lineno


def hardcoded_rank_rules(root: Path) -> list[str]:
    """Flag hardcoded seniority or rank send rules in product Python identifiers."""
    product = root / PRODUCT_SUBTREE
    if not product.is_dir():
        return []
    violations: list[str] = []
    for path in sorted(product.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        relative = path.relative_to(root)
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        except SyntaxError as error:
            violations.append(
                f"{relative}:{error.lineno or 1}: {RULE_NAME}: cannot parse ({error.msg})"
            )
            continue
        hits = sorted(
            (line, name, match.group(0))
            for name, line in _identifiers(tree)
            for pattern in RANK_RULE_PATTERNS
            if (match := pattern.search(name))
        )
        for line, name, matched in hits:
            violations.append(
                f"{relative}:{line}: {RULE_NAME}: hardcoded rank rule "
                f"'{name}' matches '{matched}'; supply this policy as runtime configuration"
            )
    return violations


def _registered_omni_tool_literals(tree: ast.AST) -> Iterator[tuple[str, int]]:
    """Yield ``(tool_name, lineno)`` for any registered ``omni_*`` tool name."""
    seen: set[tuple[str, int]] = set()

    def _emit(value: str, lineno: int) -> Iterator[tuple[str, int]]:
        key = (value, lineno)
        if key not in seen:
            seen.add(key)
            yield key

    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            is_tool_const = any(
                isinstance(target, ast.Name) and "TOOL" in target.id.upper()
                for target in node.targets
            )
            if (
                is_tool_const
                and isinstance(node.value, ast.Constant)
                and isinstance(node.value.value, str)
                and node.value.value.startswith("omni_")
                and node.value.value not in ALLOWED_OMNI_NON_TOOL_STRINGS
            ):
                yield from _emit(node.value.value, node.value.lineno)
        elif isinstance(node, ast.Call):
            for kw in node.keywords:
                if (
                    kw.arg == "name"
                    and isinstance(kw.value, ast.Constant)
                    and isinstance(kw.value.value, str)
                    and kw.value.value.startswith("omni_")
                    and kw.value.value not in ALLOWED_OMNI_NON_TOOL_STRINGS
                ):
                    yield from _emit(kw.value.value, kw.value.lineno)
        elif (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and node.value not in ALLOWED_OMNI_NON_TOOL_STRINGS
            and FORBIDDEN_OMNI_TOOL_RE.match(node.value)
        ):
            yield from _emit(node.value, node.lineno)


def forbidden_omni_tool_names(root: Path) -> list[str]:
    """Flag any ``omni_*`` built-in/MCP tool registration under ``omnigent/omni_agents``."""
    product = root / PRODUCT_SUBTREE
    if not product.is_dir():
        return []
    violations: list[str] = []
    for path in sorted(product.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        relative = path.relative_to(root)
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        except SyntaxError as error:
            violations.append(
                f"{relative}:{error.lineno or 1}: {RULE_NAME}: cannot parse ({error.msg})"
            )
            continue
        for name, line in sorted(_registered_omni_tool_literals(tree), key=lambda item: item[1]):
            violations.append(
                f"{relative}:{line}: {RULE_NAME}: built-in tool name '{name}' must use the "
                "'sys_' prefix instead of 'omni_'"
            )
    return violations


def check() -> list[str]:
    """Return one ``path:line: message`` per boundary violation in this checkout."""
    root = Path(__file__).resolve().parents[2]
    return (
        factory_imports_omni_agents(root)
        + hardcoded_rank_rules(root)
        + forbidden_omni_tool_names(root)
    )
