"""Clone a git repository into a new directory on the host."""

from __future__ import annotations

import contextlib
import enum
import logging
import os
import shutil
import subprocess
import uuid
from collections.abc import Callable
from pathlib import Path

from omnigent.host.frames import HostCloneRepositoryFrame, HostCloneRepositoryResultFrame
from omnigent.inner import _proc
from omnigent.onboarding.sandboxes.types import GitCloneOptions

# Bounds one clone; the server waits a margin longer before giving up on the host.
CLONE_TIMEOUT_S = 360.0
_logger = logging.getLogger(__name__)


def clone_repository(frame: HostCloneRepositoryFrame) -> HostCloneRepositoryResultFrame:
    """
    Clone ``frame.url`` into ``frame.path``, which must not exist yet.

    The destination is reserved with an exclusive ``mkdir``, so an existing
    file, directory or symlink is never touched. A failed clone removes only
    the empty directory it reserved; a timed-out clone is left for the user to
    delete. Git output is discarded because credential helpers may print secrets.

    :param frame: The clone request, e.g. ``url="https://git.example.com/team/app.git"``
        and ``path="~/code/app"``.
    :returns: The result frame with the checkout path, or a classified failure.
    """

    def failed(code: str, message: str) -> HostCloneRepositoryResultFrame:
        return HostCloneRepositoryResultFrame(
            request_id=frame.request_id, status="failed", error=message, error_code=code
        )

    try:
        destination = Path(frame.path).expanduser()
    except RuntimeError:  # ``~user`` this host cannot resolve
        destination = Path(frame.path)
    if not destination.is_absolute() or destination.name in ("", ".", ".."):
        return failed("invalid_input", "Choose an absolute or ~/ path for the new checkout")
    if frame.refresh:
        return _refresh(frame, destination, failed)
    try:
        destination.mkdir()
        reserved = destination.stat(follow_symlinks=False)
    except FileExistsError:
        return failed("clone_destination_conflict", f"{destination} already exists")
    except OSError:
        return failed(
            "invalid_input", f"The parent folder of {destination} doesn't exist or isn't writable"
        )

    command = [
        "git",
        "clone",
        *GitCloneOptions(single_branch=False).clone_args(frame.branch),
        "--",
        frame.url,
        str(destination),
    ]
    returncode = _run_git(command, f"clone into {destination}")

    if returncode == 0:
        # The URL may carry a credential in its path, so only the destination is logged.
        _logger.info("Cloned a repository into %s", destination)
        return HostCloneRepositoryResultFrame(
            request_id=frame.request_id, status="ok", path=str(destination)
        )
    if returncode is None:
        # Partial files stay put: deleting them could race a user who has since
        # begun using the directory, so the user removes it before retrying.
        return failed(
            "clone_timeout",
            f"The clone took too long and was stopped. Delete {destination} before retrying",
        )
    # Remove the reserved directory only while it is still the one we created,
    # and rmdir refuses to delete anything the clone left behind.
    with contextlib.suppress(OSError):
        current = destination.stat(follow_symlinks=False)
        if (current.st_dev, current.st_ino) == (reserved.st_dev, reserved.st_ino):
            os.rmdir(destination)
    return failed(
        "clone_failed",
        "Git could not clone the repository. Check the URL, branch and this host's Git access",
    )


def _run_git(command: list[str], what: str) -> int | None:
    """Run *command* with no prompts and its output discarded; its exit code, or ``None``
    when it ran past :data:`CLONE_TIMEOUT_S` and was stopped."""
    # No prompts: an empty GIT_ASKPASS also overrides an inherited SSH_ASKPASS.
    environment = {
        **os.environ,
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_ASKPASS": "",
        "SSH_ASKPASS_REQUIRE": "never",
        "GCM_INTERACTIVE": "never",
    }
    try:
        with subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=environment,
            **_proc.spawn_kwargs(),
        ) as process:
            try:
                return process.wait(timeout=CLONE_TIMEOUT_S)
            except subprocess.TimeoutExpired:
                _proc.kill_tree(process)
                process.wait()
                return None
    except OSError:
        _logger.warning("Could not start git for %s", what, exc_info=True)
        return -1


def _refresh(
    frame: HostCloneRepositoryFrame,
    destination: Path,
    failed: Callable[[str, str], HostCloneRepositoryResultFrame],
) -> HostCloneRepositoryResultFrame:
    """Keep *destination* a current clone of ``frame.url``.

    A clone there whose ``origin`` is that URL is fetched, its files and branches left as
    they are; one of another repo is refused, so a refresh never reaches its remote. A
    folder there is cleared only when it plainly isn't a checkout: it has no ``.git``, or
    git places it inside another checkout. Live worktrees point at this clone's ``.git``,
    so when git can't say what the folder is, the refresh fails and the folder stays.
    With none, the repo is cloned beside it and moved into place only once the clone is
    done, so a stopped clone never leaves a folder that reads as the clone.
    """
    if destination.is_symlink():
        return failed("invalid_input", f"{destination} isn't a clone to refresh")
    if destination.exists():
        state = _checkout_state(destination)
        if state is _CheckoutState.UNKNOWN:
            return failed("fetch_failed", f"Git couldn't read the clone at {destination}")
        if state is _CheckoutState.NOT_A_CHECKOUT:
            if _has_worktrees(destination):
                return failed("invalid_input", f"{destination} has worktrees, so it stays")
            _logger.info("Clearing %s, which isn't a clone", destination)
            if not _clear(destination):
                return failed("clone_failed", f"Couldn't clear {destination} to clone again")
        elif _origin(destination) != frame.url:
            return failed("invalid_input", f"{destination} isn't a clone of that repository")
        else:
            return _fetch(frame, destination, failed)
    return _clone_into_place(frame, destination, failed)


def _git_output(destination: Path, *args: str) -> str | None:
    """Git's output for *args* in *destination*, or ``None`` when it fails."""
    try:
        found = subprocess.run(
            ["git", "-C", str(destination), *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return found.stdout.strip() if found.returncode == 0 else None


class _CheckoutState(enum.Enum):
    CHECKOUT = "checkout"
    NOT_A_CHECKOUT = "not_a_checkout"
    UNKNOWN = "unknown"


def _checkout_state(destination: Path) -> _CheckoutState:
    """What *destination* is, saying ``NOT_A_CHECKOUT`` only when that's certain.

    A git error or timeout gives ``UNKNOWN``, never ``NOT_A_CHECKOUT``: a slow host or a
    passing failure must not read as leave to delete a clone that worktrees depend on.
    """
    if not destination.is_dir():
        return _CheckoutState.NOT_A_CHECKOUT
    if not os.path.lexists(destination / ".git"):
        return _CheckoutState.NOT_A_CHECKOUT
    top = _git_output(destination, "rev-parse", "--show-toplevel")
    if top is None:
        return _CheckoutState.UNKNOWN
    if Path(top).resolve() != destination.resolve():
        return _CheckoutState.NOT_A_CHECKOUT
    if not _git_output(destination, "rev-parse", "--verify", "--quiet", "HEAD"):
        return _CheckoutState.UNKNOWN
    return _CheckoutState.CHECKOUT


def _has_worktrees(destination: Path) -> bool:
    """Whether *destination*'s ``.git`` has worktrees registered, or can't be read to tell."""
    worktrees = destination / ".git" / "worktrees"
    try:
        return worktrees.is_dir() and any(worktrees.iterdir())
    except OSError:
        return True


def _origin(destination: Path) -> str | None:
    return _git_output(destination, "config", "--get", "remote.origin.url")


def _sibling(destination: Path, kind: str) -> Path:
    return destination.with_name(f".{destination.name}.{kind}-{uuid.uuid4().hex[:12]}")


def _clear(destination: Path) -> bool:
    """Move *destination* aside, then delete it; whether it's gone from its place."""
    aside = _sibling(destination, "stale")
    try:
        destination.rename(aside)
    except FileNotFoundError:
        return True
    except OSError:
        _logger.warning("Couldn't move %s aside", destination, exc_info=True)
        return False
    if aside.is_dir() and not aside.is_symlink():
        shutil.rmtree(aside, ignore_errors=True)
    else:
        aside.unlink(missing_ok=True)
    return True


def _fetch(
    frame: HostCloneRepositoryFrame,
    destination: Path,
    failed: Callable[[str, str], HostCloneRepositoryResultFrame],
) -> HostCloneRepositoryResultFrame:
    returncode = _run_git(
        ["git", "-C", str(destination), "fetch", "--prune", "--quiet", "origin"],
        f"fetch in {destination}",
    )
    if returncode == 0:
        return HostCloneRepositoryResultFrame(
            request_id=frame.request_id, status="ok", path=str(destination)
        )
    if returncode is None:
        return failed("fetch_timeout", "The fetch took too long and was stopped")
    return failed("fetch_failed", "Git could not fetch the repository")


def _clone_into_place(
    frame: HostCloneRepositoryFrame,
    destination: Path,
    failed: Callable[[str, str], HostCloneRepositoryResultFrame],
) -> HostCloneRepositoryResultFrame:
    """Clone ``frame.url`` beside *destination*, then move the finished clone there."""
    if not destination.parent.is_dir():
        return failed(
            "invalid_input", f"The parent folder of {destination} doesn't exist or isn't writable"
        )
    staging = _sibling(destination, "partial")
    command = [
        "git",
        "clone",
        *GitCloneOptions(single_branch=False).clone_args(frame.branch),
        "--",
        frame.url,
        str(staging),
    ]
    returncode = _run_git(command, f"clone beside {destination}")
    if returncode != 0:
        # The staging folder is this clone's own, so it goes whatever it holds.
        shutil.rmtree(staging, ignore_errors=True)
        if returncode is None:
            return failed("clone_timeout", "The clone took too long and was stopped")
        return failed(
            "clone_failed",
            "Git could not clone the repository. Check the URL and this host's Git access",
        )
    try:
        staging.rename(destination)
    except OSError:
        # Another clone got there first; use it if it's whole.
        shutil.rmtree(staging, ignore_errors=True)
        if not (
            _checkout_state(destination) is _CheckoutState.CHECKOUT
            and _origin(destination) == frame.url
        ):
            return failed("clone_destination_conflict", f"{destination} already exists")
    _logger.info("Cloned a repository into %s", destination)
    return HostCloneRepositoryResultFrame(
        request_id=frame.request_id, status="ok", path=str(destination)
    )
