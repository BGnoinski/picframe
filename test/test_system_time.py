"""Tests for the time zone wrapper around timedatectl."""

import subprocess
from typing import Any

import pytest

from picframe.system_time import (
    InvalidTimeZone,
    TimeZoneError,
    TimeZonePermissionError,
    TimeZoneService,
)

ZONES = "America/Edmonton\nEurope/Berlin\nUTC\n"


class FakeTimedatectl:
    """Stands in for subprocess.run, answering like timedatectl."""

    def __init__(self, zone: str = "America/Edmonton", set_error: str = "") -> None:
        self.zone = zone
        self.set_error = set_error
        self.calls: list[list[str]] = []

    def __call__(self, cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        self.calls.append(cmd)
        args = cmd[1:]
        if args[:1] == ["show"]:
            return subprocess.CompletedProcess(cmd, 0, f"{self.zone}\n", "")
        if args[:1] == ["list-timezones"]:
            return subprocess.CompletedProcess(cmd, 0, ZONES, "")
        if args[:1] == ["set-timezone"]:
            if self.set_error:
                return subprocess.CompletedProcess(cmd, 1, "", self.set_error)
            self.zone = args[1]
            return subprocess.CompletedProcess(cmd, 0, "", "")
        raise AssertionError(f"unexpected command {cmd}")


def make_service(fake: FakeTimedatectl) -> TimeZoneService:
    return TimeZoneService(runner=fake, timedatectl="/usr/bin/timedatectl")


def test_status_reports_current_zone_and_choices() -> None:
    service = make_service(FakeTimedatectl())

    assert service.status() == {
        "timezone": "America/Edmonton",
        "timezones": ["America/Edmonton", "Europe/Berlin", "UTC"],
    }


def test_zone_list_is_read_once() -> None:
    fake = FakeTimedatectl()
    service = make_service(fake)

    service.available()
    service.available()

    assert sum(1 for call in fake.calls if call[1] == "list-timezones") == 1


def test_set_changes_zone_without_prompting(monkeypatch: pytest.MonkeyPatch) -> None:
    import picframe.system_time as module

    tzset_calls: list[bool] = []
    monkeypatch.setattr(module.time, "tzset", lambda: tzset_calls.append(True))
    fake = FakeTimedatectl()
    service = make_service(fake)

    assert service.set(" Europe/Berlin ") == "Europe/Berlin"

    assert ["/usr/bin/timedatectl", "set-timezone", "Europe/Berlin", "--no-ask-password"] in (
        fake.calls
    )
    assert service.current() == "Europe/Berlin"
    assert tzset_calls == [True]


def test_set_rejects_unknown_zone_before_calling_timedatectl() -> None:
    fake = FakeTimedatectl()
    service = make_service(fake)

    with pytest.raises(InvalidTimeZone):
        service.set("Mars/Olympus_Mons")

    assert not any(call[1] == "set-timezone" for call in fake.calls)


def test_set_reports_missing_permission() -> None:
    fake = FakeTimedatectl(
        set_error="Failed to set time zone: Interactive authentication required."
    )
    service = make_service(fake)

    with pytest.raises(TimeZonePermissionError, match="installer"):
        service.set("UTC")


def test_set_reports_other_failures() -> None:
    service = make_service(FakeTimedatectl(set_error="Failed to set time zone: boom"))

    with pytest.raises(TimeZoneError, match="boom") as raised:
        service.set("UTC")

    assert not isinstance(raised.value, TimeZonePermissionError)


def test_missing_timedatectl_is_a_time_zone_error() -> None:
    def missing(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        raise FileNotFoundError(cmd[0])

    service = TimeZoneService(runner=missing, timedatectl="/nope/timedatectl")

    with pytest.raises(TimeZoneError, match="not available"):
        service.current()


def test_unreadable_zone_is_an_error() -> None:
    def empty(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(cmd, 0, "", "")

    with pytest.raises(TimeZoneError):
        TimeZoneService(runner=empty, timedatectl="t").current()
