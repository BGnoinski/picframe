"""
Tests for the Hardware Abstraction Layer (HAL) Factory.
"""

import sys
from typing import Any
from unittest.mock import patch

from picframe.infrastructure.os.hal_factory import HALFactory
from picframe.infrastructure.os.mock_adapters import (
    MockDisplayPower,
    MockHardwareInput,
    MockNetworkManager,
    MockSystemManager,
    MockThermalSensor,
    MockWakeInputListener,
)


def test_hal_factory_darwin() -> None:
    """Test that the HAL factory injects mock adapters on macOS."""
    with patch.object(sys, "platform", "darwin"):
        adapters = HALFactory.create_adapters()

        assert isinstance(adapters.display_power, MockDisplayPower)
        assert isinstance(adapters.hardware_input, MockHardwareInput)
        assert isinstance(adapters.system_manager, MockSystemManager)
        assert isinstance(adapters.wake_input, MockWakeInputListener)
        assert isinstance(adapters.thermal_sensor, MockThermalSensor)
        assert isinstance(adapters.network_manager, MockNetworkManager)


@patch("picframe.infrastructure.os.hal_factory.NmcliNetworkManager.is_available", return_value=True)
def test_hal_factory_linux_injects_nmcli_network_manager(mock_available: Any) -> None:
    """Test that the HAL factory injects the nmcli network manager on Linux."""
    from picframe.infrastructure.os.nmcli_network_manager import NmcliNetworkManager

    with patch.object(sys, "platform", "linux"):
        assert isinstance(HALFactory._create_network_manager(), NmcliNetworkManager)


@patch(
    "picframe.infrastructure.os.hal_factory.NmcliNetworkManager.is_available", return_value=False
)
def test_hal_factory_linux_falls_back_to_mock_network_manager(mock_available: Any) -> None:
    """Test that the HAL factory falls back to the mock network manager without nmcli."""
    with patch.object(sys, "platform", "linux"):
        assert isinstance(HALFactory._create_network_manager(), MockNetworkManager)


def test_hal_factory_win32() -> None:
    """Test that the HAL factory injects mock adapters on Windows."""
    with patch.object(sys, "platform", "win32"):
        adapters = HALFactory.create_adapters()

        assert isinstance(adapters.display_power, MockDisplayPower)
        assert isinstance(adapters.hardware_input, MockHardwareInput)
        assert isinstance(adapters.system_manager, MockSystemManager)
        assert isinstance(adapters.wake_input, MockWakeInputListener)
        assert isinstance(adapters.thermal_sensor, MockThermalSensor)


@patch("picframe.infrastructure.os.hal_factory.LinuxThermalSensor.is_available", return_value=True)
def test_hal_factory_linux_injects_thermal_sensor_when_zone_readable(mock_available: Any) -> None:
    """Test that the HAL factory injects the sysfs thermal sensor on Linux."""
    from picframe.infrastructure.os.linux_thermal_sensor import LinuxThermalSensor

    with patch.object(sys, "platform", "linux"):
        assert isinstance(HALFactory._create_thermal_sensor(), LinuxThermalSensor)


@patch("picframe.infrastructure.os.hal_factory.LinuxThermalSensor.is_available", return_value=False)
def test_hal_factory_linux_falls_back_to_mock_thermal_sensor(mock_available: Any) -> None:
    """Test that the HAL factory falls back to the mock sensor without thermal zones."""
    with patch.object(sys, "platform", "linux"):
        assert isinstance(HALFactory._create_thermal_sensor(), MockThermalSensor)


@patch("picframe.infrastructure.os.hal_factory.HALFactory._is_raspberry_pi", return_value=True)
@patch("picframe.infrastructure.os.hal_factory.HALFactory._is_wayland", return_value=True)
@patch("picframe.infrastructure.os.hal_factory.HALFactory._is_x11", return_value=False)
@patch("picframe.infrastructure.os.hal_factory.HALFactory._has_wlr_randr", return_value=True)
def test_hal_factory_rpi_wayland_with_config(
    mock_wlr: Any, mock_x11: Any, mock_wayland: Any, mock_rpi: Any
) -> None:
    """Test the HAL factory injects correct adapters for RPi on Wayland with config."""
    from picframe.infrastructure.os.linux_system_manager import LinuxSystemManager
    from picframe.infrastructure.os.rpi_gpio_adapter import RPiGPIOAdapter
    from picframe.infrastructure.os.wayland_power import WaylandDisplayPower

    with patch.object(sys, "platform", "linux"):
        config = {"btn1": {"type": "button", "pin": 17}}
        adapters = HALFactory.create_adapters(hardware_input_config=config)

        assert isinstance(adapters.display_power, WaylandDisplayPower)
        assert isinstance(adapters.hardware_input, RPiGPIOAdapter)
        assert isinstance(adapters.system_manager, LinuxSystemManager)
        assert adapters.wake_input is not None


@patch("picframe.infrastructure.os.hal_factory.HALFactory._is_raspberry_pi", return_value=True)
@patch("picframe.infrastructure.os.hal_factory.HALFactory._is_wayland", return_value=True)
@patch("picframe.infrastructure.os.hal_factory.HALFactory._is_x11", return_value=False)
@patch("picframe.infrastructure.os.hal_factory.HALFactory._has_wlr_randr", return_value=True)
def test_hal_factory_rpi_wayland_no_config(
    mock_wlr: Any, mock_x11: Any, mock_wayland: Any, mock_rpi: Any
) -> None:
    """Test that the HAL factory falls back to MockHardwareInput if config is missing on RPi."""
    from picframe.infrastructure.os.linux_system_manager import LinuxSystemManager
    from picframe.infrastructure.os.wayland_power import WaylandDisplayPower

    with patch.object(sys, "platform", "linux"):
        adapters = HALFactory.create_adapters()

        assert isinstance(adapters.display_power, WaylandDisplayPower)
        assert isinstance(adapters.hardware_input, MockHardwareInput)
        assert isinstance(adapters.system_manager, LinuxSystemManager)


@patch("picframe.infrastructure.os.hal_factory.HALFactory._is_raspberry_pi", return_value=False)
@patch("picframe.infrastructure.os.hal_factory.HALFactory._is_wayland", return_value=True)
@patch("picframe.infrastructure.os.hal_factory.HALFactory._is_x11", return_value=False)
@patch("picframe.infrastructure.os.hal_factory.HALFactory._has_wlr_randr", return_value=False)
def test_hal_factory_generic_linux_wayland_no_wlr(
    mock_wlr: Any, mock_x11: Any, mock_wayland: Any, mock_rpi: Any
) -> None:
    """Test that the HAL factory falls back to MockDisplayPower if wlr-randr is missing."""
    from picframe.infrastructure.os.linux_system_manager import LinuxSystemManager

    with patch.object(sys, "platform", "linux"):
        adapters = HALFactory.create_adapters()

        assert isinstance(adapters.display_power, MockDisplayPower)
        assert isinstance(adapters.hardware_input, MockHardwareInput)
        assert isinstance(adapters.system_manager, LinuxSystemManager)


@patch("picframe.infrastructure.os.hal_factory.HALFactory._is_raspberry_pi", return_value=False)
@patch("picframe.infrastructure.os.hal_factory.HALFactory._is_wayland", return_value=False)
@patch("picframe.infrastructure.os.hal_factory.HALFactory._is_x11", return_value=True)
@patch("picframe.infrastructure.os.hal_factory.HALFactory._has_wlr_randr", return_value=False)
def test_hal_factory_x11_fallback(
    mock_wlr: Any, mock_x11: Any, mock_wayland: Any, mock_rpi: Any
) -> None:
    """Test that the HAL factory falls back to Mock adapters on X11."""
    from picframe.infrastructure.os.linux_system_manager import LinuxSystemManager

    with patch.object(sys, "platform", "linux"):
        adapters = HALFactory.create_adapters()

        assert isinstance(adapters.display_power, MockDisplayPower)
        assert isinstance(adapters.hardware_input, MockHardwareInput)
        assert isinstance(adapters.system_manager, LinuxSystemManager)


def test_is_raspberry_pi_detection() -> None:
    """Test the Raspberry Pi hardware detection logic."""
    from unittest.mock import mock_open

    # Test positive case
    with patch("builtins.open", mock_open(read_data="Raspberry Pi 4 Model B Rev 1.2")):
        assert HALFactory._is_raspberry_pi() is True

    # Test negative case
    with patch("builtins.open", mock_open(read_data="Generic x86 PC")):
        assert HALFactory._is_raspberry_pi() is False

    # Test file not found (e.g., standard Ubuntu VM)
    with patch("builtins.open", side_effect=FileNotFoundError):
        assert HALFactory._is_raspberry_pi() is False


@patch(
    "picframe.infrastructure.os.evdev_wake_adapter.EvdevWakeAdapter.is_available",
    return_value=True,
)
def test_create_wake_input_listener_uses_evdev_when_available(
    mock_available: Any,
) -> None:
    """On Linux with readable input devices, the factory injects EvdevWakeAdapter."""
    from picframe.infrastructure.os.evdev_wake_adapter import EvdevWakeAdapter

    with patch.object(sys, "platform", "linux"):
        listener = HALFactory._create_wake_input_listener()
        assert isinstance(listener, EvdevWakeAdapter)


@patch(
    "picframe.infrastructure.os.evdev_wake_adapter.EvdevWakeAdapter.is_available",
    return_value=False,
)
def test_create_wake_input_listener_falls_back_to_mock(mock_available: Any) -> None:
    """On Linux without readable input devices, the factory injects the mock."""
    with patch.object(sys, "platform", "linux"):
        listener = HALFactory._create_wake_input_listener()
        assert isinstance(listener, MockWakeInputListener)


def test_create_wake_input_listener_mock_on_non_linux() -> None:
    """On non-Linux hosts the factory always injects the mock listener."""
    with patch.object(sys, "platform", "darwin"):
        listener = HALFactory._create_wake_input_listener()
        assert isinstance(listener, MockWakeInputListener)


@patch("picframe.infrastructure.os.hal_factory.HALFactory._is_raspberry_pi", return_value=False)
@patch("picframe.infrastructure.os.hal_factory.HALFactory._is_wayland", return_value=True)
@patch("picframe.infrastructure.os.hal_factory.HALFactory._is_x11", return_value=False)
@patch("picframe.infrastructure.os.hal_factory.HALFactory._has_wlr_randr", return_value=True)
@patch(
    "picframe.infrastructure.os.hal_factory.WaylandDisplayOutput.resolve_name",
    return_value="DSI-2",
)
def test_hal_factory_wayland_drives_the_resolved_output(
    mock_resolve: Any, mock_wlr: Any, mock_x11: Any, mock_wayland: Any, mock_rpi: Any
) -> None:
    """The display power adapter targets the output "auto" resolved to."""
    from picframe.infrastructure.os.wayland_output import WaylandDisplayOutput
    from picframe.infrastructure.os.wayland_power import WaylandDisplayPower

    with (
        patch.object(sys, "platform", "linux"),
        patch.dict("os.environ", {"XDG_SESSION_TYPE": "wayland"}),
    ):
        adapters = HALFactory.create_adapters(display_output="auto")

    mock_resolve.assert_called_once_with("auto")
    assert isinstance(adapters.display_output, WaylandDisplayOutput)
    assert adapters.display_output_name == "DSI-2"
    assert isinstance(adapters.display_power, WaylandDisplayPower)
    assert adapters.display_power._display_output == "DSI-2"


def test_hal_factory_mock_platform_uses_the_mock_output_adapter() -> None:
    """Mock platforms report no outputs; the default name stays HDMI-A-1."""
    from picframe.infrastructure.os.mock_adapters import MockDisplayOutput

    with patch.object(sys, "platform", "darwin"):
        adapters = HALFactory.create_adapters(display_output="HDMI-A-2")

    assert isinstance(adapters.display_output, MockDisplayOutput)
    assert adapters.display_output.resolve_name("HDMI-A-2") == "HDMI-A-2"
    assert adapters.display_output.resolve_name("auto") == "HDMI-A-1"
