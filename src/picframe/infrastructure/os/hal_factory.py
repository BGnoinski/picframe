"""
Hardware Abstraction Layer (HAL) Factory.

This module provides the factory logic to detect the host operating system
and instantiate the correct concrete adapters for the HAL ports.
"""

import logging
import os
import shutil
import sys
from dataclasses import dataclass, field
from typing import Any

from picframe.core.events.interfaces import IEventPublisher
from picframe.core.models.display import AUTO_OUTPUT, LEGACY_DEFAULT_OUTPUT
from picframe.core.ports import (
    IDisplayOutput,
    IDisplayPower,
    IHardwareInput,
    INetworkManager,
    ISystemManager,
    IThermalSensor,
    IWakeInputListener,
)
from picframe.infrastructure.os.linux_system_manager import LinuxSystemManager
from picframe.infrastructure.os.linux_thermal_sensor import LinuxThermalSensor
from picframe.infrastructure.os.mock_adapters import (
    MockDisplayOutput,
    MockDisplayPower,
    MockHardwareInput,
    MockNetworkManager,
    MockSystemManager,
    MockThermalSensor,
    MockWakeInputListener,
)
from picframe.infrastructure.os.nmcli_network_manager import NmcliNetworkManager
from picframe.infrastructure.os.wayland_output import WaylandDisplayOutput
from picframe.infrastructure.os.wayland_power import WaylandDisplayPower

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class HALAdapters:
    """
    Container for the instantiated HAL adapters.
    """

    display_power: IDisplayPower
    hardware_input: IHardwareInput
    system_manager: ISystemManager
    wake_input: IWakeInputListener | None = None
    thermal_sensor: IThermalSensor | None = None
    network_manager: INetworkManager | None = None
    display_output: IDisplayOutput = field(default_factory=MockDisplayOutput)
    #: The output the display adapters drive, after resolving "auto".
    display_output_name: str = LEGACY_DEFAULT_OUTPUT


class HALFactory:
    """
    Factory for creating OS-specific Hardware Abstraction Layer adapters.
    """

    @staticmethod
    def _is_raspberry_pi() -> bool:
        try:
            with open("/proc/device-tree/model") as f:
                model = f.read().lower()
                return "raspberry pi" in model
        except (FileNotFoundError, PermissionError, OSError):
            return False

    @staticmethod
    def _is_wayland() -> bool:
        return bool(os.environ.get("WAYLAND_DISPLAY"))

    @staticmethod
    def _is_x11() -> bool:
        return bool(os.environ.get("DISPLAY")) and not HALFactory._is_wayland()

    @staticmethod
    def _has_wlr_randr() -> bool:
        return shutil.which("wlr-randr") is not None

    @staticmethod
    def _create_wake_input_listener() -> IWakeInputListener:
        """Pick a wake-input listener: evdev on real Linux, mock otherwise (#762)."""
        if sys.platform.startswith("linux"):
            from picframe.infrastructure.os.evdev_wake_adapter import EvdevWakeAdapter

            if EvdevWakeAdapter.is_available():
                logger.info("HALFactory: evdev input devices found. Injecting EvdevWakeAdapter.")
                return EvdevWakeAdapter()
            logger.info(
                "HALFactory: No readable /dev/input devices (or 'evdev' missing). "
                "Injecting MockWakeInputListener."
            )
        else:
            logger.info("HALFactory: Non-Linux host. Injecting MockWakeInputListener.")
        return MockWakeInputListener()

    @staticmethod
    def _create_thermal_sensor() -> IThermalSensor:
        """Pick a thermal sensor: sysfs thermal zones on Linux, mock otherwise."""
        if sys.platform.startswith("linux") and LinuxThermalSensor.is_available():
            logger.info("HALFactory: Thermal zone found. Injecting LinuxThermalSensor.")
            return LinuxThermalSensor()
        logger.info("HALFactory: No readable thermal zone. Injecting MockThermalSensor.")
        return MockThermalSensor()

    @staticmethod
    def _create_network_manager() -> INetworkManager:
        """Pick a network manager: nmcli on Linux when installed, mock otherwise."""
        if sys.platform.startswith("linux") and NmcliNetworkManager.is_available():
            logger.info("HALFactory: nmcli found. Injecting NmcliNetworkManager.")
            return NmcliNetworkManager()
        logger.info("HALFactory: nmcli not found. Injecting MockNetworkManager.")
        return MockNetworkManager()

    @staticmethod
    def create_adapters(
        display_output: str = AUTO_OUTPUT,
        hardware_input_config: dict[str, dict[str, Any]] | None = None,
        publisher: IEventPublisher | None = None,
    ) -> HALAdapters:
        """
        Detect the host OS and instantiate the appropriate HAL adapters.

        Args:
            display_output: The configured display output (e.g., 'HDMI-A-1'),
                            or 'auto' to pick the output the compositor
                            reports. Used by the display power adapter.
            hardware_input_config: Configuration dictionary for hardware inputs.
            publisher: Optional event publisher for broadcasting system errors.

        Returns:
            HALAdapters: A container holding the concrete implementations
                         for the current operating system.
        """
        os_name = getattr(os, "name", "unknown")
        platform = sys.platform

        logger.info(f"HALFactory: Detecting OS... os.name='{os_name}', sys.platform='{platform}'")

        if platform == "darwin" or platform == "win32":
            logger.info("HALFactory: Non-target OS detected. Injecting Mock Adapters.")
            return HALAdapters(
                display_power=MockDisplayPower(),
                hardware_input=MockHardwareInput(),
                system_manager=MockSystemManager(),
                wake_input=MockWakeInputListener(),
                thermal_sensor=MockThermalSensor(),
                network_manager=MockNetworkManager(),
            )

        # Linux environment detection
        is_rpi = HALFactory._is_raspberry_pi()

        # Refined Display Server Detection
        xdg_session_type = str(os.environ.get("XDG_SESSION_TYPE", "")).lower()
        is_wayland = xdg_session_type == "wayland" or HALFactory._is_wayland()
        is_x11 = xdg_session_type == "x11" or HALFactory._is_x11()

        has_wlr_randr = HALFactory._has_wlr_randr()

        logger.info(
            f"HALFactory: Environment - RPi: {is_rpi}, Wayland: {is_wayland}, "
            f"X11: {is_x11}, wlr-randr: {has_wlr_randr}"
        )

        if is_x11:
            logger.warning(
                "HALFactory: X11 detected. X11 is not supported. Falling back to Mock Adapters."
            )
            return HALAdapters(
                display_power=MockDisplayPower(),
                hardware_input=MockHardwareInput(),
                system_manager=LinuxSystemManager(),
                wake_input=MockWakeInputListener(),
                thermal_sensor=HALFactory._create_thermal_sensor(),
                network_manager=HALFactory._create_network_manager(),
            )

        # Determine Display Output + Power Adapters
        display_power: IDisplayPower
        output_adapter: IDisplayOutput
        if is_wayland and has_wlr_randr:
            logger.info(
                "HALFactory: Wayland and wlr-randr detected. Injecting WaylandDisplayPower."
            )
            output_adapter = WaylandDisplayOutput()
            output_name = output_adapter.resolve_name(display_output)
            display_power = WaylandDisplayPower(display_output=output_name, publisher=publisher)
        else:
            logger.info("HALFactory: Wayland or wlr-randr missing. Injecting MockDisplayPower.")
            output_adapter = MockDisplayOutput()
            output_name = output_adapter.resolve_name(display_output)
            display_power = MockDisplayPower()

        # Determine Hardware Input Adapter
        hardware_input: IHardwareInput
        if is_rpi and hardware_input_config is not None:
            logger.info("HALFactory: Raspberry Pi detected. Injecting RPiGPIOAdapter.")
            from picframe.infrastructure.os.rpi_gpio_adapter import RPiGPIOAdapter

            hardware_input = RPiGPIOAdapter(config=hardware_input_config)
        elif is_rpi:
            logger.warning(
                "HALFactory: Raspberry Pi detected, but no hardware_input_config provided. "
                "Injecting MockHardwareInput."
            )
            hardware_input = MockHardwareInput()
        else:
            logger.info("HALFactory: Generic Linux detected. Injecting MockHardwareInput.")
            hardware_input = MockHardwareInput()

        return HALAdapters(
            display_power=display_power,
            hardware_input=hardware_input,
            system_manager=LinuxSystemManager(),
            wake_input=HALFactory._create_wake_input_listener(),
            thermal_sensor=HALFactory._create_thermal_sensor(),
            network_manager=HALFactory._create_network_manager(),
            display_output=output_adapter,
            display_output_name=output_name,
        )
