"""
Hardware Abstraction Layer (HAL) Ports.

This module defines the interfaces (ports) for interacting with the underlying
operating system and hardware. These interfaces ensure the core application
logic remains decoupled from specific OS implementations (e.g., Wayland, X11, macOS).
"""

from collections.abc import Callable
from typing import Any, Protocol

from picframe.core.models.display import OutputInfo
from picframe.core.models.network import NetworkStatus, WifiNetwork


class INetworkManager(Protocol):
    """
    Interface for inspecting and changing the host network connection.
    """

    def status(self) -> NetworkStatus:
        """
        Report the active network connection.

        Returns:
            NetworkStatus: The current connection state.
        """
        ...

    def scan_wifi(self) -> list[WifiNetwork]:
        """
        List Wi-Fi networks visible to the host.

        Returns:
            list[WifiNetwork]: One entry per SSID, strongest signal first.
        """
        ...

    def connect_wifi(self, ssid: str, password: str | None = None) -> None:
        """
        Connect to a Wi-Fi network, creating a saved connection if needed.

        Args:
            ssid: The network name.
            password: The network password, or None for open networks.

        Raises:
            NetworkError: If the connection could not be activated.
        """
        ...


class IDisplayPower(Protocol):
    """
    Interface for managing the physical display power state.
    """

    def turn_on(self) -> None:
        """Turn the display on."""
        ...

    def turn_off(self) -> None:
        """Turn the display off."""
        ...

    def toggle(self) -> None:
        """Toggle the display power state."""
        ...

    def set_brightness(self, value: float) -> None:
        """
        Set the display brightness.

        Args:
            value: Brightness level between 0.0 and 1.0.
        """
        ...

    def get_brightness(self) -> float | None:
        """
        Read the display brightness.

        Returns:
            float | None: Level between 0.0 and 1.0 (while asleep, the level
            it wakes to), or None when the display cannot report it.
        """
        ...

    def is_on(self) -> bool:
        """
        Check if the display is currently on.

        Returns:
            bool: True if the display is on, False otherwise.
        """
        ...

    def set_display_output(self, display_output: str) -> None:
        """Update the display output targeted by power commands."""
        ...

    def set_sleep_mode(self, mode: str) -> None:
        """
        Choose how ``turn_off`` blanks the screen from the next time it is off.

        Args:
            mode: ``"output"`` switches the output off; ``"backlight"`` only
                  turns the backlight off, which keeps a touch panel alive so
                  a tap can wake the screen; ``"auto"`` picks ``"backlight"``
                  where the display has a controllable backlight.
        """
        ...

    def sleeps_with_backlight(self) -> bool:
        """
        Whether the screen is (when off) or will be (when on) blanked by
        turning only the backlight off, leaving the output and touch alive.
        """
        ...


class IDisplayOutput(Protocol):
    """
    Interface for inspecting the compositor's outputs.
    """

    def list_outputs(self) -> list[OutputInfo]:
        """
        List the outputs the compositor reports.

        Returns:
            list[OutputInfo]: One entry per output; empty when the outputs
                              cannot be read.
        """
        ...

    def resolve_name(self, configured: str) -> str:
        """
        Turn a configured output name (or "auto") into the output to drive.

        Args:
            configured: The ``viewer.display_hdmi`` value.

        Returns:
            str: The output name to use.
        """
        ...

    def set_rotation(self, name: str, rotation: int) -> bool:
        """
        Rotate an output.

        Args:
            name: The output to rotate.
            rotation: 0, 90, 180 or 270 degrees.

        Returns:
            bool: True when the compositor accepted the rotation.
        """
        ...


class IHardwareInput(Protocol):
    """
    Interface for monitoring hardware inputs (e.g., GPIO pins, buttons, PIR sensors).
    """

    def register_callback(self, callback: Callable[[str, str], None]) -> None:
        """
        Register a callback to be invoked when a hardware event occurs.

        Args:
            callback: A function taking (input_id: str, action: str).
                      e.g., callback("next_button", "pressed")
        """
        ...

    def configure(self, config: dict[str, dict[str, Any]]) -> None:
        """Configure monitored inputs."""
        ...

    def start(self) -> None:
        """Start monitoring hardware inputs."""
        ...

    def stop(self) -> None:
        """Stop monitoring hardware inputs."""
        ...


class IWakeInputListener(Protocol):
    """
    Interface for a backend hardware-input listener that wakes the display.

    Unlike ``IHardwareInput`` (which maps user-configured GPIO/PIR inputs to
    commands), this listener is purpose-built to wake the display from the
    "off" state on raw mouse-move / keypress events. It reads input devices
    *independent of any Wayland surface* so it works while the configured
    output is destroyed by ``wlr-randr --off`` (#762).

    The registered callback receives an input-class string ("mouse" or
    "keyboard"); the owning service applies gating and debounce and publishes
    the actual ``CommandEvent``.
    """

    def register_callback(self, callback: Callable[[str], None]) -> None:
        """
        Register a callback invoked when a wake-capable input event occurs.

        Args:
            callback: A function taking an input-class string
                      ("mouse" or "keyboard").
        """
        ...

    def start(self) -> None:
        """Start listening for wake-capable input events."""
        ...

    def stop(self) -> None:
        """Stop listening and release input-device resources."""
        ...

    def capture_touch(self) -> None:
        """
        Take touch screens for this process alone while the screen is dark,
        so a tap only wakes it and never reaches the UI behind the black.
        """
        ...

    def release_touch(self) -> None:
        """
        Give touch screens back to the compositor, once any finger still on
        the glass has lifted.
        """
        ...


class IThermalSensor(Protocol):
    """
    Interface for reading the host CPU temperature.

    Background work such as media transcoding uses this to back off while the
    SoC is hot, so long jobs do not push the board into thermal throttling.
    """

    def read_celsius(self) -> float | None:
        """
        Read the current CPU temperature.

        Returns:
            float | None: Temperature in degrees Celsius, or None when no
                          sensor reading is available.
        """
        ...


class ISystemManager(Protocol):
    """
    Interface for executing system-level commands.
    """

    def reboot(self) -> None:
        """Reboot the host system."""
        ...

    def shutdown(self) -> None:
        """Shut down the host system."""
        ...

    def picframe_service_status(self) -> str:
        """Return active, inactive, or unavailable for picframe.service."""
        ...

    def restart_picframe_service(self) -> bool:
        """Restart picframe.service if it is currently active."""
        ...
