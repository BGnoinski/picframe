"""
Display Schedule Service.

This module provides a background worker that turns the display off and on
at configured local times by publishing ``DISPLAY_OFF`` and ``DISPLAY_ON``
commands. ``DisplayPowerManager`` performs the actual power change and pauses
playback while the display is off.
"""

import logging
import threading
from collections.abc import Callable
from datetime import datetime
from datetime import time as dt_time

from picframe.core.events.dto import Command, CommandEvent
from picframe.core.events.interfaces import IEventPublisher
from picframe.core.ports import IDisplayPower
from picframe.core.repositories.interfaces import IConfigRepository

logger = logging.getLogger(__name__)

# Checks after a scheduled switch that may resend it if the display did not change.
MAX_COMMAND_RETRIES = 5
# Seconds a display woken during the off hours (a tap, the Remote) stays on
# before the schedule turns it off again; 0 leaves it on until the next switch.
DEFAULT_WAKE_TIMEOUT_SECONDS = 300


class DisplayScheduleService:
    """
    Background worker that applies the configured display on/off times.

    Commands are only published when the scheduled state changes, so a manual
    display toggle (Remote, MQTT, GPIO) is respected until the next scheduled
    switch. When the schedule is enabled, the current scheduled state is applied
    once immediately, so a frame started at night turns its display off.

    If a display adapter is given, the next few checks after a scheduled switch
    confirm the display really changed and resend the command if it did not,
    e.g. because the compositor was not ready at boot. Once the display state
    matches, later manual toggles are left alone, except that a display turned
    on during the off hours goes back off after ``viewer.display_wake_timeout``
    seconds (0 disables this).
    """

    def __init__(
        self,
        event_publisher: IEventPublisher,
        config_repository: IConfigRepository,
        clock: Callable[[], datetime] = datetime.now,
        poll_interval: float = 30.0,
        display_power: IDisplayPower | None = None,
    ) -> None:
        """
        Initialize the DisplayScheduleService.

        Args:
            event_publisher: Publisher for display power commands.
            config_repository: The repository to fetch schedule configuration.
            clock: Returns the current local time.
            poll_interval: Seconds between schedule checks.
            display_power: Optional display adapter used to confirm that a
                scheduled switch took effect.
        """
        self._event_publisher = event_publisher
        self._config_repo = config_repository
        self._clock = clock
        self._poll_interval = poll_interval
        self._thread: threading.Thread | None = None
        self._is_running = False
        self._stop_event = threading.Event()
        self._display_power = display_power
        self._scheduled_on: bool | None = None
        self._retries_left = 0
        self._invalid_times: tuple[str, str] | None = None
        # When the display was first seen on during the off hours.
        self._woken_at: datetime | None = None

    def start(self) -> None:
        """Start the background worker thread."""
        if self._is_running:
            return

        self._is_running = True
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._worker_loop, daemon=True, name="DisplayScheduleService"
        )
        self._thread.start()
        logger.info("DisplayScheduleService started.")

    def stop(self) -> None:
        """Stop the background worker thread."""
        if not self._is_running:
            return

        self._is_running = False
        self._stop_event.set()
        if self._thread:
            self._thread.join(timeout=2.0)
        logger.info("DisplayScheduleService stopped.")

    @staticmethod
    def parse_time(value: object) -> dt_time | None:
        """
        Parse an ``HH:MM`` time of day.

        Args:
            value: The configured time string.

        Returns:
            datetime.time | None: The parsed time, or None if invalid.
        """
        try:
            parsed = datetime.strptime(str(value).strip(), "%H:%M")
        except ValueError:
            return None
        return parsed.time()

    @staticmethod
    def is_on_period(now: dt_time, on_time: dt_time, off_time: dt_time) -> bool:
        """
        Check whether the display should be on at a given time of day.

        Args:
            now: The current time of day.
            on_time: The time the display turns on.
            off_time: The time the display turns off.

        Returns:
            bool: True if ``now`` falls in the on period. Equal on and off
                  times mean the display is never switched off.
        """
        if on_time == off_time:
            return True
        if on_time < off_time:
            return on_time <= now < off_time
        # The on period crosses midnight, e.g. on 07:00 and off 01:00.
        return now >= on_time or now < off_time

    def _worker_loop(self) -> None:
        """The main loop for the background worker thread."""
        while self._is_running:
            try:
                self.check_schedule()
            except Exception as e:
                logger.error(f"DisplayScheduleService error: {e}", exc_info=True)
            self._stop_event.wait(self._poll_interval)

    def check_schedule(self) -> None:
        """Publish a display command if the scheduled state has changed."""
        if not self._config_repo.get_app_config_bool("viewer.display_schedule_enabled", False):
            # Forget the last state so re-enabling applies the schedule again.
            self._scheduled_on = None
            self._retries_left = 0
            self._woken_at = None
            return

        on_value = self._config_repo.get_app_config("viewer.display_on_time", "07:00")
        off_value = self._config_repo.get_app_config("viewer.display_off_time", "22:00")
        on_time = self.parse_time(on_value)
        off_time = self.parse_time(off_value)
        if on_time is None or off_time is None:
            invalid = (str(on_value), str(off_value))
            if invalid != self._invalid_times:
                logger.warning(
                    "DisplayScheduleService: Invalid schedule on=%r off=%r; expected HH:MM.",
                    on_value,
                    off_value,
                )
                self._invalid_times = invalid
            return
        self._invalid_times = None

        scheduled_on = self.is_on_period(self._clock().time(), on_time, off_time)
        if scheduled_on == self._scheduled_on:
            self._retry_unconfirmed(scheduled_on)
            self._sleep_after_wake(scheduled_on)
            return

        self._scheduled_on = scheduled_on
        self._retries_left = MAX_COMMAND_RETRIES
        self._woken_at = None
        logger.info(f"DisplayScheduleService: Scheduled display {'on' if scheduled_on else 'off'}.")
        self._publish(scheduled_on)

    def _retry_unconfirmed(self, scheduled_on: bool) -> None:
        """Resend the last scheduled command if the display has not changed yet."""
        if self._display_power is None or self._retries_left <= 0:
            return
        if self._display_power.is_on() == scheduled_on:
            # Confirmed; stop checking so a later manual toggle is respected.
            self._retries_left = 0
            return
        self._retries_left -= 1
        logger.warning(
            f"DisplayScheduleService: Display is still {'off' if scheduled_on else 'on'}; "
            "resending the scheduled command."
        )
        self._publish(scheduled_on)

    def wake_timeout_seconds(self) -> int:
        """Return the configured wake timeout in seconds (0 means disabled)."""
        raw = self._config_repo.get_app_config(
            "viewer.display_wake_timeout", DEFAULT_WAKE_TIMEOUT_SECONDS
        )
        try:
            seconds = int(float(raw))
        except (TypeError, ValueError):
            return DEFAULT_WAKE_TIMEOUT_SECONDS
        return max(0, seconds)

    def _sleep_after_wake(self, scheduled_on: bool) -> None:
        """Turn a display woken during the off hours back off after the timeout."""
        if scheduled_on or self._display_power is None or self._retries_left > 0:
            # On hours, no way to see the display, or the scheduled switch
            # itself is still being confirmed.
            self._woken_at = None
            return
        timeout = self.wake_timeout_seconds()
        if timeout <= 0 or not self._display_power.is_on():
            self._woken_at = None
            return
        now = self._clock()
        if self._woken_at is None:
            self._woken_at = now
            return
        if (now - self._woken_at).total_seconds() < timeout:
            return
        self._woken_at = None
        logger.info(
            "DisplayScheduleService: Display was woken during the off hours; "
            "turning it off again after %s seconds.",
            timeout,
        )
        self._publish(False)

    def _publish(self, scheduled_on: bool) -> None:
        command = Command.DISPLAY_ON if scheduled_on else Command.DISPLAY_OFF
        self._event_publisher.publish(CommandEvent(command=command))
