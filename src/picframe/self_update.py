"""
Self-update: install a newer build of this fork from GitHub at the press of a
button on the Settings page.

Two halves:

* ``SelfUpdateService`` runs inside picframe. It reports the installed and the
  latest commit of the update branch, and starts an update job.
* ``UpdateJob`` is that job. It runs as its own transient systemd unit
  (``systemd-run``), outside ``picframe.service``, because restarting picframe
  kills every process in the service's cgroup, and the job must outlive that
  restart to check the result and roll back if needed.

The job:

1. resolves the branch to a commit with ``git ls-remote`` and stops if that
   commit is already installed;
2. copies the installed package, its ``dist-info`` and the served web UI to a
   backup folder;
3. installs the commit with pip (only the picframe package is reinstalled; a
   new dependency is installed only if ``pip check`` reports one missing);
4. checks the new package still ships this updater, so an update can never
   leave the frame unable to update again, then replaces the served web UI
   with the one from the new package;
5. restarts picframe and waits for ``/health`` to report the new commit;
6. on any failure in 3-5, puts the backup back and restarts picframe again.

Progress is written to ``status.json`` and a log to ``update.log`` in the
state folder, which the Settings page reads.

This module must only import the standard library at module level: once pip
has replaced the installed package, importing more picframe code from the job
could load a mix of old and new files.
"""

from __future__ import annotations

import argparse
import grp
import json
import logging
import os
import pwd
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

DEFAULT_REPO_URL = "https://github.com/BGnoinski/picframe.git"
DEFAULT_BRANCH = "frame/stable"
UPDATE_UNIT_NAME = "picframe-update"
PICFRAME_SERVICE = "picframe.service"
PACKAGE_NAME = "picframe"
STATUS_FILE = "status.json"
LOG_FILE = "update.log"
BACKUP_DIR = "backup"
# The served copy of the built-in overlay plugins, next to the web UI.
PLUGIN_DIR_NAME = "overlay-plugins"

LS_REMOTE_TIMEOUT = 30
PIP_TIMEOUT = 1800
RESTART_TIMEOUT = 120
HEALTH_WAIT_SECONDS = 180
HEALTH_POLL_SECONDS = 3
# A job that recorded a running state this recently is not declared dead just
# because systemd does not list its unit yet (or any more).
STALE_JOB_SECONDS = 30

# Job states. The Settings page treats the first group as "in progress".
STATE_STARTING = "starting"
STATE_CHECKING = "checking"
STATE_BACKING_UP = "backing_up"
STATE_INSTALLING = "installing"
STATE_RESTARTING = "restarting"
STATE_VERIFYING = "verifying"
STATE_ROLLING_BACK = "rolling_back"
STATE_DONE = "done"
STATE_UP_TO_DATE = "up_to_date"
STATE_ROLLED_BACK = "rolled_back"
STATE_FAILED = "failed"
RUNNING_STATES = frozenset(
    {
        STATE_STARTING,
        STATE_CHECKING,
        STATE_BACKING_UP,
        STATE_INSTALLING,
        STATE_RESTARTING,
        STATE_VERIFYING,
        STATE_ROLLING_BACK,
    }
)

# A runner takes a command and a timeout and returns (exit code, output).
Runner = Callable[[Sequence[str], float], tuple[int, str]]


class UpdateError(Exception):
    """An update could not be started or a job step failed."""


class UpdateAlreadyRunning(UpdateError):
    """Another update job is still running."""


class InvalidUpdateSource(UpdateError):
    """The repository address or branch name is not acceptable."""


_BRANCH_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._/-")


def validate_source(repo_url: str, branch: str) -> tuple[str, str]:
    """Check an update source and return it trimmed.

    Only https addresses without credentials are accepted: the frame has no
    ssh keys, and both values end up on the git and pip command lines, so
    nothing may look like an option or carry pip's ``@`` revision marker.
    """
    repo = (repo_url or "").strip()
    name = (branch or "").strip()
    parsed = urllib.parse.urlsplit(repo)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or not parsed.path.strip("/")
        or parsed.query
        or parsed.fragment
        or "@" in repo
        or any(char.isspace() for char in repo)
    ):
        raise InvalidUpdateSource(
            "The repository must be an https:// address such as "
            "https://github.com/owner/picframe.git."
        )
    if (
        not name
        or not set(name) <= _BRANCH_CHARS
        or name.startswith(("-", "/", "."))
        or name.endswith(("/", ".", ".lock"))
        or ".." in name
        or "//" in name
    ):
        raise InvalidUpdateSource(f"'{name}' is not a valid branch name.")
    return repo, name


def run_command(cmd: Sequence[str], timeout: float) -> tuple[int, str]:
    """Run a command, returning its exit code and combined output."""
    try:
        completed = subprocess.run(
            list(cmd),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError as exc:
        return 127, str(exc)
    except subprocess.TimeoutExpired as exc:
        output = exc.output if isinstance(exc.output, str) else ""
        return 124, f"{output}\nTimed out after {timeout:.0f}s"
    return completed.returncode, completed.stdout or ""


def short_commit(commit: str | None) -> str:
    """Normalise a commit id ("g02b21b835", a full sha, ...) to lower-case hex."""
    text = (commit or "").strip().lower()
    if text.startswith("g") and len(text) > 1 and all(c in "0123456789abcdef" for c in text[1:]):
        text = text[1:]
    return text


def same_commit(a: str | None, b: str | None) -> bool:
    """True when two commit ids name the same commit (one may be abbreviated)."""
    left, right = short_commit(a), short_commit(b)
    if len(left) < 7 or len(right) < 7:
        return False
    return left.startswith(right) or right.startswith(left)


def installed_version() -> tuple[str, str]:
    """Return the installed (version, commit) of picframe, or ("unknown", "")."""
    try:
        from picframe import _version  # noqa: PLC0415 - read fresh each call
    except ImportError:
        return "unknown", ""
    version = str(getattr(_version, "__version__", "unknown"))
    commit = short_commit(getattr(_version, "__commit_id__", None))
    return version, commit


@dataclass(frozen=True)
class InstallLayout:
    """Where the running picframe is installed."""

    package_dir: Path
    dist_info_dirs: tuple[Path, ...]

    @classmethod
    def detect(cls, package_dir: Path | None = None) -> InstallLayout | None:
        """Find a regular (non-editable) pip install, or None."""
        if package_dir is None:
            # .../site-packages/picframe/self_update.py
            package_dir = Path(__file__).resolve().parent
        site_packages = package_dir.parent
        dist_infos = tuple(sorted(site_packages.glob(f"{PACKAGE_NAME}-*.dist-info")))
        if package_dir.name != PACKAGE_NAME or not dist_infos:
            return None
        return cls(package_dir=package_dir, dist_info_dirs=dist_infos)


class StatusStore:
    """The job's progress file, shared by the job and the web API."""

    def __init__(self, state_dir: Path, clock: Callable[[], float] = time.time) -> None:
        self.state_dir = state_dir
        self.path = state_dir / STATUS_FILE
        self._clock = clock

    def read(self) -> dict[str, Any]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {"state": None}
        except (OSError, ValueError) as exc:
            logger.warning("Ignoring unreadable update status %s: %s", self.path, exc)
            return {"state": None}
        return data if isinstance(data, dict) else {"state": None}

    def write(self, **fields: Any) -> dict[str, Any]:
        data = self.read()
        data.update(fields)
        data["updated_at"] = self._clock()
        self.state_dir.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_name(f"{STATUS_FILE}.tmp")
        temp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        os.replace(temp, self.path)
        return data

    def start(self, **fields: Any) -> dict[str, Any]:
        """Begin a new job record, dropping the previous one."""
        now = self._clock()
        data = {"state": STATE_STARTING, "message": "", "started_at": now, "finished_at": None}
        data.update(fields)
        data["updated_at"] = now
        self.state_dir.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_name(f"{STATUS_FILE}.tmp")
        temp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        os.replace(temp, self.path)
        return data


def resolve_branch(runner: Runner, repo_url: str, branch: str) -> str:
    """Return the full sha the branch points at, via ``git ls-remote``."""
    code, output = runner(["git", "ls-remote", repo_url, f"refs/heads/{branch}"], LS_REMOTE_TIMEOUT)
    if code != 0:
        raise UpdateError(f"Could not reach {repo_url}: {output.strip()[-300:]}")
    for line in output.splitlines():
        sha, _, ref = line.partition("\t")
        if ref.strip() == f"refs/heads/{branch}" and len(sha.strip()) >= 7:
            return sha.strip()
    raise UpdateError(f"Branch {branch} was not found in {repo_url}")


# ----------------------------------------------------------------------
# Web API side
# ----------------------------------------------------------------------


class SelfUpdateService:
    """Report available updates and start update jobs from the web API."""

    def __init__(
        self,
        state_dir: Path,
        html_dir: Path,
        repo_url: str = DEFAULT_REPO_URL,
        branch: str = DEFAULT_BRANCH,
        runner: Runner = run_command,
        python: str = sys.executable,
        version_reader: Callable[[], tuple[str, str]] = installed_version,
        layout: InstallLayout | None = None,
        which: Callable[[str], str | None] = shutil.which,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._state_dir = state_dir
        self._html_dir = html_dir
        self._repo_url = repo_url
        self._branch = branch
        self._runner = runner
        self._python = python
        self._version_reader = version_reader
        self._layout = layout if layout is not None else InstallLayout.detect()
        self._which = which
        self._clock = clock
        self._status = StatusStore(state_dir, clock)

    @property
    def branch(self) -> str:
        return self._branch

    @property
    def repo_url(self) -> str:
        return self._repo_url

    def set_source(self, repo_url: str, branch: str) -> str:
        """Switch to another repository or branch, after checking it exists.

        Returns the commit the branch points at. Nothing changes when the
        source is invalid, unreachable or an update is running.
        """
        repo, name = validate_source(repo_url, branch)
        if self._job_unit_running():
            raise UpdateAlreadyRunning("Wait for the running update to finish.")
        latest = resolve_branch(self._runner, repo, name)
        self._repo_url = repo
        self._branch = name
        logger.info("Update source set to %s branch %s", repo, name)
        return latest

    def unsupported_reason(self) -> str | None:
        """Why this install cannot update itself, or None if it can."""
        if self._layout is None:
            return "Picframe is not installed as a regular package (development install)."
        for tool in ("systemd-run", "sudo", "git"):
            if self._which(tool) is None:
                return f"The '{tool}' command is not available."
        return None

    def job_status(self) -> dict[str, Any]:
        status = self._status.read()
        state = status.get("state")
        try:
            age = self._clock() - float(status.get("updated_at") or 0)
        except (TypeError, ValueError):
            age = STALE_JOB_SECONDS
        if state in RUNNING_STATES and age >= STALE_JOB_SECONDS and not self._job_unit_running():
            # The job died without recording an outcome (power cut, kill).
            status = self._status.write(
                state=STATE_FAILED,
                message="The update stopped unexpectedly. See the update log.",
                finished_at=time.time(),
            )
        return status

    def check(self, check_remote: bool = True) -> dict[str, Any]:
        """Installed version, latest commit on the branch, and the last job.

        ``check_remote=False`` skips the network lookup, for polling progress.
        """
        version, commit = self._version_reader()
        latest: str | None = None
        check_error: str | None = None
        if check_remote:
            try:
                latest = resolve_branch(self._runner, self._repo_url, self._branch)
            except UpdateError as exc:
                check_error = str(exc)
        return {
            "current_version": version,
            "current_commit": commit,
            "repo_url": self._repo_url,
            "branch": self._branch,
            "default_repo_url": DEFAULT_REPO_URL,
            "default_branch": DEFAULT_BRANCH,
            "latest_commit": latest,
            "update_available": bool(latest) and not same_commit(latest, commit),
            "check_error": check_error,
            "supported": self.unsupported_reason() is None,
            "unsupported_reason": self.unsupported_reason(),
            "job": self.job_status(),
        }

    def start(self, port: int, service: str = PICFRAME_SERVICE) -> dict[str, Any]:
        """Start an update job as a transient systemd unit."""
        reason = self.unsupported_reason()
        if reason:
            raise UpdateError(reason)
        if self._job_unit_running():
            raise UpdateAlreadyRunning("An update is already running.")

        _, from_commit = self._version_reader()
        user = pwd.getpwuid(os.getuid())
        group = grp.getgrgid(os.getgid()).gr_name
        home = user.pw_dir
        status = self._status.start(branch=self._branch, from_commit=from_commit, to_commit=None)
        cmd = [
            "sudo",
            "-n",
            self._which("systemd-run") or "systemd-run",
            f"--unit={UPDATE_UNIT_NAME}",
            "--collect",
            "--quiet",
            f"--uid={user.pw_name}",
            f"--gid={group}",
            f"--setenv=HOME={home}",
            f"--setenv=PATH={os.environ.get('PATH', '/usr/bin:/bin')}",
            f"--working-directory={home}",
            self._python,
            "-m",
            "picframe.self_update",
            "--repo",
            self._repo_url,
            "--branch",
            self._branch,
            "--state-dir",
            str(self._state_dir),
            "--html-dir",
            str(self._html_dir),
            "--port",
            str(int(port)),
            "--service",
            service,
        ]
        code, output = self._runner(cmd, 30)
        if code != 0:
            message = output.strip()[-400:] or f"systemd-run exited with {code}"
            self._status.write(state=STATE_FAILED, message=message, finished_at=time.time())
            raise UpdateError(f"Could not start the update: {message}")
        logger.info("Started update job %s for branch %s", UPDATE_UNIT_NAME, self._branch)
        return status

    def _job_unit_running(self) -> bool:
        code, output = self._runner(["systemctl", "is-active", f"{UPDATE_UNIT_NAME}.service"], 10)
        return output.strip() in {"active", "activating", "reloading"}


# ----------------------------------------------------------------------
# The job (runs in its own systemd unit)
# ----------------------------------------------------------------------


def fetch_health(url: str, timeout: float = 5.0) -> dict[str, Any] | None:
    """GET a /health URL, returning its JSON body or None if unreachable."""
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:  # noqa: S310
            body = json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, ValueError):
        return None
    return body if isinstance(body, dict) else None


class UpdateJob:
    """Install the latest commit of a branch, restart, verify, roll back on failure."""

    def __init__(
        self,
        repo_url: str,
        branch: str,
        state_dir: Path,
        html_dir: Path,
        port: int,
        service: str = PICFRAME_SERVICE,
        layout: InstallLayout | None = None,
        python: str = sys.executable,
        runner: Runner = run_command,
        health: Callable[[str], dict[str, Any] | None] = fetch_health,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        version_reader: Callable[[], tuple[str, str]] = installed_version,
        health_wait_seconds: float = HEALTH_WAIT_SECONDS,
        plugin_dir: Path | None = None,
    ) -> None:
        self._repo_url = repo_url
        self._branch = branch
        self._state_dir = state_dir
        self._html_dir = html_dir
        # Built-in overlay plugins are served from a copy next to the web UI
        # (``picframe init`` makes it); refresh it with the package or a new or
        # changed plugin never reaches a frame updated from Settings.
        self._plugin_dir = plugin_dir or html_dir.parent / PLUGIN_DIR_NAME
        self._health_url = f"http://127.0.0.1:{int(port)}/health"
        self._service = service
        self._layout = layout
        self._python = python
        self._runner = runner
        self._health = health
        self._sleep = sleep
        self._clock = clock
        self._version_reader = version_reader
        self._health_wait_seconds = health_wait_seconds
        self._status = StatusStore(state_dir)
        self._backup = state_dir / BACKUP_DIR

    def run(self) -> str:
        """Run the job; returns the final state."""
        _, from_commit = self._version_reader()
        self._status.write(from_commit=from_commit)
        try:
            self._set(STATE_CHECKING, f"Looking for the latest version on {self._branch}")
            target = resolve_branch(self._runner, self._repo_url, self._branch)
            self._status.write(to_commit=target)
            if same_commit(target, from_commit):
                return self._finish(STATE_UP_TO_DATE, "Already up to date.")
            if self._layout is None:
                raise UpdateError("Picframe is not installed as a regular package.")
        except UpdateError as exc:
            return self._finish(STATE_FAILED, str(exc))

        try:
            self._set(STATE_BACKING_UP, "Saving the current version")
            self._make_backup(self._layout)
        except OSError as exc:
            return self._finish(STATE_FAILED, f"Could not save the current version: {exc}")

        try:
            self._set(STATE_INSTALLING, "Downloading and installing")
            self._install(target)
            self._require_updater(self._layout)
            self._replace_html(self._layout)
            self._replace_plugins(self._layout)
            self._set(STATE_RESTARTING, "Restarting picframe")
            self._restart()
            self._set(STATE_VERIFYING, "Waiting for picframe to come back")
            self._wait_for_commit(target)
        except (UpdateError, OSError) as exc:
            logger.error("Update failed: %s", exc)
            return self._roll_back(self._layout, str(exc))
        return self._finish(STATE_DONE, f"Updated to {short_commit(target)[:9]}.")

    # -- steps ---------------------------------------------------------

    def _make_backup(self, layout: InstallLayout) -> None:
        if self._backup.exists():
            shutil.rmtree(self._backup)
        target = self._backup / "site-packages"
        target.mkdir(parents=True)
        shutil.copytree(layout.package_dir, target / layout.package_dir.name, symlinks=True)
        for dist_info in layout.dist_info_dirs:
            shutil.copytree(dist_info, target / dist_info.name, symlinks=True)
        if self._html_dir.is_dir():
            shutil.copytree(self._html_dir, self._backup / "html", symlinks=True)
        if self._plugin_dir.is_dir():
            shutil.copytree(self._plugin_dir, self._backup / PLUGIN_DIR_NAME, symlinks=True)
        logger.info("Backed up the installed version to %s", self._backup)

    def _install(self, target: str) -> None:
        url = f"git+{self._repo_url}@{target}"
        self._pip(["install", "--no-deps", "--force-reinstall", "--no-input", url])
        code, output = self._runner([self._python, "-m", "pip", "check"], PIP_TIMEOUT)
        if code != 0:
            logger.info("pip check reported missing requirements, installing them:\n%s", output)
            self._pip(["install", "--no-input", url])

    def _pip(self, args: list[str]) -> None:
        cmd = [self._python, "-m", "pip", *args]
        logger.info("Running: %s", " ".join(cmd))
        code, output = self._runner(cmd, PIP_TIMEOUT)
        logger.info("%s", output.strip()[-4000:])
        if code != 0:
            raise UpdateError(f"pip failed (exit {code}): {output.strip()[-300:]}")

    def _require_updater(self, layout: InstallLayout) -> None:
        # A version without this module would strand the frame: nobody could
        # press Update again to get off it.
        if not (layout.package_dir / "self_update.py").is_file():
            raise UpdateError(
                "The new version does not include the updater, so the frame "
                "could not be updated from Settings again. Kept the current version."
            )

    def _replace_html(self, layout: InstallLayout) -> None:
        source = layout.package_dir / "html"
        if not source.is_dir():
            raise UpdateError(f"The new version has no web UI at {source}")
        temp = self._html_dir.with_name(f"{self._html_dir.name}.new")
        if temp.exists():
            shutil.rmtree(temp)
        shutil.copytree(source, temp)
        if self._html_dir.exists():
            shutil.rmtree(self._html_dir)
        os.replace(temp, self._html_dir)

    def _replace_plugins(self, layout: InstallLayout) -> None:
        """Copy the new version's built-in plugins over the served ones.

        Like ``picframe init``: each built-in plugin folder is replaced, and
        plugins the package does not ship (the user's own) are left alone.
        """
        source = layout.package_dir / "overlay_plugins"
        if not source.is_dir():
            logger.warning("The new version ships no overlay plugins at %s", source)
            return
        self._plugin_dir.mkdir(parents=True, exist_ok=True)
        for item in sorted(source.iterdir()):
            if not item.is_dir() or item.name.startswith("__"):
                continue
            dest = self._plugin_dir / item.name
            if dest.exists():
                shutil.rmtree(dest)
            shutil.copytree(item, dest)
        logger.info("Refreshed the built-in overlay plugins in %s", self._plugin_dir)

    def _restart(self) -> None:
        # sudoers rules name absolute paths, so do not rely on sudo's PATH.
        systemctl = shutil.which("systemctl") or "/usr/bin/systemctl"
        code, output = self._runner(
            ["sudo", "-n", systemctl, "restart", self._service], RESTART_TIMEOUT
        )
        if code != 0:
            raise UpdateError(f"Could not restart {self._service}: {output.strip()[-300:]}")

    def _wait_for_commit(self, target: str | None) -> None:
        deadline = self._clock() + self._health_wait_seconds
        last: dict[str, Any] | None = None
        # Let the old process go away before the first probe.
        self._sleep(HEALTH_POLL_SECONDS)
        while self._clock() < deadline:
            last = self._health(self._health_url)
            if last and last.get("status") == "ok":
                if target is None or same_commit(str(last.get("commit") or ""), target):
                    return
            self._sleep(HEALTH_POLL_SECONDS)
        if last is None:
            raise UpdateError("Picframe did not come back after the restart.")
        raise UpdateError(
            f"Picframe came back but is running {last.get('commit') or 'an unknown version'}."
        )

    def _roll_back(self, layout: InstallLayout, reason: str) -> str:
        self._set(STATE_ROLLING_BACK, f"Update failed ({reason}); restoring the previous version")
        try:
            saved = self._backup / "site-packages"
            if not saved.is_dir():
                raise UpdateError("No backup to restore.")
            site_packages = layout.package_dir.parent
            for stale in site_packages.glob(f"{PACKAGE_NAME}-*.dist-info"):
                shutil.rmtree(stale)
            if layout.package_dir.exists():
                shutil.rmtree(layout.package_dir)
            for item in saved.iterdir():
                shutil.copytree(item, site_packages / item.name, symlinks=True)
            saved_html = self._backup / "html"
            if saved_html.is_dir():
                if self._html_dir.exists():
                    shutil.rmtree(self._html_dir)
                shutil.copytree(saved_html, self._html_dir, symlinks=True)
            saved_plugins = self._backup / PLUGIN_DIR_NAME
            if saved_plugins.is_dir():
                if self._plugin_dir.exists():
                    shutil.rmtree(self._plugin_dir)
                shutil.copytree(saved_plugins, self._plugin_dir, symlinks=True)
            self._restart()
            self._wait_for_commit(None)
        except (UpdateError, OSError) as exc:
            logger.error("Rollback failed: %s", exc)
            return self._finish(
                STATE_FAILED,
                f"Update failed ({reason}) and the previous version could not be restored "
                f"({exc}). The frame may need attention.",
            )
        return self._finish(
            STATE_ROLLED_BACK, f"Update failed ({reason}). The previous version was restored."
        )

    # -- status --------------------------------------------------------

    def _set(self, state: str, message: str) -> None:
        logger.info("%s: %s", state, message)
        self._status.write(state=state, message=message)

    def _finish(self, state: str, message: str) -> str:
        logger.info("Finished: %s: %s", state, message)
        self._status.write(state=state, message=message, finished_at=time.time())
        return state


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Update picframe from GitHub.")
    parser.add_argument("--repo", default=DEFAULT_REPO_URL)
    parser.add_argument("--branch", default=DEFAULT_BRANCH)
    parser.add_argument("--state-dir", required=True, type=Path)
    parser.add_argument("--html-dir", required=True, type=Path)
    parser.add_argument("--port", type=int, default=9000)
    parser.add_argument("--service", default=PICFRAME_SERVICE)
    args = parser.parse_args(argv)

    args.state_dir.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[
            logging.FileHandler(args.state_dir / LOG_FILE, mode="w", encoding="utf-8"),
            logging.StreamHandler(sys.stderr),
        ],
    )
    job = UpdateJob(
        repo_url=args.repo,
        branch=args.branch,
        state_dir=args.state_dir,
        html_dir=args.html_dir,
        port=args.port,
        service=args.service,
        layout=InstallLayout.detect(),
    )
    state = job.run()
    return 0 if state in {STATE_DONE, STATE_UP_TO_DATE} else 1


if __name__ == "__main__":
    sys.exit(main())
