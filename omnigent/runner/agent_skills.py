"""Write an Omni Agent's skills as real files into the folders each harness watches.

The server sends a session's agent skills in its init and again, after any create, edit or
delete, through the refresh-only route. Each launch registers the skill folder its harness
watches, e.g. ``<CODEX_HOME>/skills``, and every update rewrites the registered folders.
Claude Code and Codex watch those folders, so a running session sees the change without a
restart; a later launch starts from the latest copy.

Only the skills this module wrote are ever changed or removed. Its manifest, kept beside the
folder, names them, so bundle and host skill links in the same folder are left alone, and an
agent skill whose name is already taken by one of them is skipped.
"""

from __future__ import annotations

import json
import logging
import re
import shutil
import tempfile
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

_logger = logging.getLogger(__name__)

#: The session-owned folder under a bridge dir that holds the skills, for Claude and Pi.
AGENT_SKILLS_DIRNAME = "omni-agent-skills"
#: A skill's folder name, which is also the name the harness shows it under.
_SKILL_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
#: Bounds on one skill, so a bad update can't fill the disk.
MAX_FILES_PER_SKILL = 64
MAX_SKILL_BYTES = 1024 * 1024


@dataclass(frozen=True)
class AgentSkillFiles:
    """One skill as the server sends it: its name and its files by relative path."""

    name: str
    files: Mapping[str, str]


_lock = threading.RLock()
_latest: dict[str, tuple[AgentSkillFiles, ...]] = {}
# Per session, the folder each harness watches, keyed by harness so a switch replaces it.
_targets: dict[str, dict[str, Path]] = {}


def _safe_relpath(path: object) -> str | None:
    if not isinstance(path, str) or not path or "\\" in path or "\x00" in path:
        return None
    parts = PurePosixPath(path).parts
    if not parts or path.startswith("/") or any(part in ("", ".", "..") for part in parts):
        return None
    return "/".join(parts)


def parse_agent_skills(raw: object) -> tuple[AgentSkillFiles, ...] | None:
    """Read the wire form, ``[{"name": ..., "files": {path: text}}]``; ``None`` if not a list.

    A skill with a bad name, an unsafe path, no ``SKILL.md`` or past the size bounds is
    dropped and logged, so one bad skill can't keep the others from the session.
    """
    if not isinstance(raw, list):
        return None
    skills: dict[str, AgentSkillFiles] = {}
    for entry in raw:
        name = entry.get("name") if isinstance(entry, dict) else None
        files = entry.get("files") if isinstance(entry, dict) else None
        if not isinstance(name, str) or not _SKILL_NAME.match(name) or not isinstance(files, dict):
            _logger.warning("Dropping a malformed agent skill: %r", name)
            continue
        clean: dict[str, str] = {}
        for path, text in files.items():
            rel = _safe_relpath(path)
            if rel is None or not isinstance(text, str):
                clean = {}
                break
            clean[rel] = text
        try:
            size = sum(len(text.encode("utf-8")) for text in clean.values())
        except UnicodeEncodeError:  # e.g. a lone surrogate, which no file can hold
            clean = {}
            size = 0
        if "SKILL.md" not in clean or len(clean) > MAX_FILES_PER_SKILL or size > MAX_SKILL_BYTES:
            _logger.warning("Dropping agent skill %s: unsafe, too large or no SKILL.md", name)
            continue
        skills[name] = AgentSkillFiles(name=name, files=clean)
    return tuple(skills[name] for name in sorted(skills))


def _manifest(root: Path) -> Path:
    return root.parent / f".{root.name}.omnigent-agent-skills.json"


def _read_manifest(root: Path) -> set[str]:
    try:
        names = json.loads(_manifest(root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    return {name for name in names if isinstance(name, str) and _SKILL_NAME.match(name)}


def _write_manifest(root: Path, names: set[str]) -> None:
    path = _manifest(root)
    staged = path.with_name(path.name + ".tmp")
    staged.write_text(json.dumps(sorted(names)), encoding="utf-8")
    staged.replace(path)


def _remove(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink(missing_ok=True)
    elif path.exists():
        shutil.rmtree(path, ignore_errors=True)


def write_agent_skills(root: Path, skills: tuple[AgentSkillFiles, ...]) -> set[str]:
    """Make *root* hold exactly *skills* among the entries this module manages.

    Each skill is staged beside *root* and renamed into place, so a watcher never reads a
    half-written skill. Returns the names now managed in *root*.
    """
    root.mkdir(parents=True, exist_ok=True)
    managed = _read_manifest(root)
    wanted = {skill.name for skill in skills}
    for name in managed - wanted:
        _remove(root / name)
    # Kept current after every swap, so a crash mid-update never strands a skill as foreign.
    written = {name for name in managed & wanted if (root / name).exists()}
    _write_manifest(root, written)
    for skill in skills:
        destination = root / skill.name
        if skill.name not in managed and (destination.exists() or destination.is_symlink()):
            _logger.warning("Skipping agent skill %s: %s already has one", skill.name, root)
            continue
        staging = Path(tempfile.mkdtemp(prefix=f".{skill.name}.", dir=root.parent))
        retired = root.parent / f"{staging.name}.old"
        try:
            for rel, text in skill.files.items():
                target = staging / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(text, encoding="utf-8")
            if destination.exists() or destination.is_symlink():
                destination.rename(retired)
            staging.rename(destination)
        except OSError:
            _logger.warning(
                "Could not write agent skill %s into %s", skill.name, root, exc_info=True
            )
            # Put the previous copy back, so the session keeps the skill it had.
            if retired.exists() and not destination.exists():
                try:
                    retired.rename(destination)
                except OSError:
                    _logger.warning("Lost agent skill %s in %s", skill.name, root, exc_info=True)
            _remove(staging)
        _remove(retired)
        if destination.exists():
            written.add(skill.name)
        else:
            written.discard(skill.name)
        _write_manifest(root, written)
    _write_manifest(root, written)
    return written


def _sync(session_id: str) -> None:
    skills = _latest.get(session_id, ())
    for root in tuple(_targets.get(session_id, {}).values()):
        try:
            write_agent_skills(root, skills)
        except OSError:
            _logger.warning(
                "Could not update agent skills in %s for %s", root, session_id, exc_info=True
            )


def remember_agent_skills(session_id: str, raw: object) -> None:
    """Save the session's agent skills and rewrite every folder registered for it.

    ``None`` (an init without the field) keeps what the runner has.
    """
    skills = parse_agent_skills(raw)
    if skills is None:
        return
    with _lock:
        _latest[session_id] = skills
        _sync(session_id)


def latest_agent_skills(session_id: str) -> tuple[AgentSkillFiles, ...]:
    """The session's saved agent skills, empty when the server sent none."""
    with _lock:
        return _latest.get(session_id, ())


def has_agent_skills(session_id: str) -> bool:
    """Whether the server sent this session agent skills at all, even an empty list."""
    with _lock:
        return session_id in _latest


def register_agent_skill_dir(session_id: str, harness: str, root: Path) -> None:
    """Point *harness*'s skill folder for the session at *root* and write it now.

    Re-registering the same harness replaces its folder; the old one stops being updated.
    """
    with _lock:
        _targets.setdefault(session_id, {})[harness] = root
        try:
            write_agent_skills(root, _latest.get(session_id, ()))
        except OSError:
            _logger.warning(
                "Could not write agent skills into %s for %s", root, session_id, exc_info=True
            )


def forget_agent_skills(session_id: str) -> None:
    """Drop the session's saved skills and folders; the files stay until the folder goes."""
    with _lock:
        _latest.pop(session_id, None)
        _targets.pop(session_id, None)
