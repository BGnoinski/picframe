from datetime import datetime, time
from typing import Any
from unittest.mock import MagicMock

import pytest

from picframe.core.events.dto import Command, CommandEvent
from picframe.core.services.display_schedule import (
    MAX_COMMAND_RETRIES,
    DisplayScheduleService,
)


class FakeClock:
    def __init__(self, hour: int, minute: int = 0) -> None:
        self.now = datetime(2026, 11, 30, hour, minute)

    def set(self, hour: int, minute: int = 0) -> None:
        self.now = self.now.replace(hour=hour, minute=minute)

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def schedule_values() -> dict[str, Any]:
    return {
        "viewer.display_on_time": "07:00",
        "viewer.display_off_time": "22:00",
    }


@pytest.fixture
def mock_config_repo(schedule_values: dict[str, Any]) -> MagicMock:
    repo = MagicMock()
    repo.get_app_config_bool.return_value = True
    repo.get_app_config.side_effect = lambda key, default=None: schedule_values.get(key, default)
    return repo


def published_commands(publisher: MagicMock) -> list[Command]:
    return [
        call.args[0].command
        for call in publisher.publish.call_args_list
        if isinstance(call.args[0], CommandEvent)
    ]


@pytest.mark.parametrize(
    ("now", "on_time", "off_time", "expected"),
    [
        (time(12, 0), time(7, 0), time(22, 0), True),
        (time(6, 59), time(7, 0), time(22, 0), False),
        (time(7, 0), time(7, 0), time(22, 0), True),
        (time(22, 0), time(7, 0), time(22, 0), False),
        (time(23, 30), time(7, 0), time(1, 0), True),
        (time(0, 30), time(7, 0), time(1, 0), True),
        (time(3, 0), time(7, 0), time(1, 0), False),
        (time(3, 0), time(8, 0), time(8, 0), True),
    ],
)
def test_is_on_period(now: time, on_time: time, off_time: time, expected: bool) -> None:
    assert DisplayScheduleService.is_on_period(now, on_time, off_time) is expected


@pytest.mark.parametrize("value", ["", "7", "25:00", "07:60", "seven", None])
def test_parse_time_rejects_invalid_values(value: object) -> None:
    assert DisplayScheduleService.parse_time(value) is None


def test_parse_time_accepts_hh_mm() -> None:
    assert DisplayScheduleService.parse_time(" 6:05 ") == time(6, 5)


def test_applies_scheduled_state_on_first_check(mock_config_repo: MagicMock) -> None:
    publisher = MagicMock()
    service = DisplayScheduleService(publisher, mock_config_repo, clock=FakeClock(23))

    service.check_schedule()

    assert published_commands(publisher) == [Command.DISPLAY_OFF]


def test_publishes_only_on_scheduled_transitions(mock_config_repo: MagicMock) -> None:
    publisher = MagicMock()
    clock = FakeClock(21, 59)
    service = DisplayScheduleService(publisher, mock_config_repo, clock=clock)

    service.check_schedule()
    service.check_schedule()
    clock.set(22, 0)
    service.check_schedule()
    clock.set(23, 0)
    service.check_schedule()
    clock.set(7, 0)
    service.check_schedule()

    assert published_commands(publisher) == [
        Command.DISPLAY_ON,
        Command.DISPLAY_OFF,
        Command.DISPLAY_ON,
    ]


def test_does_nothing_while_disabled(mock_config_repo: MagicMock) -> None:
    mock_config_repo.get_app_config_bool.return_value = False
    publisher = MagicMock()
    service = DisplayScheduleService(publisher, mock_config_repo, clock=FakeClock(23))

    service.check_schedule()

    publisher.publish.assert_not_called()


def test_reenabling_reapplies_current_state(mock_config_repo: MagicMock) -> None:
    publisher = MagicMock()
    service = DisplayScheduleService(publisher, mock_config_repo, clock=FakeClock(23))
    service.check_schedule()

    mock_config_repo.get_app_config_bool.return_value = False
    service.check_schedule()
    mock_config_repo.get_app_config_bool.return_value = True
    service.check_schedule()

    assert published_commands(publisher) == [Command.DISPLAY_OFF, Command.DISPLAY_OFF]


def test_invalid_times_log_once_and_publish_nothing(
    mock_config_repo: MagicMock, schedule_values: dict[str, Any], caplog: Any
) -> None:
    schedule_values["viewer.display_off_time"] = "10pm"
    publisher = MagicMock()
    service = DisplayScheduleService(publisher, mock_config_repo, clock=FakeClock(23))

    service.check_schedule()
    service.check_schedule()

    publisher.publish.assert_not_called()
    assert caplog.text.count("Invalid schedule") == 1


def test_start_stop(mock_config_repo: MagicMock) -> None:
    mock_config_repo.get_app_config_bool.return_value = False
    service = DisplayScheduleService(MagicMock(), mock_config_repo, poll_interval=60.0)

    service.start()
    assert service._thread is not None
    assert service._thread.is_alive()

    service.stop()
    assert not service._is_running
    assert not service._thread.is_alive()


def test_resends_scheduled_command_until_display_changes(
    mock_config_repo: MagicMock, schedule_values: dict[str, Any]
) -> None:
    # Only the resend checks read the display here (no wake timeout).
    schedule_values["viewer.display_wake_timeout"] = 0
    clock = FakeClock(23)
    publisher = MagicMock()
    display = MagicMock()
    display.is_on.side_effect = [True, True, False]
    service = DisplayScheduleService(
        publisher, mock_config_repo, clock=clock, display_power=display
    )

    service.check_schedule()  # scheduled off
    service.check_schedule()  # still on: resend
    service.check_schedule()  # still on: resend
    service.check_schedule()  # off: confirmed
    service.check_schedule()  # nothing more to check

    assert published_commands(publisher) == [Command.DISPLAY_OFF] * 3
    assert display.is_on.call_count == 3


def test_leaves_manual_toggle_alone_after_confirmation(mock_config_repo: MagicMock) -> None:
    clock = FakeClock(23)
    publisher = MagicMock()
    display = MagicMock()
    display.is_on.return_value = False
    service = DisplayScheduleService(
        publisher, mock_config_repo, clock=clock, display_power=display
    )

    service.check_schedule()
    service.check_schedule()  # confirmed off
    display.is_on.return_value = True  # someone turned the display back on
    service.check_schedule()

    assert published_commands(publisher) == [Command.DISPLAY_OFF]


def test_gives_up_resending_after_max_retries(mock_config_repo: MagicMock) -> None:
    clock = FakeClock(23)
    publisher = MagicMock()
    display = MagicMock()
    display.is_on.return_value = True
    service = DisplayScheduleService(
        publisher, mock_config_repo, clock=clock, display_power=display
    )

    for _ in range(MAX_COMMAND_RETRIES + 5):
        service.check_schedule()

    assert published_commands(publisher) == [Command.DISPLAY_OFF] * (MAX_COMMAND_RETRIES + 1)


def _woken_display_service(
    mock_config_repo: MagicMock, clock: FakeClock
) -> tuple[DisplayScheduleService, MagicMock, MagicMock]:
    publisher = MagicMock()
    display = MagicMock()
    display.is_on.return_value = False
    service = DisplayScheduleService(
        publisher, mock_config_repo, clock=clock, display_power=display
    )
    service.check_schedule()  # scheduled off
    service.check_schedule()  # confirmed off
    publisher.reset_mock()
    return service, publisher, display


def test_display_woken_at_night_goes_back_off_after_the_timeout(
    mock_config_repo: MagicMock, schedule_values: dict[str, Any]
) -> None:
    schedule_values["viewer.display_wake_timeout"] = 300
    clock = FakeClock(23)
    service, publisher, display = _woken_display_service(mock_config_repo, clock)

    display.is_on.return_value = True  # a tap woke it
    service.check_schedule()  # first seen on
    clock.set(23, 4)
    service.check_schedule()
    assert published_commands(publisher) == []

    clock.set(23, 5)
    service.check_schedule()
    assert published_commands(publisher) == [Command.DISPLAY_OFF]


def test_wake_timeout_restarts_after_the_display_sleeps_again(
    mock_config_repo: MagicMock, schedule_values: dict[str, Any]
) -> None:
    schedule_values["viewer.display_wake_timeout"] = 300
    clock = FakeClock(23)
    service, publisher, display = _woken_display_service(mock_config_repo, clock)

    display.is_on.return_value = True
    service.check_schedule()
    display.is_on.return_value = False  # turned off by hand at 23:02
    clock.set(23, 2)
    service.check_schedule()
    display.is_on.return_value = True  # woken again at 23:04
    clock.set(23, 4)
    service.check_schedule()
    clock.set(23, 8)
    service.check_schedule()
    assert published_commands(publisher) == []

    clock.set(23, 9)
    service.check_schedule()
    assert published_commands(publisher) == [Command.DISPLAY_OFF]


def test_wake_timeout_zero_leaves_a_woken_display_on(
    mock_config_repo: MagicMock, schedule_values: dict[str, Any]
) -> None:
    schedule_values["viewer.display_wake_timeout"] = "0"
    clock = FakeClock(23)
    service, publisher, display = _woken_display_service(mock_config_repo, clock)

    display.is_on.return_value = True
    for hour in (23, 0, 3, 6):
        clock.now = clock.now.replace(hour=hour)
        service.check_schedule()

    assert published_commands(publisher) == []


def test_wake_timeout_does_not_apply_during_on_hours(mock_config_repo: MagicMock) -> None:
    clock = FakeClock(12)
    publisher = MagicMock()
    display = MagicMock()
    display.is_on.return_value = True
    service = DisplayScheduleService(
        publisher, mock_config_repo, clock=clock, display_power=display
    )

    service.check_schedule()  # scheduled on
    for minute in (10, 30, 50):
        clock.set(12, minute)
        service.check_schedule()

    assert published_commands(publisher) == [Command.DISPLAY_ON]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [(None, 300), ("1800", 1800), (3600.0, 3600), ("junk", 300), (-5, 0)],
)
def test_wake_timeout_seconds_reads_the_setting(
    mock_config_repo: MagicMock, schedule_values: dict[str, Any], raw: object, expected: int
) -> None:
    if raw is not None:
        schedule_values["viewer.display_wake_timeout"] = raw
    service = DisplayScheduleService(MagicMock(), mock_config_repo)
    assert service.wake_timeout_seconds() == expected
