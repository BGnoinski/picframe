"""
Linux Thermal Sensor Adapter.

This module provides the `LinuxThermalSensor` class, which implements the
`IThermalSensor` interface by reading the kernel thermal zones under
``/sys/class/thermal``. On Raspberry Pi OS the SoC sensor is exposed as the
``cpu-thermal`` zone; other hosts fall back to the first available zone.
"""

import logging
import os

from picframe.core.ports import IThermalSensor

logger = logging.getLogger(__name__)

THERMAL_ROOT = "/sys/class/thermal"
PREFERRED_ZONE_TYPES = ("cpu-thermal", "x86_pkg_temp")


class LinuxThermalSensor(IThermalSensor):
    """
    Implementation of IThermalSensor for Linux systems.
    """

    def __init__(self, thermal_root: str = THERMAL_ROOT) -> None:
        """
        Initialize the LinuxThermalSensor.

        Args:
            thermal_root: The sysfs directory containing ``thermal_zone*`` entries.
        """
        self._temp_path = self._select_zone_temp_path(thermal_root)
        self._last_error: str | None = None
        if self._temp_path:
            logger.info(f"LinuxThermalSensor initialized using {self._temp_path}.")
        else:
            logger.warning("LinuxThermalSensor: No readable thermal zone found.")

    @staticmethod
    def is_available(thermal_root: str = THERMAL_ROOT) -> bool:
        """Probe whether a readable thermal zone exists."""
        return LinuxThermalSensor._select_zone_temp_path(thermal_root) is not None

    @staticmethod
    def _select_zone_temp_path(thermal_root: str) -> str | None:
        """Return the temp file of the preferred zone, or the first readable one."""
        try:
            names = os.listdir(thermal_root)
        except OSError:
            return None

        zones = sorted(name for name in names if name.startswith("thermal_zone"))

        fallback: str | None = None
        for zone in zones:
            temp_path = os.path.join(thermal_root, zone, "temp")
            if not os.access(temp_path, os.R_OK):
                continue
            try:
                with open(os.path.join(thermal_root, zone, "type")) as f:
                    zone_type = f.read().strip()
            except OSError:
                zone_type = ""
            if zone_type in PREFERRED_ZONE_TYPES:
                return temp_path
            if fallback is None:
                fallback = temp_path
        return fallback

    def read_celsius(self) -> float | None:
        """
        Read the current CPU temperature.

        Returns:
            float | None: Temperature in degrees Celsius, or None when the
                          sensor cannot be read.
        """
        if not self._temp_path:
            return None
        try:
            with open(self._temp_path) as f:
                # sysfs reports millidegrees Celsius.
                celsius = int(f.read().strip()) / 1000.0
        except (OSError, ValueError) as e:
            # Callers poll every second, so only log when the error changes.
            if str(e) != self._last_error:
                logger.warning(f"LinuxThermalSensor: Could not read {self._temp_path}: {e}")
                self._last_error = str(e)
            return None
        self._last_error = None
        return celsius
