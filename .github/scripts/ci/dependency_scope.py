#!/usr/bin/env python3
"""Select consumers of isolated dependency files; everything else runs full CI."""

from __future__ import annotations

import json
import os
import re
import subprocess
import tomllib
from pathlib import Path

DEPENDENCY_SCOPES = {
    "dev/omnidev/Cargo.lock": "omnidev",
    "dev/omnidev/Cargo.toml": "omnidev",
    "tests/codex_parity/sidecar/Cargo.lock": "sidecar",
    "tests/codex_parity/sidecar/Cargo.toml": "sidecar",
    ".pre-commit-config.yaml": "hooks",
    "uv.lock": "python",
    "pyproject.toml": "python",
    ".github/triage_v2/pyproject.toml": "python",
    "sdks/python-client/pyproject.toml": "python",
    "sdks/ui/pyproject.toml": "python",
    "integrations/slack/pyproject.toml": "python",
    "pnpm-lock.yaml": "javascript",
    "pnpm-workspace.yaml": "javascript",
    "package.json": "javascript",
    "web/package.json": "javascript",
    "web/electron/package.json": "javascript",
    "editors/vscode/package.json": "javascript",
    "deploy/cloudflare/package.json": "javascript",
    "sdks/web-extension/package.json": "javascript",
    "examples/extensions/hello-page/web/package.json": "javascript",
    ".github/ci-deps/package.json": "javascript",
    "web/ios/Gemfile": "ios",
    "web/ios/Gemfile.lock": "ios",
    "web/android/gradle/libs.versions.toml": "android",
    "web/android/gradle/wrapper/gradle-wrapper.properties": "android",
    "web/android/gradle/wrapper/gradle-wrapper.jar": "android",
    "web/android/gradlew": "android",
    "web/android/gradlew.bat": "android",
    "web/android/build.gradle.kts": "android",
    "web/android/app/build.gradle.kts": "android",
    "deploy/docker/Dockerfile": "docker",
    "deploy/docker/Dockerfile.ubi": "docker",
    "deploy/docker/Dockerfile.prebuilt": "docker",
    "deploy/cloudflare/Dockerfile": "docker",
    "deploy/hf-spaces/Dockerfile": "docker",
}
# Tests of CI, release and dev tooling run only when a change can affect them.
# Manifests match by file name, so an added or removed one still runs the tests
# that check every manifest is configured for Dependabot and CI.
TOOLING_GROUP = "ci-tooling"
TOOLING_PREFIXES = (".github/", "scripts/", "dev/", "tests/scripts/")
TOOLING_FILES = {"tests/conftest.py"}
TOOLING_FILE_NAMES = {Path(path).name for path in DEPENDENCY_SCOPES}
# Dialect lanes rerun tests/stores and tests/db. Match store implementations
# (including ones outside omnigent/stores), migrations, models, those tests,
# and the CI that runs the lanes.
DATABASE_PREFIXES = (
    "omnigent/stores/",
    "omnigent/db/",
    "omnigent/connections/",
    "tests/stores/",
    "tests/db/",
    "deploy/cockroachdb/",
    # Native drivers install through this action. SQLite does not.
    ".github/actions/setup-uv/",
)
DATABASE_FILES = {
    # The PostgreSQL lane also runs this cross-process database smoke test.
    "tests/server/test_plane_processes.py",
    # The PostgreSQL lane also runs these ticket journeys and their query budgets.
    "tests/factory/test_ticket_journeys.py",
    # The PostgreSQL lane also runs the forwarded-input claim rows and their PostgreSQL race.
    "tests/server/test_forwarded_turn_caps.py",
    "omnigent/server/accounts_store.py",
    "omnigent/server/device_grant_store.py",
    # tests/stores calls these writers directly.
    "omnigent/factory/file_folders.py",
    "omnigent/factory/file_lifecycle.py",
    "tests/_helpers/factory_files.py",
    "omnigent/server/host_session_recovery.py",
    "omnigent/server/journal_markers.py",
    "omnigent/server/routes/_sessions/helpers.py",
    "omnigent/server/session_families.py",
    "omnigent/server/session_live_state.py",
    # UUID bytes are bound into binary columns; the anchor cap sizes MySQL VARBINARY.
    "omnigent/util/uuid.py",
    "omnigent/entities/comment.py",
    "tests/conftest.py",
    ".python-version",
    "uv.lock",
    "pyproject.toml",
    ".github/workflows/ci.yml",
    ".github/scripts/ci/dependency_scope.py",
    ".github/scripts/ci/require_results.py",
    ".github/actions/dependency-ci-scope/action.yml",
}

# The beta store's tests run only in the PostgreSQL and MySQL jobs.
BETA_DATABASE_PREFIXES = ("omnigent/factory/beta/", "tests/factory/test_beta_")
BETA_DATABASE_FILES = {
    "tests/factory/conftest.py",
    "tests/factory/_beta_helpers.py",
    "tests/factory/test_mysql_index_hints.py",
}

V2_BASE_REF = "omni-agents-v2"
V2_FORK_REPOSITORY = "dbczumar/omnigent"
V2_DOCS_PREFIXES = ("docs/", "designs/")
V2_DOCS_FILES = {"CHANGELOG.md", "README.md"}
V2_DOCS_SUFFIXES = (".md", ".png", ".jpg", ".jpeg", ".svg", ".gif", ".webp")
V2_WEB_SRC_SUFFIXES = (".ts", ".tsx", ".css", ".svg", ".png")

# Affected pytest groups per path bucket on dbczumar/omnigent omni-agents-v2 PRs.
# Each bucket includes its own tests plus direct-importer suites; post-merge push,
# scheduled, manual, upstream, and main/release PRs always run full CI.
V2_FORK_BUCKET_GROUPS: dict[str, set[str]] = {
    "omni_agents": {
        "misc",
        "server-rest",
        "server-rest-core",
        "server-integration-core",
        "server-approvals",
    },
    "slack": {"slack", "misc"},
    "scripts_tests": {TOOLING_GROUP},
    "lint": {TOOLING_GROUP, "misc", "misc-core"},
    "server": {
        "server-rest",
        "server-rest-core",
        "server-integration-core",
        "server-integration",
        "server-approvals",
        "stores",
        "stores-core",
        "runner-app",
        "runtime-core",
        "harnesses",
        "inner-rest",
        "integration-mock",
        "misc",
        "misc-core",
    },
    "factory": {
        "misc",
        "misc-core",
        "server-rest",
        "server-rest-core",
        "server-integration-core",
        "server-approvals",
        "stores",
        "stores-core",
        "runner-app",
    },
    "stores_db": {
        "stores-core",
        "stores",
        "db",
        "server-rest",
        "server-rest-core",
        "server-integration",
        "server-integration-core",
        "runtime-core",
        "runner-app",
        "misc",
        "misc-core",
    },
    "runtime": {
        "runtime-core",
        "runtime-harnesses",
        "runtime-policies",
        "server-approvals",
        "server-rest",
        "server-rest-core",
        "server-integration",
        "server-integration-core",
        "runner-app",
        "inner-rest",
        "harnesses",
    },
    "harnesses": {
        "harnesses",
        "runtime-harnesses",
        "runner-app",
        "server-integration-core",
        "misc",
    },
    "tools": {
        "tools",
        "runtime-core",
        "runner-app",
        "inner-rest",
        "spec-llms",
        "server-rest",
        "server-rest-core",
        "server-integration",
    },
    "inner": {
        "inner-rest",
        "runner-app",
        "harnesses",
        "runtime-core",
        "server-integration-core",
        "misc",
    },
    "runner": {
        "runner-app",
        "inner-rest",
        "harnesses",
        "server-rest",
        "server-rest-core",
        "server-integration-core",
    },
    "host": {
        "misc",
        "misc-core",
        "runner-app",
        "inner-rest",
        "server-rest",
        "server-rest-core",
        "server-integration-core",
    },
    "entities_spec": {
        "spec-llms",
        "stores-core",
        "server-rest",
        "server-rest-core",
        "server-integration-core",
        "runtime-core",
        "runner-app",
        "inner-rest",
        "tools",
        "harnesses",
        "misc",
        "misc-core",
    },
    "core_misc": {
        "misc",
        "misc-core",
        "server-rest",
        "server-rest-core",
        "server-integration-core",
        "runner-app",
        "harnesses",
        "inner-rest",
        "stores",
    },
    "e2e_tests": {"misc-core"},
    "web_e2e_ui": {"misc"},
    "web_shared": {"misc", "misc-core", "server-rest", "server-rest-core"},
    "integration_tests": {"integration-mock"},
}


def pin_only(before: str, after: str, pattern: str) -> bool:
    """Require unchanged surrounding instructions and at least one changed pin."""
    normalized = [
        re.sub(pattern, r"\1<PIN>", text, flags=re.MULTILINE) for text in (before, after)
    ]
    return before != after and normalized[0] == normalized[1]


def workspace_pins_only(before: str, after: str) -> bool:
    normalized = []
    for text in (before, after):
        section = ""
        lines = []
        for line in text.splitlines():
            if line and not line[0].isspace() and not line.startswith("#"):
                section = line.split(":", 1)[0]
            if section in {"catalog", "catalogs", "overrides"}:
                line = re.sub(r"^([ \t]+[^:\n]+:[ \t]*)[\"']?[~^]?[0-9].*$", r"\1<PIN>", line)
            lines.append(line)
        normalized.append(lines)
    return before != after and normalized[0] == normalized[1]


def manifest_only(path: str, before: str, after: str) -> bool:
    """Manifest scripts, sources, entry points and build configuration keep full CI."""
    if path.endswith("package.json"):
        values = [json.loads(text) for text in (before, after)]
        sections = ("dependencies", "devDependencies", "optionalDependencies", "peerDependencies")
        for value in values:
            for section in sections:
                if section in value:
                    value[section] = sorted(value[section])
    elif path.endswith("pyproject.toml"):
        values = [tomllib.loads(text) for text in (before, after)]
        for value in values:
            project = value.get("project", {})
            project.pop("dependencies", None)
            project.pop("optional-dependencies", None)
            value.pop("dependency-groups", None)
    elif path.endswith("Cargo.toml"):
        values = [tomllib.loads(text) for text in (before, after)]
        for value in values:
            for section in ("dependencies", "dev-dependencies", "build-dependencies"):
                for name, dependency in value.get(section, {}).items():
                    if isinstance(dependency, str):
                        value[section][name] = "<VERSION>"
                    elif isinstance(dependency, dict):
                        dependency.pop("version", None)
                        dependency.pop("rev", None)
                        dependency.pop("tag", None)
    else:
        return False
    return values[0] == values[1]


def file_scope(path: str, read=None) -> str:
    if (
        path.startswith((".github/workflows/", ".github/actions/"))
        and path.endswith((".yml", ".yaml"))
        and path != ".pre-commit-config.yaml"
    ):
        if read and pin_only(
            *read(path), r"^(\s*-?\s*uses:\s*[\w.-]+/[\w./-]+@)[\w./-]+(?:[ \t]+#.*)?$"
        ):
            return "actions"
        return "full"
    scope = DEPENDENCY_SCOPES.get(path, "full")
    if path == "pnpm-workspace.yaml":
        return scope if read and workspace_pins_only(*read(path)) else "full"
    if path.endswith(("package.json", "pyproject.toml", "Cargo.toml")):
        return scope if read and manifest_only(path, *read(path)) else "full"
    if path == ".pre-commit-config.yaml":
        return (
            scope
            if read and pin_only(*read(path), r"^(\s*-?\s*rev:\s*)\S+(?:[ \t]+#.*)?$")
            else "full"
        )
    if Path(path).name.startswith("Dockerfile"):
        pattern = r"^((?:FROM(?:\s+--platform=\S+)?\s+|ARG\s+\w*(?:VERSION|IMAGE)\w*=)).+$"
        return scope if read and pin_only(*read(path), pattern) else "full"
    return scope


def touches_database(paths: set[str]) -> bool:
    return any(path.startswith(DATABASE_PREFIXES) or path in DATABASE_FILES for path in paths)


def touches_beta_database(paths: set[str]) -> bool:
    return any(
        path.startswith(BETA_DATABASE_PREFIXES) or path in BETA_DATABASE_FILES for path in paths
    )


def touches_tooling(paths: set[str]) -> bool:
    return any(
        path.startswith(TOOLING_PREFIXES)
        or path in TOOLING_FILES
        or Path(path).name in TOOLING_FILE_NAMES
        or Path(path).name.startswith("Dockerfile")
        for path in paths
    )


def python_matrix(
    backend: bool,
    *,
    tooling: bool = True,
    selected_groups: set[str] | None = None,
) -> str:
    groups = json.loads(Path(__file__).with_name("python-matrix.json").read_text())
    if selected_groups is not None:
        known_groups = {group["group"] for group in groups}
        unknown_groups = selected_groups - known_groups
        if unknown_groups:
            raise ValueError(f"Unknown python-matrix groups: {sorted(unknown_groups)}")
        groups = [group for group in groups if group["group"] in selected_groups]
    elif not tooling:
        groups = [group for group in groups if group["group"] != TOOLING_GROUP]
    return json.dumps({"include": expand_shards(groups) if backend else []}, separators=(",", ":"))


def _v2_leaf_bucket(path: str) -> str | None:
    """Return the leaf bucket for ``path`` on omni-agents-v2 PRs, or ``None`` for full fallback."""
    if path in DEPENDENCY_SCOPES or Path(path).name.startswith("Dockerfile"):
        return None
    if path.startswith(("omnigent/omni_agents/", "tests/omni_agents/")):
        return "omni_agents"
    if path.startswith("integrations/slack/"):
        return "slack"
    if path.startswith("web/src/") and path.lower().endswith(V2_WEB_SRC_SUFFIXES):
        return "web"
    if path.startswith(("tests/e2e_ui/", "tests/browser_ui/")) and Path(path).name.startswith(
        "test_"
    ):
        return "web"
    if path in V2_DOCS_FILES or (
        path.startswith(V2_DOCS_PREFIXES) and path.lower().endswith(V2_DOCS_SUFFIXES)
    ):
        return "docs"
    if path.startswith("tests/scripts/"):
        return "scripts_tests"
    if path.startswith("dev/lint/"):
        return "lint"
    return None


def _v2_fork_affected_bucket(path: str) -> str | None:
    """Return the affected-lane bucket for ``path`` on dbczumar/omnigent v2 PRs, or ``None``."""
    if (
        path in DEPENDENCY_SCOPES
        or Path(path).name.startswith("Dockerfile")
        or path.startswith(
            (
                ".github/",
                "deploy/",
                "dev/omnidev/",
                "tests/codex_parity/",
                "web/ios/",
                "web/android/",
                "web/electron/",
            )
        )
        or path.endswith(
            (
                "package.json",
                "pyproject.toml",
                "Cargo.toml",
                "Cargo.lock",
                "uv.lock",
                "pnpm-lock.yaml",
                "pnpm-workspace.yaml",
            )
        )
    ):
        return None
    leaf = _v2_leaf_bucket(path)
    if leaf is not None:
        return leaf
    if path.startswith(
        ("omnigent/server/", "omnigent/onboarding/", "tests/server/", "tests/onboarding/")
    ):
        return "server"
    if path.startswith(("omnigent/factory/", "tests/factory/")):
        return "factory"
    if path.startswith(
        ("omnigent/stores/", "omnigent/db/", "omnigent/connections/", "tests/stores/", "tests/db/")
    ):
        return "stores_db"
    if path.startswith(("omnigent/runtime/", "tests/runtime/")):
        return "runtime"
    if path.startswith(("omnigent/harnesses/", "tests/harnesses/")):
        return "harnesses"
    if path.startswith(("omnigent/tools/", "tests/tools/")) or path == "tests/test_errors.py":
        return "tools"
    if path.startswith(("omnigent/inner/", "tests/inner/")):
        return "inner"
    if path.startswith(("omnigent/runner/", "tests/runner/")):
        return "runner"
    if path.startswith(("omnigent/host/", "tests/host/")):
        return "host"
    if path.startswith(
        (
            "omnigent/entities/",
            "omnigent/spec/",
            "omnigent/llms/",
            "tests/spec/",
            "tests/llms/",
        )
    ):
        return "entities_spec"
    if path.startswith(
        (
            "omnigent/spaces/",
            "tests/spaces/",
            "omnigent/planes/",
            "tests/planes/",
            "tests/cli/",
            "omnigent/util/",
            "tests/util/",
        )
    ):
        return "core_misc"
    if path.startswith("tests/e2e/") and Path(path).name.startswith("test_"):
        return "e2e_tests"
    if path.startswith(("tests/e2e_ui/", "tests/browser_ui/")):
        return "web_e2e_ui"
    if path.startswith("web/src/"):
        return "web_shared"
    if path.startswith("tests/integration/"):
        return "integration_tests"
    return None


def _v2_fork_affected_scope(paths: set[str]) -> dict[str, str] | None:
    """Build affected-lane CI selection for dbczumar/omnigent omni-agents-v2 PRs.

    Fork PRs run affected Python/server/web/DB lanes while skipping untouched
    Windows, iOS, Rust (omnidev/sidecar), Docker, and unrelated E2E/integration
    shards; post-merge push and nightly runs on omni-agents-v2 remain full CI.
    """
    buckets = {_v2_fork_affected_bucket(path) for path in paths}
    if None in buckets:
        return None
    selected_groups: set[str] = set()
    for bucket in buckets:
        selected_groups.update(V2_FORK_BUCKET_GROUPS.get(bucket, set()))
    if touches_tooling(paths):
        selected_groups.add(TOOLING_GROUP)
    backend = bool(selected_groups)
    web = bool(buckets & {"web", "web_e2e_ui", "web_shared"})
    e2e = bool(buckets & {"slack", "lint", "e2e_tests"})
    integration = "integration_tests" in buckets
    return {
        "dependency": "false",
        "backend": str(backend).lower(),
        "python_matrix": python_matrix(backend, selected_groups=selected_groups),
        "database": str(touches_database(paths)).lower(),
        "beta_database": str(touches_beta_database(paths)).lower(),
        "integration": str(integration).lower(),
        "e2e": str(e2e).lower(),
        "windows": "false",
        "ios": "false",
        "web": str(web).lower(),
        "docker": "false",
        "omnidev": "false",
        "sidecar": "false",
        "ui": "full" if web else "none",
        "reason": f"omni-agents-v2 fork affected scope: {', '.join(sorted(buckets))}",
    }


def expand_shards(groups: list[dict]) -> list[dict]:
    """Split each group with `shards: N` into N hash-partitioned matrix rows."""
    rows = []
    for group in groups:
        shards = group.get("shards")
        if not shards:
            rows.append(group)
            continue
        base = {key: value for key, value in group.items() if key != "shards"}
        for shard_id in range(shards):
            rows.append(
                base
                | {
                    "shard_id": shard_id,
                    "num_shards": shards,
                    "shard_suffix": f"-{shard_id + 1}of{shards}",
                }
            )
    return rows


def select_scope(
    files: list[dict],
    *,
    read=None,
    reason: str = "",
    base_ref: str = "",
    repository: str = "",
) -> dict[str, str]:
    """Bundles retain the union of consumers; unknown or non-modified files expand it."""
    scopes = {file_scope(file["filename"], read) for file in files}
    paths = {file["filename"] for file in files}
    full = bool(reason) or not files or "full" in scopes
    full |= any(file["status"] != "modified" for file in files)
    if (
        base_ref == V2_BASE_REF
        and files
        and not reason
        and all(file["status"] in {"A", "added", "modified"} for file in files)
    ):
        if repository == V2_FORK_REPOSITORY:
            fork_selection = _v2_fork_affected_scope(paths)
            if fork_selection is not None:
                return fork_selection
        leaf_buckets = {_v2_leaf_bucket(path) for path in paths}
        if None not in leaf_buckets:
            selected_groups: set[str] = set()
            if "omni_agents" in leaf_buckets:
                # server/app.py mounts omni_agents routes and starts its reconciler,
                # so run route/plane/OpenAPI/approval/integration-core lanes on PRs;
                # post-merge push runs full CI.
                selected_groups.update(
                    {
                        "misc",
                        "server-rest",
                        "server-rest-core",
                        "server-integration-core",
                        "server-approvals",
                    }
                )
            if "slack" in leaf_buckets:
                selected_groups.update({"slack", "misc"})
            if "scripts_tests" in leaf_buckets:
                selected_groups.add(TOOLING_GROUP)
            if "lint" in leaf_buckets:
                selected_groups.update({TOOLING_GROUP, "misc", "misc-core"})
            backend = bool(selected_groups)
            web = "web" in leaf_buckets
            e2e = "slack" in leaf_buckets or "lint" in leaf_buckets
            return {
                "dependency": "false",
                "backend": str(backend).lower(),
                "python_matrix": python_matrix(backend, selected_groups=selected_groups),
                "database": "false",
                "beta_database": "false",
                "integration": "false",
                "e2e": str(e2e).lower(),
                "windows": "false",
                "ios": "false",
                "web": str(web).lower(),
                "docker": str(web).lower(),
                "omnidev": "false",
                "sidecar": "false",
                "ui": "full" if web else "none",
                "reason": f"omni-agents-v2 leaf scope: {', '.join(sorted(leaf_buckets))}",
            }
    backend = full or bool(scopes & {"python", "actions"})
    ui = (
        "full"
        if full or scopes & {"python", "javascript", "actions"}
        else "sidecar"
        if "sidecar" in scopes
        else "none"
    )
    return {
        "dependency": str(not full).lower(),
        "backend": str(backend).lower(),
        # No file list means a push, scheduled, manual or unscoped run: test everything.
        "python_matrix": python_matrix(
            backend, tooling=bool(reason) or not files or touches_tooling(paths)
        ),
        # Unscoped runs always run the dialect lanes. A PR runs them only when a
        # changed path can affect tests/stores or tests/db on another backend.
        "database": str(bool(reason) or not files or touches_database(paths)).lower(),
        "beta_database": str(bool(reason) or not files or touches_beta_database(paths)).lower(),
        "integration": str(backend).lower(),
        "e2e": str(backend or "javascript" in scopes).lower(),
        "windows": str(backend).lower(),
        "ios": str(
            full
            or "ios" in scopes
            or any(file["filename"] == ".github/workflows/web-tests.yml" for file in files)
        ).lower(),
        "web": str(full or bool(scopes & {"javascript", "actions"})).lower(),
        "docker": str(
            full
            or bool(scopes & {"python", "javascript", "docker", "actions"})
            or any(path.endswith("pyproject.toml") for path in paths)
        ).lower(),
        "omnidev": str(full or bool(scopes & {"omnidev", "actions"})).lower(),
        "sidecar": str(full or bool(scopes & {"sidecar", "actions"})).lower(),
        "ui": ui,
        "reason": reason
        or f"Dependency scopes: {', '.join(sorted(scopes)) if not full else 'full'}",
    }


def git(*args: str) -> str:
    return subprocess.check_output(["git", *args], text=True, timeout=30).strip("\n")


def pr_files(event: dict, revision: str) -> list[dict]:
    """Diff the exact tested merge against its base, without a moving API inventory."""
    parents = git("rev-list", "--parents", "-n", "1", "HEAD").split()
    if (
        len(parents) != 3
        or parents[0] != revision
        or parents[2] != event["pull_request"]["head"]["sha"]
    ):
        raise ValueError("Checkout is not the event's PR merge revision")
    changes = git("diff", "--no-renames", "--name-status", "-z", parents[1], parents[0])
    fields = changes.rstrip("\0").split("\0") if changes else []
    return [
        {"filename": name, "status": "modified" if status == "M" else status}
        for status, name in zip(fields[::2], fields[1::2], strict=True)
    ]


def main() -> None:
    if os.environ.get("GITHUB_EVENT_NAME") != "pull_request":
        selection = select_scope([], reason="Push, scheduled and manual runs use full CI")
    else:
        try:
            event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
            files = pr_files(event, os.environ["GITHUB_SHA"])
            selection = select_scope(
                files,
                read=lambda path: (git("show", f"HEAD^1:{path}"), git("show", f"HEAD:{path}")),
                base_ref=os.environ.get("GITHUB_BASE_REF", ""),
                repository=os.environ.get("GITHUB_REPOSITORY", ""),
            )
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
            print(f"Cannot determine dependency scope ({type(exc).__name__}); running full CI")
            selection = select_scope([], reason="Scope unavailable; running full CI")
    with Path(os.environ["GITHUB_OUTPUT"]).open("a") as output:
        for key, value in selection.items():
            output.write(f"{key}={value}\n")
    print(json.dumps(selection, indent=2))
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(summary).open("a") as output:
            output.write("### Dependency CI selection\n\n```json\n")
            output.write(json.dumps(selection, indent=2) + "\n```\n")


if __name__ == "__main__":
    main()
