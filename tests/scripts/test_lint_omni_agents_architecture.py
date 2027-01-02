"""Unit tests for the omni-agents architecture boundary lint.

Each test builds a miniature repository under ``tmp_path`` so the rules are
exercised against exact layouts rather than whatever this checkout contains.
"""

from __future__ import annotations

from pathlib import Path

import pytest

import dev.lint.custom_lint as custom_lint
import dev.lint.lint_omni_agents_architecture as lint


def _write(root: Path, relative: str, text: str) -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


# --- Rule 1: omnigent.factory must not import omnigent.omni_agents -------------


def test_factory_without_omni_agents_imports_is_clean(tmp_path: Path) -> None:
    _write(tmp_path, "omnigent/factory/__init__.py", "")
    _write(
        tmp_path,
        "omnigent/factory/store.py",
        "import omnigent.stores\nfrom omnigent.stores import project_store\n",
    )
    assert lint.factory_imports_omni_agents(tmp_path) == []


def test_missing_factory_package_is_clean(tmp_path: Path) -> None:
    assert lint.factory_imports_omni_agents(tmp_path) == []


@pytest.mark.parametrize(
    "statement",
    [
        "import omnigent.omni_agents",
        "import omnigent.omni_agents.planner as planner",
        "from omnigent.omni_agents import planner",
        "from omnigent.omni_agents.planner import route",
        "from omnigent import omni_agents",
    ],
)
def test_factory_importing_omni_agents_is_flagged(tmp_path: Path, statement: str) -> None:
    _write(tmp_path, "omnigent/factory/__init__.py", "")
    _write(tmp_path, "omnigent/factory/bridge.py", f"{statement}\n")

    violations = lint.factory_imports_omni_agents(tmp_path)

    assert len(violations) == 1
    assert violations[0].startswith("omnigent/factory/bridge.py:1: omni-agents-architecture:")
    assert "must not import omnigent.omni_agents" in violations[0]


def test_function_local_import_is_flagged(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "omnigent/factory/lazy.py",
        "def build():\n    from omnigent.omni_agents.planner import route\n    return route\n",
    )

    violations = lint.factory_imports_omni_agents(tmp_path)

    assert [v.split(":")[1] for v in violations] == ["2"]


def test_relative_import_into_omni_agents_is_flagged(tmp_path: Path) -> None:
    _write(tmp_path, "omnigent/factory/__init__.py", "")
    _write(tmp_path, "omnigent/factory/sub/__init__.py", "")
    _write(tmp_path, "omnigent/factory/sub/bridge.py", "from ...omni_agents import planner\n")

    violations = lint.factory_imports_omni_agents(tmp_path)

    assert len(violations) == 1
    assert "omnigent/factory/sub/bridge.py:1" in violations[0]


def test_relative_import_within_factory_is_clean(tmp_path: Path) -> None:
    _write(tmp_path, "omnigent/factory/__init__.py", "")
    _write(tmp_path, "omnigent/factory/store.py", "from . import seen\nfrom .seen import mark\n")
    assert lint.factory_imports_omni_agents(tmp_path) == []


def test_similarly_named_package_is_not_flagged(tmp_path: Path) -> None:
    # ``omni_agents_legacy`` shares a string prefix but is a different package.
    _write(tmp_path, "omnigent/factory/alias.py", "import omnigent.omni_agents_legacy\n")
    assert lint.factory_imports_omni_agents(tmp_path) == []


def test_omni_agents_importing_factory_is_allowed(tmp_path: Path) -> None:
    # The dependency runs one way: omni_agents may depend on factory.
    _write(tmp_path, "omnigent/omni_agents/__init__.py", "")
    _write(tmp_path, "omnigent/omni_agents/planner.py", "from omnigent.factory import store\n")
    assert lint.factory_imports_omni_agents(tmp_path) == []


def test_unparseable_factory_file_is_reported(tmp_path: Path) -> None:
    _write(tmp_path, "omnigent/factory/broken.py", "def broken(:\n")

    violations = lint.factory_imports_omni_agents(tmp_path)

    assert len(violations) == 1
    assert "cannot parse" in violations[0]


# --- Rule 2: no hardcoded seniority or rank send rules in omni_agents ----------


def test_product_code_without_rank_rules_is_clean(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "omnigent/omni_agents/policy.py",
        "def allowed(recipient, rules):\n    return all(rule(recipient) for rule in rules)\n",
    )
    assert lint.hardcoded_rank_rules(tmp_path) == []


def test_missing_omni_agents_directory_is_clean(tmp_path: Path) -> None:
    assert lint.hardcoded_rank_rules(tmp_path) == []


@pytest.mark.parametrize(
    "line",
    [
        "seniority_rule = {'min_level': 3}",
        "SENIORITY_GATE = True",
        "vp_or_above = True",
        "director_or_above = True",
        "skip_draft_for_peers = True",
        "executive_or_below = True",
        "rank_rule = 1",
        "def check_seniority_rule():\n    return True",
        "class vp_or_above:\n    pass",
        "def route(*, is_vp_or_above=False):\n    return is_vp_or_above",
        "policy.seniority_threshold = 3",
        "async def skip_draft_for_managers(): ...",
    ],
)
def test_rank_rule_identifier_in_python_is_flagged(tmp_path: Path, line: str) -> None:
    _write(tmp_path, "omnigent/omni_agents/routing.py", f"{line}\n")

    violations = lint.hardcoded_rank_rules(tmp_path)

    assert len(violations) >= 1
    assert violations[0].startswith("omnigent/omni_agents/routing.py:")
    assert "omni-agents-architecture: hardcoded rank rule" in violations[0]


@pytest.mark.parametrize(
    "source",
    [
        # Comments and docstrings state the policy; they are prose, not code.
        "# Never hardcode seniority rules; load them from runtime config.\nvalue = 1\n",
        'def load():\n    """Never hardcode seniority rules or vp_or_above gates."""\n',
        "NOTE = 'director_or_above is supplied at runtime'\n",
        "# skip_draft_for_peers belongs in runtime configuration\nvalue = 1\n",
    ],
)
def test_policy_prose_in_comments_and_docstrings_is_not_flagged(
    tmp_path: Path, source: str
) -> None:
    _write(tmp_path, "omnigent/omni_agents/doc.py", source)
    assert lint.hardcoded_rank_rules(tmp_path) == []


def test_markdown_prose_is_not_flagged(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "omnigent/omni_agents/skills/send.md",
        "# Send\n\nNever hardcode seniority_rule or director_or_above here.\n",
    )
    assert lint.hardcoded_rank_rules(tmp_path) == []


def test_identifier_violation_reports_path_and_line(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "omnigent/omni_agents/routing.py",
        "# Never hardcode seniority rules.\n\nvp_or_above = True\nclean = 1\n",
    )

    violations = lint.hardcoded_rank_rules(tmp_path)

    assert [v.split(":")[1] for v in violations] == ["3"]
    assert violations[0].startswith("omnigent/omni_agents/routing.py:3: ")


def test_every_violating_identifier_is_reported(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "omnigent/omni_agents/routing.py",
        "vp_or_above = True\nseniority_rule = 2\nclean = 1\n",
    )
    violations = lint.hardcoded_rank_rules(tmp_path)
    assert [v.split(":")[1] for v in violations] == ["1", "2"]


def test_unparseable_omni_agents_file_is_reported(tmp_path: Path) -> None:
    _write(tmp_path, "omnigent/omni_agents/broken.py", "def broken(:\n")

    violations = lint.hardcoded_rank_rules(tmp_path)

    assert len(violations) == 1
    assert "cannot parse" in violations[0]


def test_non_python_files_are_ignored(tmp_path: Path) -> None:
    _write(tmp_path, "omnigent/omni_agents/notes.txt", "seniority_rule\n")
    assert lint.hardcoded_rank_rules(tmp_path) == []


def test_rank_rules_outside_omni_agents_are_not_this_rules_scope(tmp_path: Path) -> None:
    _write(tmp_path, "omnigent/factory/policy.py", "seniority_rule = 1\n")
    assert lint.hardcoded_rank_rules(tmp_path) == []


def test_pycache_is_skipped(tmp_path: Path) -> None:
    _write(tmp_path, "omnigent/omni_agents/__pycache__/cached.py", "vp_or_above = 1\n")
    assert lint.hardcoded_rank_rules(tmp_path) == []


# --- Rule 3: built-in/MCP tool names must use sys_ instead of omni_ -------------


def test_sys_prefixed_tools_and_table_names_are_clean(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "omnigent/omni_agents/tools.py",
        (
            'LIST_TOOL = "sys_goal_list"\n'
            'TABLE_NAME = "omni_task_lifecycles"\n'
            'CARD_TYPE = "omni_skill_save"\n'
            'def spec():\n    return dict(name="sys_task_create")\n'
        ),
    )
    assert lint.forbidden_omni_tool_names(tmp_path) == []


@pytest.mark.parametrize(
    "source",
    [
        'LIST_TOOL = "omni_goal_list"\n',
        'TOOL_CUSTOM = "omni_custom_action"\n',
        'def spec():\n    return dict(name="omni_custom_tool")\n',
        'def dispatch(name):\n    return name == "omni_skill_write"\n',
    ],
)
def test_omni_prefixed_tool_names_are_flagged(tmp_path: Path, source: str) -> None:
    _write(tmp_path, "omnigent/omni_agents/tools.py", source)

    violations = lint.forbidden_omni_tool_names(tmp_path)

    assert len(violations) == 1
    assert "must use the 'sys_' prefix instead of 'omni_'" in violations[0]


# --- Wiring ---------------------------------------------------------------------


def test_rule_is_registered_with_the_custom_lint_runner() -> None:
    registered = [rule for rule in custom_lint.RULES if rule.name == lint.RULE_NAME]
    assert len(registered) == 1
    assert registered[0].hint == lint.HINT
    assert registered[0].check is lint.check


def test_repository_checkout_is_clean() -> None:
    assert lint.check() == []
