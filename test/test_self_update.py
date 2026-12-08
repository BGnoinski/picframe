"""Tests for the self-updater: version checks, starting jobs, and the job itself."""

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from picframe.self_update import (
    STATE_DONE,
    STATE_FAILED,
    STATE_INSTALLING,
    STATE_ROLLED_BACK,
    STATE_UP_TO_DATE,
    UPDATE_UNIT_NAME,
    InstallLayout,
    InvalidUpdateSource,
    SelfUpdateService,
    StatusStore,
    UpdateAlreadyRunning,
    UpdateError,
    UpdateJob,
    resolve_branch,
    same_commit,
    short_commit,
    validate_source,
)

OLD = "02b21b8350000000000000000000000000000000"
NEW = "abcdef1230000000000000000000000000000000"
REPO = "https://example.invalid/picframe.git"
BRANCH = "frame/stable"


class FakeRunner:
    """Scripted subprocess runner that records every command."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.ls_remote: tuple[int, str] = (0, f"{NEW}\trefs/heads/{BRANCH}\n")
        self.pip_install: tuple[int, str] = (0, "Successfully installed picframe")
        self.pip_check: tuple[int, str] = (0, "No broken requirements found.")
        self.unit_state = "inactive"
        self.systemd_run: tuple[int, str] = (0, "")
        self.restart: tuple[int, str] = (0, "")
        self.on_pip_install: Any = None

    def __call__(self, cmd: Sequence[str], timeout: float) -> tuple[int, str]:
        cmd = list(cmd)
        self.calls.append(cmd)
        if cmd[:2] == ["git", "ls-remote"]:
            return self.ls_remote
        if cmd[1:4] == ["-m", "pip", "check"]:
            return self.pip_check
        if cmd[1:4] == ["-m", "pip", "install"]:
            if self.on_pip_install is not None:
                self.on_pip_install()
            return self.pip_install
        if cmd[:2] == ["systemctl", "is-active"]:
            return (0 if self.unit_state == "active" else 3), self.unit_state
        if "systemd-run" in " ".join(cmd):
            return self.systemd_run
        if "restart" in cmd:
            return self.restart
        raise AssertionError(f"unexpected command {cmd}")

    def commands_containing(self, word: str) -> list[list[str]]:
        return [c for c in self.calls if word in " ".join(c)]


def make_install(root: Path, marker: str = "old") -> InstallLayout:
    site = root / "site-packages"
    package = site / "picframe"
    (package / "html").mkdir(parents=True)
    (package / "code.py").write_text(marker)
    (package / "self_update.py").write_text(marker)
    (package / "html" / "index.html").write_text(f"<p>{marker}</p>")
    (package / "overlay_plugins" / "clock").mkdir(parents=True)
    (package / "overlay_plugins" / "clock" / "index.html").write_text(marker)
    (package / "overlay_plugins" / "__pycache__").mkdir()
    dist = site / "picframe-1.0.dist-info"
    dist.mkdir()
    (dist / "METADATA").write_text(marker)
    layout = InstallLayout.detect(package)
    assert layout is not None
    return layout


def test_short_and_same_commit() -> None:
    assert short_commit("g02b21b835") == "02b21b835"
    assert short_commit(" ABCDEF1 ") == "abcdef1"
    assert same_commit("g02b21b835", OLD)
    assert not same_commit("g02b21b835", NEW)
    assert not same_commit("", OLD)
    assert not same_commit("abc", "abc")  # too short to trust


def test_resolve_branch_reads_ls_remote() -> None:
    runner = FakeRunner()
    assert resolve_branch(runner, REPO, BRANCH) == NEW


def test_resolve_branch_errors() -> None:
    runner = FakeRunner()
    runner.ls_remote = (0, "")
    with pytest.raises(UpdateError, match="not found"):
        resolve_branch(runner, REPO, BRANCH)
    runner.ls_remote = (128, "fatal: unable to access")
    with pytest.raises(UpdateError, match="Could not reach"):
        resolve_branch(runner, REPO, BRANCH)


def test_install_layout_rejects_editable_checkout(tmp_path: Path) -> None:
    package = tmp_path / "src" / "picframe"
    package.mkdir(parents=True)
    assert InstallLayout.detect(package) is None


def service(tmp_path: Path, runner: FakeRunner, **kwargs: Any) -> SelfUpdateService:
    defaults: dict[str, Any] = {
        "state_dir": tmp_path / "update",
        "html_dir": tmp_path / "html",
        "repo_url": REPO,
        "branch": BRANCH,
        "runner": runner,
        "python": "/venv/bin/python",
        "version_reader": lambda: ("1.0", "02b21b835"),
        "layout": make_install(tmp_path),
        "which": lambda name: f"/usr/bin/{name}",
    }
    defaults.update(kwargs)
    return SelfUpdateService(**defaults)


def test_check_reports_available_update(tmp_path: Path) -> None:
    result = service(tmp_path, FakeRunner()).check()

    assert result["current_commit"] == "02b21b835"
    assert result["latest_commit"] == NEW
    assert result["update_available"] is True
    assert result["supported"] is True
    assert result["job"] == {"state": None}


def test_check_without_remote_skips_network(tmp_path: Path) -> None:
    runner = FakeRunner()

    result = service(tmp_path, runner).check(check_remote=False)

    assert result["latest_commit"] is None
    assert result["update_available"] is False
    assert runner.commands_containing("ls-remote") == []


def test_check_up_to_date_and_unreachable(tmp_path: Path) -> None:
    runner = FakeRunner()
    runner.ls_remote = (0, f"{OLD}\trefs/heads/{BRANCH}\n")
    assert service(tmp_path, runner).check()["update_available"] is False

    runner.ls_remote = (128, "network down")
    result = service(tmp_path / "second", runner).check()
    assert result["update_available"] is False
    assert "network down" in result["check_error"]


def test_unsupported_without_regular_install_or_tools(tmp_path: Path) -> None:
    runner = FakeRunner()
    no_layout = SelfUpdateService(
        state_dir=tmp_path / "u", html_dir=tmp_path / "h", runner=runner, layout=None
    )
    # layout=None means "detect", which finds this editable checkout: unsupported.
    assert no_layout.unsupported_reason() is not None

    missing_tool = service(tmp_path / "b", runner, which=lambda name: None)
    assert "systemd-run" in (missing_tool.unsupported_reason() or "")
    with pytest.raises(UpdateError):
        missing_tool.start(port=9000)


def test_start_launches_transient_unit(tmp_path: Path) -> None:
    runner = FakeRunner()

    service(tmp_path, runner).start(port=9123)

    launch = runner.commands_containing("systemd-run")[0]
    assert launch[:3] == ["sudo", "-n", "/usr/bin/systemd-run"]
    assert f"--unit={UPDATE_UNIT_NAME}" in launch
    assert launch[launch.index("-m") + 1] == "picframe.self_update"
    assert launch[launch.index("--branch") + 1] == BRANCH
    assert launch[launch.index("--port") + 1] == "9123"
    status = StatusStore(tmp_path / "update").read()
    assert status["state"] == "starting"
    assert status["from_commit"] == "02b21b835"


def test_start_refuses_while_running(tmp_path: Path) -> None:
    runner = FakeRunner()
    runner.unit_state = "active"

    with pytest.raises(UpdateAlreadyRunning):
        service(tmp_path, runner).start(port=9000)
    assert runner.commands_containing("systemd-run") == []


def test_start_records_launch_failure(tmp_path: Path) -> None:
    runner = FakeRunner()
    runner.systemd_run = (1, "sudo: a password is required")

    with pytest.raises(UpdateError, match="password"):
        service(tmp_path, runner).start(port=9000)
    assert StatusStore(tmp_path / "update").read()["state"] == STATE_FAILED


def test_job_status_marks_vanished_job_failed(tmp_path: Path) -> None:
    runner = FakeRunner()
    clock_value = [1000.0]
    svc = service(tmp_path, runner, clock=lambda: clock_value[0])
    StatusStore(tmp_path / "update", clock=lambda: 1000.0).write(state=STATE_INSTALLING)

    # Fresh: the unit may simply not be listed yet.
    assert svc.job_status()["state"] == STATE_INSTALLING
    clock_value[0] = 1100.0
    assert svc.job_status()["state"] == STATE_FAILED


class JobHarness:
    def __init__(self, tmp_path: Path) -> None:
        self.layout = make_install(tmp_path, marker="old")
        self.html_dir = tmp_path / "served-html"
        self.html_dir.mkdir()
        (self.html_dir / "index.html").write_text("<p>served-old</p>")
        self.plugin_dir = tmp_path / "overlay-plugins"
        (self.plugin_dir / "clock").mkdir(parents=True)
        (self.plugin_dir / "clock" / "index.html").write_text("served-old")
        (self.plugin_dir / "mine").mkdir()
        (self.plugin_dir / "mine" / "index.html").write_text("user plugin")
        self.state_dir = tmp_path / "update"
        self.runner = FakeRunner()
        self.health_commit = NEW[:9]
        self.health_calls = 0
        self.now = [0.0]
        self.runner.on_pip_install = self.install_new_files

    def install_new_files(self) -> None:
        (self.layout.package_dir / "code.py").write_text("new")
        (self.layout.package_dir / "html" / "index.html").write_text("<p>new</p>")
        plugins = self.layout.package_dir / "overlay_plugins"
        (plugins / "clock" / "index.html").write_text("new")
        (plugins / "address").mkdir(exist_ok=True)
        (plugins / "address" / "index.html").write_text("new")

    def health(self, url: str) -> dict[str, Any] | None:
        self.health_calls += 1
        if self.health_commit is None:
            return None
        return {"status": "ok", "commit": self.health_commit}

    def sleep(self, seconds: float) -> None:
        self.now[0] += seconds

    def job(self) -> UpdateJob:
        return UpdateJob(
            repo_url=REPO,
            branch=BRANCH,
            state_dir=self.state_dir,
            html_dir=self.html_dir,
            port=9000,
            layout=self.layout,
            python="/venv/bin/python",
            runner=self.runner,
            health=self.health,
            sleep=self.sleep,
            clock=lambda: self.now[0],
            version_reader=lambda: ("1.0", "02b21b835"),
            health_wait_seconds=30,
            plugin_dir=self.plugin_dir,
        )

    def status(self) -> dict[str, Any]:
        return json.loads((self.state_dir / "status.json").read_text())


def test_job_installs_restarts_and_verifies(tmp_path: Path) -> None:
    harness = JobHarness(tmp_path)

    state = harness.job().run()

    assert state == STATE_DONE
    pip = harness.runner.commands_containing("pip install")[0]
    assert pip[-1] == f"git+{REPO}@{NEW}"
    assert "--no-deps" in pip
    assert harness.runner.commands_containing("restart")
    assert (harness.html_dir / "index.html").read_text() == "<p>new</p>"
    assert (
        harness.state_dir / "backup" / "site-packages" / "picframe" / "code.py"
    ).read_text() == ("old")
    status = harness.status()
    assert status["to_commit"] == NEW
    assert status["from_commit"] == "02b21b835"
    assert status["finished_at"] is not None


def test_job_installs_missing_dependencies_only_when_needed(tmp_path: Path) -> None:
    harness = JobHarness(tmp_path)
    harness.runner.pip_check = (1, "picframe 2.0 requires newlib, which is not installed.")

    assert harness.job().run() == STATE_DONE
    installs = harness.runner.commands_containing("pip install")
    assert len(installs) == 2
    assert "--no-deps" not in installs[1]


def test_job_stops_when_already_up_to_date(tmp_path: Path) -> None:
    harness = JobHarness(tmp_path)
    harness.runner.ls_remote = (0, f"{OLD}\trefs/heads/{BRANCH}\n")

    assert harness.job().run() == STATE_UP_TO_DATE
    assert harness.runner.commands_containing("pip") == []
    assert harness.runner.commands_containing("restart") == []


def test_job_fails_cleanly_when_offline(tmp_path: Path) -> None:
    harness = JobHarness(tmp_path)
    harness.runner.ls_remote = (128, "Could not resolve host")

    assert harness.job().run() == STATE_FAILED
    assert harness.runner.commands_containing("pip") == []
    assert (harness.layout.package_dir / "code.py").read_text() == "old"


def test_job_rolls_back_when_pip_fails(tmp_path: Path) -> None:
    harness = JobHarness(tmp_path)
    harness.runner.pip_install = (1, "ERROR: could not build wheel")
    harness.health_commit = "02b21b835"

    assert harness.job().run() == STATE_ROLLED_BACK
    assert (harness.layout.package_dir / "code.py").read_text() == "old"
    assert (harness.html_dir / "index.html").read_text() == "<p>served-old</p>"
    assert "could not build wheel" in harness.status()["message"]


def test_job_rolls_back_when_new_version_does_not_come_up(tmp_path: Path) -> None:
    harness = JobHarness(tmp_path)
    # The service keeps answering with the old commit: the new code never started.
    harness.health_commit = "02b21b835"

    assert harness.job().run() == STATE_ROLLED_BACK
    assert (harness.layout.package_dir / "code.py").read_text() == "old"
    assert (harness.layout.package_dir.parent / "picframe-1.0.dist-info").is_dir()
    assert (harness.html_dir / "index.html").read_text() == "<p>served-old</p>"
    assert len(harness.runner.commands_containing("restart")) == 2


def test_job_reports_failure_when_rollback_cannot_restart(tmp_path: Path) -> None:
    harness = JobHarness(tmp_path)
    harness.health_commit = None  # never comes back at all

    assert harness.job().run() == STATE_FAILED
    assert "may need attention" in harness.status()["message"]
    # Files are still put back even though the service did not come up.
    assert (harness.layout.package_dir / "code.py").read_text() == "old"


def test_job_refuses_a_version_without_the_updater(tmp_path: Path) -> None:
    """Installing a build that cannot update itself would strand the frame."""
    harness = JobHarness(tmp_path)
    harness.health_commit = "02b21b835"

    def install_without_updater() -> None:
        harness.install_new_files()
        (harness.layout.package_dir / "self_update.py").unlink()

    harness.runner.on_pip_install = install_without_updater

    assert harness.job().run() == STATE_ROLLED_BACK
    assert "does not include the updater" in harness.status()["message"]
    assert (harness.layout.package_dir / "self_update.py").is_file()
    assert (harness.layout.package_dir / "code.py").read_text() == "old"
    # Stopped before touching the served web UI or restarting into the new code.
    assert (harness.html_dir / "index.html").read_text() == "<p>served-old</p>"
    assert len(harness.runner.commands_containing("restart")) == 1


@pytest.mark.parametrize(
    ("repo", "branch"),
    [
        ("https://github.com/helgeerbe/picframe.git", "main"),
        ("https://github.com/BGnoinski/picframe", "frame/stable"),
        ("  https://gitlab.example.com/me/frame.git ", " release-1.2 "),
    ],
)
def test_validate_source_accepts_https_repos(repo: str, branch: str) -> None:
    assert validate_source(repo, branch) == (repo.strip(), branch.strip())


@pytest.mark.parametrize(
    "repo",
    [
        "",
        "http://github.com/helgeerbe/picframe.git",
        "git@github.com:helgeerbe/picframe.git",
        "ssh://github.com/helgeerbe/picframe.git",
        "https://user:token@github.com/helgeerbe/picframe.git",
        "https://github.com/helgeerbe/picframe.git@main",
        "https://github.com/helgeerbe/picframe.git?x=1",
        "https://github.com/helgeerbe/pic frame.git",
        "https://github.com",
        "--upload-pack=evil",
    ],
)
def test_validate_source_rejects_bad_repos(repo: str) -> None:
    with pytest.raises(InvalidUpdateSource, match="https://"):
        validate_source(repo, "main")


@pytest.mark.parametrize(
    "branch",
    ["", "-main", "/main", "main/", "a..b", "a//b", "main.lock", "ma in", "main;rm", ".hidden"],
)
def test_validate_source_rejects_bad_branches(branch: str) -> None:
    with pytest.raises(InvalidUpdateSource, match="not a valid branch"):
        validate_source("https://github.com/helgeerbe/picframe.git", branch)


def test_set_source_switches_after_finding_the_branch(tmp_path: Path) -> None:
    runner = FakeRunner()
    upstream = "https://github.com/helgeerbe/picframe.git"
    runner.ls_remote = (0, f"{NEW}\trefs/heads/main\n")
    svc = service(tmp_path, runner)

    assert svc.set_source(f" {upstream} ", "main") == NEW

    assert (svc.repo_url, svc.branch) == (upstream, "main")
    assert ["git", "ls-remote", upstream, "refs/heads/main"] in runner.calls
    result = svc.check()
    assert result["repo_url"] == upstream
    assert result["branch"] == "main"
    assert result["default_branch"] == "frame/stable"
    assert result["default_repo_url"].startswith("https://")


def test_set_source_keeps_the_old_source_when_the_branch_is_missing(tmp_path: Path) -> None:
    runner = FakeRunner()
    runner.ls_remote = (0, "")
    svc = service(tmp_path, runner)

    with pytest.raises(UpdateError, match="not found"):
        svc.set_source("https://github.com/helgeerbe/picframe.git", "nope")

    assert (svc.repo_url, svc.branch) == (REPO, BRANCH)


def test_set_source_refuses_while_an_update_runs(tmp_path: Path) -> None:
    runner = FakeRunner()
    runner.unit_state = "active"
    svc = service(tmp_path, runner)

    with pytest.raises(UpdateAlreadyRunning):
        svc.set_source("https://github.com/helgeerbe/picframe.git", "main")

    assert not runner.commands_containing("ls-remote")
    assert (svc.repo_url, svc.branch) == (REPO, BRANCH)


def test_job_refreshes_built_in_plugins_and_keeps_user_plugins(tmp_path: Path) -> None:
    harness = JobHarness(tmp_path)

    assert harness.job().run() == STATE_DONE

    assert (harness.plugin_dir / "clock" / "index.html").read_text() == "new"
    assert (harness.plugin_dir / "address" / "index.html").read_text() == "new"
    assert (harness.plugin_dir / "mine" / "index.html").read_text() == "user plugin"
    assert not (harness.plugin_dir / "__pycache__").exists()


def test_job_rollback_restores_the_served_plugins(tmp_path: Path) -> None:
    harness = JobHarness(tmp_path)
    harness.health_commit = "02b21b835"

    assert harness.job().run() == STATE_ROLLED_BACK

    assert (harness.plugin_dir / "clock" / "index.html").read_text() == "served-old"
    assert not (harness.plugin_dir / "address").exists()
    assert (harness.plugin_dir / "mine" / "index.html").read_text() == "user plugin"


def test_job_plugin_dir_defaults_next_to_the_web_ui(tmp_path: Path) -> None:
    job = UpdateJob(
        repo_url=REPO,
        branch=BRANCH,
        state_dir=tmp_path / "u",
        html_dir=tmp_path / ".picframe" / "html",
        port=9000,
    )
    assert job._plugin_dir == tmp_path / ".picframe" / "overlay-plugins"
