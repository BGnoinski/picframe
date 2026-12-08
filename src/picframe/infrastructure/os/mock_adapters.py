"""
Mock implementations of the Hardware Abstraction Layer (HAL) ports.

These adapters are used for development and testing on non-target hardware
(e.g., macOS, Windows, or headless CI environments) where physical GPIO
or specific display servers (like Wayland) are unavailable.
"""

import logging
from collections.abc import Callable
from typing import Any

from picframe.core.exceptions import NetworkError
from picframe.core.models.display import OutputInfo, resolve_output_name
from picframe.core.models.network import NetworkStatus, WifiNetwork
from picframe.core.ports import (
    IDisplayOutput,
    IDisplayPower,
    IHardwareInput,
    INetworkManager,
    ISystemManager,
    IThermalSensor,
    IWakeInputListener,
)

logger = logging.getLogger(__name__)


class MockDisplayPower(IDisplayPower):
    """Mock implementation of IDisplayPower."""

    def __init__(self) -> None:
        """Initialize the mock display power state."""
        self._is_on = True
        self._brightness = 1.0
        logger.info("MockDisplayPower initialized.")

    def turn_on(self) -> None:
        """Simulate turning the display on."""
        self._is_on = True
        logger.info("MockDisplayPower: Display turned ON.")

    def turn_off(self) -> None:
        """Simulate turning the display off."""
        self._is_on = False
        logger.info("MockDisplayPower: Display turned OFF.")

    def toggle(self) -> None:
        """Simulate toggling the display power state."""
        self._is_on = not self._is_on
        state = "ON" if self._is_on else "OFF"
        logger.info(f"MockDisplayPower: Display toggled {state}.")

    def set_brightness(self, value: float) -> None:
        """Simulate setting the display brightness."""
        self._brightness = max(0.0, min(1.0, float(value)))
        logger.info(f"MockDisplayPower: Brightness set to {value:.2f}.")

    def get_brightness(self) -> float | None:
        """Report the last simulated brightness (full until one is set)."""
        return self._brightness

    def is_on(self) -> bool:
        """
        Check the simulated display power state.

        Returns:
            bool: True if the simulated display is on, False otherwise.
        """
        return self._is_on

    def set_display_output(self, display_output: str) -> None:
        """Accept display-output retargeting for parity with real adapters."""
        logger.info(f"MockDisplayPower: Display output set to {display_output}.")

    def set_sleep_mode(self, mode: str) -> None:
        """Accept a sleep mode for parity; the mock always switches the output off."""
        logger.info("MockDisplayPower: Sleep mode set to %s.", mode)

    def sleeps_with_backlight(self) -> bool:
        """The mock has no backlight, so touch never stays alive while off."""
        return False


class MockDisplayOutput(IDisplayOutput):
    """Mock implementation of IDisplayOutput: no outputs are known."""

    def list_outputs(self) -> list[OutputInfo]:
        """Report no outputs; the configured name is used unchanged."""
        return []

    def resolve_name(self, configured: str) -> str:
        """Resolve the configured name against an empty output list."""
        return resolve_output_name(configured, [])

    def set_rotation(self, name: str, rotation: int) -> bool:
        """Rotation is not available without a compositor."""
        logger.info("MockDisplayOutput: cannot rotate %s to %s degrees.", name, rotation)
        return False


class MockHardwareInput(IHardwareInput):
    """Mock implementation of IHardwareInput."""

    def __init__(self) -> None:
        """Initialize the mock hardware input."""
        self._is_running = False
        self._callback: Callable[[str, str], None] | None = None
        self.config: dict[str, dict[str, Any]] = {}
        logger.info("MockHardwareInput initialized.")

    def register_callback(self, callback: Callable[[str, str], None]) -> None:
        """Register a callback for simulated hardware events."""
        self._callback = callback
        logger.info("MockHardwareInput: Callback registered.")

    def configure(self, config: dict[str, dict[str, Any]]) -> None:
        """Store simulated hardware input configuration."""
        self.config = config
        logger.info("MockHardwareInput: Configuration updated.")

    def start(self) -> None:
        """Simulate starting hardware input monitoring."""
        self._is_running = True
        logger.info("MockHardwareInput: Monitoring started.")

    def stop(self) -> None:
        """Simulate stopping hardware input monitoring."""
        self._is_running = False
        logger.info("MockHardwareInput: Monitoring stopped.")

    def simulate_event(self, input_id: str, action: str) -> None:
        """
        Simulate a hardware event.

        Args:
            input_id: The ID of the simulated input (e.g., 'button_1').
            action: The simulated action (e.g., 'pressed').
        """
        if self._is_running and self._callback:
            logger.info(f"MockHardwareInput: Simulating event {input_id} -> {action}")
            self._callback(input_id, action)
        elif not self._is_running:
            logger.warning("MockHardwareInput: Cannot simulate event, monitoring is stopped.")
        else:
            logger.warning("MockHardwareInput: Cannot simulate event, no callback registered.")


class MockWakeInputListener(IWakeInputListener):
    """Mock implementation of IWakeInputListener for dev/test environments."""

    def __init__(self) -> None:
        self._is_running = False
        self._callback: Callable[[str], None] | None = None
        logger.info("MockWakeInputListener initialized.")

    def register_callback(self, callback: Callable[[str], None]) -> None:
        """Register a callback for simulated wake events."""
        self._callback = callback
        logger.info("MockWakeInputListener: Callback registered.")

    def start(self) -> None:
        """Simulate starting wake-input monitoring."""
        self._is_running = True
        logger.info("MockWakeInputListener: Monitoring started.")

    def stop(self) -> None:
        """Simulate stopping wake-input monitoring."""
        self._is_running = False
        logger.info("MockWakeInputListener: Monitoring stopped.")

    def capture_touch(self) -> None:
        """Simulate taking the touch screen while the display is dark."""
        logger.info("MockWakeInputListener: Touch captured.")

    def release_touch(self) -> None:
        """Simulate giving the touch screen back."""
        logger.info("MockWakeInputListener: Touch released.")

    def simulate_event(self, input_class: str) -> None:
        """
        Simulate a wake-capable input event.

        Args:
            input_class: The input class ("mouse" or "keyboard").
        """
        if self._is_running and self._callback:
            logger.info("MockWakeInputListener: Simulating %s wake event.", input_class)
            self._callback(input_class)
        elif not self._is_running:
            logger.warning("MockWakeInputListener: Cannot simulate, monitoring stopped.")
        else:
            logger.warning("MockWakeInputListener: Cannot simulate, no callback registered.")


class MockThermalSensor(IThermalSensor):
    """Mock implementation of IThermalSensor."""

    def __init__(self, celsius: float | None = None) -> None:
        """
        Initialize the mock thermal sensor.

        Args:
            celsius: The simulated temperature, or None to report no sensor.
        """
        self.celsius = celsius
        logger.info("MockThermalSensor initialized.")

    def read_celsius(self) -> float | None:
        """
        Read the simulated CPU temperature.

        Returns:
            float | None: The simulated temperature in degrees Celsius.
        """
        return self.celsius


class MockNetworkManager(INetworkManager):
    """Mock implementation of INetworkManager for hosts without nmcli."""

    def __init__(self) -> None:
        """Initialize the mock network manager."""
        logger.info("MockNetworkManager initialized.")

    def status(self) -> NetworkStatus:
        """Report no managed network connection."""
        return NetworkStatus(connected=False)

    def scan_wifi(self) -> list[WifiNetwork]:
        """Report no visible Wi-Fi networks."""
        return []

    def connect_wifi(self, ssid: str, password: str | None = None) -> None:
        """Reject connection attempts on hosts without network management."""
        logger.warning(f"MockNetworkManager: Cannot connect to '{ssid}' (simulated).")
        raise NetworkError("Network management is not available on this host.")


class MockSystemManager(ISystemManager):
    """Mock implementation of ISystemManager."""

    def __init__(self) -> None:
        """Initialize the mock system manager."""
        logger.info("MockSystemManager initialized.")

    def reboot(self) -> None:
        """Simulate a system reboot."""
        logger.warning("MockSystemManager: System reboot requested (simulated).")

    def shutdown(self) -> None:
        """Simulate a system shutdown."""
        logger.warning("MockSystemManager: System shutdown requested (simulated).")

    def picframe_service_status(self) -> str:
        """Report no managed service in mock environments."""
        return "unavailable"

    def restart_picframe_service(self) -> bool:
        """Simulate an unavailable service restart."""
        logger.warning("MockSystemManager: Picframe service restart unavailable (simulated).")
        return False
