"""Layered session launch defaults: deployment, then project or agent, then the session.

A later layer's set value wins. Model and effort only make sense for the harness
they were chosen for, so when a later layer switches harness, the earlier layers'
model and effort are dropped unless that layer names its own.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, fields, replace
from typing import Any

from omnigent.harness_aliases import canonicalize_harness

# Mapping keys that name a field under another spelling (the project-config vocabulary).
_KEY_ALIASES = {
    "effort": "reasoning_effort",
    "model_override": "model",
    "harness_override": "harness",
}


@dataclass(frozen=True)
class LaunchDefaults:
    """One layer of launch settings; ``None`` leaves the field to earlier layers."""

    harness: str | None = None
    model: str | None = None
    reasoning_effort: str | None = None
    permission_mode: str | None = None
    host_id: str | None = None
    workspace: str | None = None
    use_worktree: bool = False
    base_branch: str | None = None


_FIELD_NAMES = frozenset(field.name for field in fields(LaunchDefaults))


def _set_values(layer: LaunchDefaults | Mapping[str, Any]) -> dict[str, Any]:
    """The fields *layer* sets. A dataclass layer sets ``use_worktree`` only when true."""
    if isinstance(layer, LaunchDefaults):
        own = {name: getattr(layer, name) for name in _FIELD_NAMES}
        if not layer.use_worktree:
            own.pop("use_worktree")
        return {name: value for name, value in own.items() if value is not None}
    values: dict[str, Any] = {}
    for key, value in layer.items():
        name = _KEY_ALIASES.get(key, key)
        if name not in _FIELD_NAMES or value is None:
            continue
        if name == "use_worktree":
            value = bool(value)
        elif not isinstance(value, str):
            raise TypeError(f"launch default {key!r} must be a string, not {type(value).__name__}")
        values[name] = value
    return values


def _same_harness(left: str | None, right: str | None) -> bool:
    return (canonicalize_harness(left) or left) == (canonicalize_harness(right) or right)


def resolve_launch_defaults(
    *layers: LaunchDefaults | Mapping[str, Any] | None,
) -> LaunchDefaults:
    """Merge *layers*, earliest first, into one set of launch defaults.

    ``None`` layers are skipped. A mapping may use the project-config spellings
    (``effort``, ``model_override``, ``harness_override``); unknown keys are ignored.
    """
    merged = LaunchDefaults()
    for layer in layers:
        if layer is None:
            continue
        values = _set_values(layer)
        harness = values.get("harness")
        if (
            harness is not None
            and merged.harness is not None
            and not _same_harness(harness, merged.harness)
        ):
            merged = replace(merged, model=None, reasoning_effort=None)
        merged = replace(merged, **values)
    return merged
