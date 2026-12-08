"""
Wayland Display Power Adapter.

This module provides the concrete implementation of the IDisplayPower port
for Wayland environments, utilizing the `wlr-randr` utility to manage
display power states.

"Off" can mean two things. Switching the output off (``wlr-randr --off``)
also powers down a DSI touch panel, so nothing can wake the screen by touch.
Backlight sleep instead sets the backlight to 0 with ``brightnessctl`` and
leaves the output running: the screen looks off, the backlight (the part
that wears) is off, and taps still arrive so a tap can wake it.
"""

import logging
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path

from picframe.core.events.dto import SystemErrorEvent
from picframe.core.events.interfaces import IEventPublisher
from picframe.core.ports import IDisplayPower

logger = logging.getLogger(__name__)

SLEEP_MODE_AUTO = "auto"
SLEEP_MODE_BACKLIGHT = "backlight"
SLEEP_MODE_OUTPUT = "output"
SLEEP_MODES = (SLEEP_MODE_AUTO, SLEEP_MODE_BACKLIGHT, SLEEP_MODE_OUTPUT)

_BACKLIGHT_CLASS_DIR = Path("/sys/class/backlight")
_BRIGHTNESS_TIMEOUT_SECONDS = 5.0


class WaylandDisplayPower(IDisplayPower):
    """
    Concrete implementation of IDisplayPower for Wayland using wlr-randr.
    Uses ddcutil for external monitor brightness and brightnessctl for internal displays.
    """

    def __init__(
        self,
        display_output: str = "HDMI-A-1",
        is_external: bool | None = None,
        publisher: IEventPublisher | None = None,
        sleep_mode: str = SLEEP_MODE_OUTPUT,
        backlight_probe: Callable[[], bool] | None = None,
    ) -> None:
        """
        Initialize the Wayland display power adapter.

        Args:
            display_output: The name of the Wayland output to control (e.g., 'HDMI-A-1').
            is_external: Whether the display is external (uses ddcutil) or internal
                         (uses brightnessctl). If omitted, this is inferred from
                         the output name.
            publisher: Optional event publisher for broadcasting system errors.
            sleep_mode: How ``turn_off`` blanks the screen: ``"output"``,
                        ``"backlight"`` or ``"auto"`` (see ``set_sleep_mode``).
            backlight_probe: Reports whether a controllable backlight exists;
                             defaults to looking in ``/sys/class/backlight``.
        """
        self._is_on = True
        self._display_output = display_output
        self._is_external_override = is_external is not None
        self.is_external = (
            bool(is_external)
            if is_external is not None
            else self._infer_external_display(display_output)
        )
        self._publisher = publisher
        self._ddc_brightness_supported: bool | None = None
        self._ddc_brightness_unavailable_message: str | None = None
        self._last_brightness_error_signature: str | None = None
        self._sleep_mode = SLEEP_MODE_OUTPUT
        self._backlight_probe = backlight_probe or self._default_backlight_probe
        self._backlight_warning_logged = False
        # How the current "off" was made, and the level to restore on wake.
        self._off_with_backlight = False
        self._restore_brightness: str | None = None
        self.set_sleep_mode(sleep_mode)
        logger.info(
            "WaylandDisplayPower initialized for output: %s, external: %s, sleep mode: %s",
            self._display_output,
            self.is_external,
            self._sleep_mode,
        )

    @staticmethod
    def _infer_external_display(display_output: str) -> bool:
        """Return whether the output normally uses external-monitor brightness."""
        output = str(display_output or "").strip().upper()
        return not output.startswith(("DSI", "EDP", "LVDS"))

    # --- Sleep mode ---------------------------------------------------------

    @staticmethod
    def _default_backlight_probe() -> bool:
        """True when a sysfs backlight exists and brightnessctl can drive it."""
        try:
            has_backlight = any(_BACKLIGHT_CLASS_DIR.iterdir())
        except OSError:
            return False
        return has_backlight and shutil.which("brightnessctl") is not None

    def set_sleep_mode(self, mode: str) -> None:
        """Choose how the next ``turn_off`` blanks the screen."""
        normalized = str(mode or "").strip().lower()
        if normalized not in SLEEP_MODES:
            logger.warning(
                "WaylandDisplayPower: Unknown sleep mode %r; using %r.", mode, SLEEP_MODE_AUTO
            )
            normalized = SLEEP_MODE_AUTO
        if normalized != self._sleep_mode:
            logger.info("WaylandDisplayPower: Sleep mode set to %s.", normalized)
        self._sleep_mode = normalized
        self._backlight_warning_logged = False

    def _backlight_sleep_available(self) -> bool:
        """Whether ``turn_off`` would only turn the backlight off right now."""
        if self._sleep_mode == SLEEP_MODE_OUTPUT:
            return False
        available = not self.is_external and self._backlight_probe()
        if not available and self._sleep_mode == SLEEP_MODE_BACKLIGHT:
            if not self._backlight_warning_logged:
                logger.warning(
                    "WaylandDisplayPower: Backlight sleep was chosen but %s has no "
                    "controllable backlight; switching the output off instead.",
                    self._display_output,
                )
                self._backlight_warning_logged = True
        return available

    def sleeps_with_backlight(self) -> bool:
        """How the screen is blanked now (when off) or would be (when on)."""
        if not self._is_on:
            return self._off_with_backlight
        return self._backlight_sleep_available()

    def _backlight_off(self) -> bool:
        """Remember the backlight level and turn it off. True on success."""
        try:
            current = subprocess.run(
                ["brightnessctl", "get"],
                check=True,
                capture_output=True,
                text=True,
                timeout=_BRIGHTNESS_TIMEOUT_SECONDS,
            ).stdout.strip()
            subprocess.run(
                ["brightnessctl", "--quiet", "set", "0"],
                check=True,
                capture_output=True,
                timeout=_BRIGHTNESS_TIMEOUT_SECONDS,
            )
        except (subprocess.CalledProcessError, FileNotFoundError, subprocess.TimeoutExpired) as exc:
            logger.warning(
                "WaylandDisplayPower: Could not turn the backlight off (%s); "
                "switching the output off instead.",
                self._command_error_details(exc),
            )
            return False
        # A level of 0 would "wake" to a dark screen, so fall back to full.
        self._restore_brightness = current if current.isdigit() and current != "0" else "100%"
        logger.info(
            "WaylandDisplayPower: Backlight turned OFF (was %s); touch stays active.", current
        )
        return True

    def _backlight_on(self) -> bool:
        """Put the remembered backlight level back. True on success."""
        level = self._restore_brightness or "100%"
        try:
            subprocess.run(
                ["brightnessctl", "--quiet", "set", level],
                check=True,
                capture_output=True,
                timeout=_BRIGHTNESS_TIMEOUT_SECONDS,
            )
        except (subprocess.CalledProcessError, FileNotFoundError, subprocess.TimeoutExpired) as exc:
            error_msg = f"Failed to turn the backlight back on. {self._command_error_details(exc)}"
            logger.error("WaylandDisplayPower: %s", error_msg)
            if self._publisher:
                self._publisher.publish(
                    SystemErrorEvent(component="WaylandDisplayPower", message=error_msg)
                )
            return False
        logger.info("WaylandDisplayPower: Backlight turned ON (%s).", level)
        return True

    # --- Power -----------------------------------------------------------------

    def turn_on(self) -> None:
        """Turn the display on: restore the backlight, or switch the output on."""
        if not self._is_on and self._off_with_backlight:
            if self._backlight_on():
                self._is_on = True
                self._off_with_backlight = False
                self._restore_brightness = None
            return
        self._output_on()

    def turn_off(self) -> None:
        """Turn the display off: only the backlight when possible, else the output."""
        if self._backlight_sleep_available() and self._backlight_off():
            self._is_on = False
            self._off_with_backlight = True
            return
        self._output_off()

    def _output_on(self) -> None:
        """Turn the display output on using wlr-randr."""
        try:
            subprocess.run(
                ["wlr-randr", "--output", self._display_output, "--on"],
                check=True,
                capture_output=True,
            )
            self._is_on = True
            logger.info(f"WaylandDisplayPower: Display {self._display_output} turned ON.")
        except subprocess.CalledProcessError as e:
            error_msg = f"Failed to turn display ON: {e.stderr.decode()}"
            logger.error(f"WaylandDisplayPower: {error_msg}")
            if self._publisher:
                self._publisher.publish(
                    SystemErrorEvent(
                        component="WaylandDisplayPower",
                        message=error_msg,
                    )
                )
        except FileNotFoundError:
            error_msg = "wlr-randr not found. Is it installed?"
            logger.error(f"WaylandDisplayPower: {error_msg}")
            if self._publisher:
                self._publisher.publish(
                    SystemErrorEvent(
                        component="WaylandDisplayPower",
                        message=error_msg,
                    )
                )

    def _output_off(self) -> None:
        """Turn the display output off using wlr-randr."""
        try:
            subprocess.run(
                ["wlr-randr", "--output", self._display_output, "--off"],
                check=True,
                capture_output=True,
            )
            self._is_on = False
            self._off_with_backlight = False
            logger.info("WaylandDisplayPower: Display turned OFF.")
        except subprocess.CalledProcessError as e:
            error_msg = f"Failed to turn display OFF: {e.stderr.decode()}"
            logger.error(f"WaylandDisplayPower: {error_msg}")
            if self._publisher:
                self._publisher.publish(
                    SystemErrorEvent(
                        component="WaylandDisplayPower",
                        message=error_msg,
                    )
                )
        except FileNotFoundError:
            error_msg = "wlr-randr not found. Is it installed?"
            logger.error(f"WaylandDisplayPower: {error_msg}")
            if self._publisher:
                self._publisher.publish(
                    SystemErrorEvent(
                        component="WaylandDisplayPower",
                        message=error_msg,
                    )
                )

    def toggle(self) -> None:
        """Toggle the display power state."""
        if self.is_on():
            self.turn_off()
        else:
            self.turn_on()

    def set_brightness(self, value: float) -> None:
        """Set the display brightness (0.0 to 1.0)."""
        percent_int = max(0, min(100, round(value * 100)))

        if self.is_external:
            # Use ddcutil for HDMI/DP monitors
            if not self._ensure_ddc_brightness_supported():
                return
            if self._run_brightness_command(
                ["ddcutil", "setvcp", "10", str(percent_int)],
                "external brightness via ddcutil",
                "ddcutil-setvcp",
                timeout=5.0,
            ):
                self._last_brightness_error_signature = None
                logger.info("Set external monitor brightness to %s%%", percent_int)
            return

        if not self._is_on and self._off_with_backlight:
            # Lighting the backlight now would wake a sleeping screen; apply the
            # new level when it wakes instead.
            self._restore_brightness = f"{percent_int}%"
            logger.info("Display is asleep; brightness %s%% applies when it wakes", percent_int)
            return
        # Use brightnessctl for internal/DSI displays
        if self._run_brightness_command(
            ["brightnessctl", "set", f"{percent_int}%"],
            "internal brightness via brightnessctl",
            "brightnessctl-set",
            timeout=5.0,
        ):
            self._last_brightness_error_signature = None
            logger.info("Set internal display brightness to %s%%", percent_int)

    def get_brightness(self) -> float | None:
        """Read the internal display's brightness (0.0 to 1.0).

        While the screen sleeps with its backlight off this is the level it
        wakes to. External monitors are not read (a DDC read is slow and often
        unsupported), so they report None.
        """
        if self.is_external:
            return None
        if not self._is_on and self._off_with_backlight:
            return self._level_to_fraction(self._restore_brightness)
        try:
            current = subprocess.run(
                ["brightnessctl", "get"],
                check=True,
                capture_output=True,
                text=True,
                timeout=_BRIGHTNESS_TIMEOUT_SECONDS,
            ).stdout.strip()
            maximum = subprocess.run(
                ["brightnessctl", "max"],
                check=True,
                capture_output=True,
                text=True,
                timeout=_BRIGHTNESS_TIMEOUT_SECONDS,
            ).stdout.strip()
        except (subprocess.CalledProcessError, FileNotFoundError, subprocess.TimeoutExpired) as exc:
            logger.warning(
                "WaylandDisplayPower: Could not read the brightness (%s).",
                self._command_error_details(exc),
            )
            return None
        if not (current.isdigit() and maximum.isdigit()) or int(maximum) <= 0:
            return None
        return max(0.0, min(1.0, int(current) / int(maximum)))

    def _level_to_fraction(self, level: str | None) -> float | None:
        """Turn a stored restore level ("62%" or a raw value) into 0.0-1.0."""
        if not level:
            return None
        if level.endswith("%") and level[:-1].isdigit():
            return max(0.0, min(1.0, int(level[:-1]) / 100))
        if level.isdigit():
            try:
                maximum = subprocess.run(
                    ["brightnessctl", "max"],
                    check=True,
                    capture_output=True,
                    text=True,
                    timeout=_BRIGHTNESS_TIMEOUT_SECONDS,
                ).stdout.strip()
            except (
                subprocess.CalledProcessError,
                FileNotFoundError,
                subprocess.TimeoutExpired,
            ):
                return None
            if maximum.isdigit() and int(maximum) > 0:
                return max(0.0, min(1.0, int(level) / int(maximum)))
        return None

    def _ensure_ddc_brightness_supported(self) -> bool:
        """Probe VCP 0x10 once before attempting DDC brightness writes."""
        if self._ddc_brightness_supported is True:
            return True
        if self._ddc_brightness_supported is False:
            self._report_brightness_error(
                self._ddc_brightness_unavailable_message
                or "DDC brightness is not available for this display.",
                "ddcutil-getvcp",
            )
            return False

        try:
            subprocess.run(
                ["ddcutil", "getvcp", "10"],
                check=True,
                capture_output=True,
                timeout=5.0,
            )
        except (subprocess.CalledProcessError, FileNotFoundError, subprocess.TimeoutExpired) as exc:
            self._ddc_brightness_supported = False
            self._ddc_brightness_unavailable_message = (
                "DDC brightness is not available for this display; "
                f"cannot verify VCP 0x10 with ddcutil getvcp 10. {self._command_error_details(exc)}"
            )
            self._report_brightness_error(
                self._ddc_brightness_unavailable_message,
                "ddcutil-getvcp",
            )
            return False

        self._ddc_brightness_supported = True
        return True

    def _run_brightness_command(
        self,
        command: list[str],
        description: str,
        signature: str,
        *,
        timeout: float,
    ) -> bool:
        try:
            subprocess.run(
                command,
                check=True,
                capture_output=True,
                timeout=timeout,
            )
        except (subprocess.CalledProcessError, FileNotFoundError, subprocess.TimeoutExpired) as exc:
            error_msg = f"Failed to set {description}. {self._command_error_details(exc)}"
            self._report_brightness_error(error_msg, signature)
            return False
        return True

    def _report_brightness_error(self, message: str, signature: str) -> None:
        if self._last_brightness_error_signature == signature:
            logger.debug("Suppressing repeated brightness error: %s", message)
            return
        self._last_brightness_error_signature = signature
        logger.error(message)
        if self._publisher:
            self._publisher.publish(
                SystemErrorEvent(
                    component="WaylandDisplayPower",
                    message=message,
                    code="brightness_unavailable",
                )
            )

    @classmethod
    def _command_error_details(
        cls,
        error: subprocess.CalledProcessError | FileNotFoundError | subprocess.TimeoutExpired,
    ) -> str:
        if isinstance(error, FileNotFoundError):
            return f"Command not found: {error.filename or error}."
        if isinstance(error, subprocess.TimeoutExpired):
            details = [
                f"Command timed out after {error.timeout}s: {cls._format_command(error.cmd)}."
            ]
            cls._append_output_details(details, error.output, error.stderr)
            return " ".join(details)

        details = [f"Command exited {error.returncode}: {cls._format_command(error.cmd)}."]
        cls._append_output_details(details, error.stdout, error.stderr)
        return " ".join(details)

    @classmethod
    def _append_output_details(
        cls,
        details: list[str],
        stdout: bytes | str | None,
        stderr: bytes | str | None,
    ) -> None:
        stderr_text = cls._decode_process_output(stderr)
        stdout_text = cls._decode_process_output(stdout)
        if stderr_text:
            details.append(f"stderr: {stderr_text}")
        if stdout_text:
            details.append(f"stdout: {stdout_text}")

    @staticmethod
    def _decode_process_output(output: bytes | str | None) -> str:
        if output is None:
            return ""
        if isinstance(output, bytes):
            return output.decode(errors="replace").strip()
        return str(output).strip()

    @staticmethod
    def _format_command(command: object) -> str:
        if isinstance(command, (list, tuple)):
            return " ".join(str(part) for part in command)
        return str(command)

    def is_on(self) -> bool:
        """
        Check if the display is currently on.

        Returns:
            bool: True if the display is on, False otherwise.
        """
        return self._is_on

    def set_display_output(self, display_output: str) -> None:
        """Retarget future power commands to a different Wayland output."""
        if display_output == self._display_output:
            return
        logger.info(
            "WaylandDisplayPower: Retargeting display output from %s to %s.",
            self._display_output,
            display_output,
        )
        self._display_output = display_output
        if not self._is_external_override:
            self.is_external = self._infer_external_display(display_output)
        self._ddc_brightness_supported = None
        self._ddc_brightness_unavailable_message = None
        self._last_brightness_error_signature = None
