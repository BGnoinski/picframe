"""
Read and change the frame's time zone.

The clock and the display on/off schedule follow the host's local time, so a
frame given to someone in another time zone needs a way to change it without a
shell. This wraps ``timedatectl``: ``show -p Timezone --value`` reads the zone,
``list-timezones`` lists the valid ones, and ``set-timezone`` changes the
``/etc/localtime`` symlink through systemd-timedated.

Changing the zone is a privileged call. The installer adds a polkit rule that
lets the picframe user make it without a password; a frame installed before
that rule existed gets :class:`TimeZonePermissionError` until the rule is
added (re-running the installer does it).
"""

import logging
import shutil
import subprocess
import time
from collections.abc import Callable
from typing import Any

logger = logging.getLogger(__name__)

TIMEDATECTL_FALLBACK = "/usr/bin/timedatectl"
_TIMEOUT_SECONDS = 10.0
_PERMISSION_MARKERS = ("interactive authentication required", "access denied", "not authorized")

Runner = Callable[..., subprocess.CompletedProcess[str]]


class TimeZoneError(Exception):
    """The time zone could not be read or changed."""


class InvalidTimeZone(TimeZoneError):
    """The requested zone is not one the system knows."""


class TimeZonePermissionError(TimeZoneError):
    """The picframe user is not allowed to change the time zone."""


class TimeZoneService:
    """Thin wrapper over ``timedatectl`` for the Settings page."""

    def __init__(self, runner: Runner | None = None, timedatectl: str | None = None) -> None:
        self._run: Runner = runner or subprocess.run
        self._timedatectl = timedatectl or shutil.which("timedatectl") or TIMEDATECTL_FALLBACK
        self._zones: list[str] | None = None

    def _call(self, *args: str) -> subprocess.CompletedProcess[str]:
        try:
            return self._run(
                [self._timedatectl, *args],
                check=False,
                capture_output=True,
                text=True,
                timeout=_TIMEOUT_SECONDS,
            )
        except (FileNotFoundError, OSError, subprocess.TimeoutExpired) as exc:
            raise TimeZoneError(f"timedatectl is not available: {exc}") from exc

    def current(self) -> str:
        """Return the system time zone, e.g. ``America/Edmonton``."""
        result = self._call("show", "-p", "Timezone", "--value")
        zone = (result.stdout or "").strip()
        if result.returncode != 0 or not zone:
            raise TimeZoneError(
                f"Could not read the time zone: {(result.stderr or '').strip() or 'no output'}"
            )
        return zone

    def available(self) -> list[str]:
        """Return every zone ``timedatectl`` accepts, cached after the first call."""
        if self._zones is None:
            result = self._call("list-timezones")
            if result.returncode != 0:
                raise TimeZoneError(
                    f"Could not list time zones: {(result.stderr or '').strip() or 'no output'}"
                )
            zones = [line.strip() for line in (result.stdout or "").splitlines() if line.strip()]
            if not zones:
                raise TimeZoneError("Could not list time zones: the list was empty.")
            self._zones = zones
        return list(self._zones)

    def status(self) -> dict[str, Any]:
        """Current zone plus the choices, for the Settings page."""
        return {"timezone": self.current(), "timezones": self.available()}

    def set(self, zone: str) -> str:
        """Change the system time zone. Returns the zone now in effect."""
        zone = (zone or "").strip()
        if zone not in self.available():
            raise InvalidTimeZone(f"Unknown time zone: {zone!r}")
        result = self._call("set-timezone", zone, "--no-ask-password")
        if result.returncode != 0:
            detail = (result.stderr or "").strip() or "no output"
            if any(marker in detail.lower() for marker in _PERMISSION_MARKERS):
                raise TimeZonePermissionError(
                    "This frame is not allowed to change its time zone. Re-run the picframe "
                    "installer to add the permission, or set it with "
                    f"'sudo timedatectl set-timezone {zone}'."
                )
            raise TimeZoneError(f"Could not set the time zone: {detail}")
        # Make this process's local time follow the new zone right away.
        time.tzset()
        logger.warning("Time zone changed to %s.", zone)
        return zone
