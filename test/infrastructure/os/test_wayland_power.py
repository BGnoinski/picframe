"""
Tests for the WaylandDisplayPower adapter.
"""

import subprocess
from typing import Any
from unittest.mock import MagicMock, call, patch

import pytest

from picframe.core.events.dto import SystemErrorEvent
from picframe.infrastructure.os.wayland_power import WaylandDisplayPower


def test_wayland_power_initialization() -> None:
    """Test that the adapter initializes with the correct default output."""
    adapter = WaylandDisplayPower()
    assert adapter._display_output == "HDMI-A-1"
    assert adapter.is_on() is True

    adapter_custom = WaylandDisplayPower(display_output="DSI-1")
    assert adapter_custom._display_output == "DSI-1"
    assert adapter_custom.is_external is False


def test_wayland_power_can_retarget_display_output() -> None:
    adapter = WaylandDisplayPower(display_output="HDMI-A-1")

    adapter.set_display_output("HDMI-A-2")

    assert adapter._display_output == "HDMI-A-2"


def test_wayland_power_retarget_infers_internal_display() -> None:
    adapter = WaylandDisplayPower(display_output="HDMI-A-1")

    adapter.set_display_output("DSI-1")

    assert adapter._display_output == "DSI-1"
    assert adapter.is_external is False


@patch("subprocess.run")
def test_wayland_power_turn_on(mock_run: Any) -> None:
    """Test that turn_on executes the correct wlr-randr command."""
    adapter = WaylandDisplayPower(display_output="HDMI-A-1")
    adapter._is_on = False  # Force state to off

    adapter.turn_on()

    mock_run.assert_called_once_with(
        ["wlr-randr", "--output", "HDMI-A-1", "--on"],
        check=True,
        capture_output=True,
    )
    assert adapter.is_on() is True


@patch("subprocess.run")
def test_wayland_power_turn_off(mock_run: Any) -> None:
    """Test that turn_off executes the correct wlr-randr command."""
    adapter = WaylandDisplayPower(display_output="HDMI-A-1")

    adapter.turn_off()

    mock_run.assert_called_once_with(
        ["wlr-randr", "--output", "HDMI-A-1", "--off"],
        check=True,
        capture_output=True,
    )
    assert adapter.is_on() is False


@patch("subprocess.run")
def test_wayland_power_toggle(mock_run: Any) -> None:
    """Test that toggle switches the state and calls the correct command."""
    adapter = WaylandDisplayPower(display_output="HDMI-A-1")

    # Initially ON, toggle should turn OFF
    adapter.toggle()
    mock_run.assert_called_with(
        ["wlr-randr", "--output", "HDMI-A-1", "--off"],
        check=True,
        capture_output=True,
    )
    assert adapter.is_on() is False

    # Now OFF, toggle should turn ON
    adapter.toggle()
    mock_run.assert_called_with(
        ["wlr-randr", "--output", "HDMI-A-1", "--on"],
        check=True,
        capture_output=True,
    )
    assert adapter.is_on() is True


@patch("subprocess.run")
def test_wayland_power_handles_subprocess_error(mock_run: Any) -> None:
    """Test that wlr-randr execution errors publish an event."""
    mock_run.side_effect = subprocess.CalledProcessError(
        returncode=1, cmd="wlr-randr", stderr=b"Error"
    )
    mock_publisher = MagicMock()
    adapter = WaylandDisplayPower(publisher=mock_publisher)

    # Should not raise an exception
    adapter.turn_off()
    # State should remain unchanged if the command failed
    assert adapter.is_on() is True

    # Verify event was published
    mock_publisher.publish.assert_called_once()
    event = mock_publisher.publish.call_args[0][0]
    assert isinstance(event, SystemErrorEvent)
    assert event.component == "WaylandDisplayPower"
    assert "Failed to turn display OFF" in event.message


@patch("subprocess.run")
def test_wayland_power_handles_file_not_found(mock_run: Any) -> None:
    """Test that the adapter handles missing wlr-randr gracefully and publishes an event."""
    mock_run.side_effect = FileNotFoundError()
    mock_publisher = MagicMock()
    adapter = WaylandDisplayPower(publisher=mock_publisher)

    # Should not raise an exception
    adapter.turn_off()
    # State should remain unchanged if the command failed
    assert adapter.is_on() is True

    # Verify event was published
    mock_publisher.publish.assert_called_once()
    event = mock_publisher.publish.call_args[0][0]
    assert isinstance(event, SystemErrorEvent)
    assert event.component == "WaylandDisplayPower"
    assert "wlr-randr not found" in event.message


@patch("subprocess.run")
def test_wayland_power_external_brightness_probes_ddc_once(mock_run: Any) -> None:
    adapter = WaylandDisplayPower(display_output="HDMI-A-1")

    adapter.set_brightness(0.81)
    adapter.set_brightness(0.5)

    assert mock_run.call_args_list == [
        call(["ddcutil", "getvcp", "10"], check=True, capture_output=True, timeout=5.0),
        call(["ddcutil", "setvcp", "10", "81"], check=True, capture_output=True, timeout=5.0),
        call(["ddcutil", "setvcp", "10", "50"], check=True, capture_output=True, timeout=5.0),
    ]


@patch("subprocess.run")
def test_wayland_power_ddc_probe_failure_reports_command_output_once(
    mock_run: Any,
) -> None:
    mock_run.side_effect = subprocess.CalledProcessError(
        returncode=1,
        cmd=["ddcutil", "getvcp", "10"],
        output=b"Display 1",
        stderr=b"DDC communication failed",
    )
    mock_publisher = MagicMock()
    adapter = WaylandDisplayPower(display_output="HDMI-A-1", publisher=mock_publisher)

    adapter.set_brightness(0.81)
    adapter.set_brightness(0.5)

    mock_run.assert_called_once_with(
        ["ddcutil", "getvcp", "10"],
        check=True,
        capture_output=True,
        timeout=5.0,
    )
    mock_publisher.publish.assert_called_once()
    event = mock_publisher.publish.call_args.args[0]
    assert isinstance(event, SystemErrorEvent)
    assert event.component == "WaylandDisplayPower"
    assert event.code == "brightness_unavailable"
    assert "cannot verify VCP 0x10" in event.message
    assert "DDC communication failed" in event.message
    assert "Display 1" in event.message


@patch("subprocess.run")
def test_wayland_power_external_brightness_failure_reports_stderr(
    mock_run: Any,
) -> None:
    mock_run.side_effect = [
        subprocess.CompletedProcess(["ddcutil", "getvcp", "10"], 0),
        subprocess.CalledProcessError(
            returncode=1,
            cmd=["ddcutil", "setvcp", "10", "81"],
            stderr=b"Value out of range",
        ),
    ]
    mock_publisher = MagicMock()
    adapter = WaylandDisplayPower(display_output="HDMI-A-1", publisher=mock_publisher)

    adapter.set_brightness(0.81)

    mock_publisher.publish.assert_called_once()
    event = mock_publisher.publish.call_args.args[0]
    assert isinstance(event, SystemErrorEvent)
    assert "Failed to set external brightness via ddcutil" in event.message
    assert "Value out of range" in event.message


@patch("subprocess.run")
def test_wayland_power_internal_brightness_uses_brightnessctl(mock_run: Any) -> None:
    adapter = WaylandDisplayPower(display_output="DSI-1")

    adapter.set_brightness(0.81)

    mock_run.assert_called_once_with(
        ["brightnessctl", "set", "81%"],
        check=True,
        capture_output=True,
        timeout=5.0,
    )


# -- backlight sleep (a tap can wake the screen) ------------------------------


class _Commands:
    """Fake subprocess.run: records commands, answers brightnessctl get."""

    def __init__(
        self, current: str = "2\n", fail: set[str] | None = None, maximum: str = "31\n"
    ) -> None:
        self.calls: list[list[str]] = []
        self.current = current
        self.maximum = maximum
        self.fail = fail or set()

    def __call__(self, cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[Any]:
        self.calls.append(list(cmd))
        joined = " ".join(cmd)
        for needle in self.fail:
            if needle in joined:
                raise subprocess.CalledProcessError(1, cmd, output=b"", stderr=b"denied")
        stdout: Any = b""
        if cmd[:2] == ["brightnessctl", "get"]:
            stdout = self.current
        elif cmd[:2] == ["brightnessctl", "max"]:
            stdout = self.maximum
        return subprocess.CompletedProcess(cmd, 0, stdout=stdout, stderr=b"")


def _backlight_adapter(
    mode: str = "auto", output: str = "DSI-2", has_backlight: bool = True
) -> WaylandDisplayPower:
    return WaylandDisplayPower(
        display_output=output, sleep_mode=mode, backlight_probe=lambda: has_backlight
    )


def test_backlight_sleep_turns_only_the_backlight_off_and_restores_it() -> None:
    commands = _Commands(current="2\n")
    adapter = _backlight_adapter()
    assert adapter.sleeps_with_backlight() is True

    with patch("subprocess.run", side_effect=commands):
        adapter.turn_off()
        assert adapter.is_on() is False
        assert adapter.sleeps_with_backlight() is True
        adapter.turn_on()

    assert commands.calls == [
        ["brightnessctl", "get"],
        ["brightnessctl", "--quiet", "set", "0"],
        ["brightnessctl", "--quiet", "set", "2"],
    ]
    assert not any(call[0] == "wlr-randr" for call in commands.calls)
    assert adapter.is_on() is True


def test_backlight_sleep_never_wakes_to_a_zero_backlight() -> None:
    commands = _Commands(current="0\n")
    adapter = _backlight_adapter()

    with patch("subprocess.run", side_effect=commands):
        adapter.turn_off()
        adapter.turn_on()

    assert commands.calls[-1] == ["brightnessctl", "--quiet", "set", "100%"]


def test_brightness_change_while_asleep_applies_on_wake() -> None:
    commands = _Commands(current="20\n")
    adapter = _backlight_adapter()

    with patch("subprocess.run", side_effect=commands):
        adapter.turn_off()
        adapter.set_brightness(0.5)
        assert ["brightnessctl", "set", "50%"] not in commands.calls
        adapter.turn_on()

    assert commands.calls[-1] == ["brightnessctl", "--quiet", "set", "50%"]


def test_output_mode_switches_the_output_off() -> None:
    commands = _Commands()
    adapter = _backlight_adapter(mode="output")
    assert adapter.sleeps_with_backlight() is False

    with patch("subprocess.run", side_effect=commands):
        adapter.turn_off()

    assert commands.calls == [["wlr-randr", "--output", "DSI-2", "--off"]]
    assert adapter.sleeps_with_backlight() is False


def test_auto_mode_uses_the_output_without_a_backlight_or_on_hdmi() -> None:
    assert _backlight_adapter(has_backlight=False).sleeps_with_backlight() is False
    assert _backlight_adapter(output="HDMI-A-1").sleeps_with_backlight() is False


def test_backlight_mode_falls_back_to_the_output_without_a_backlight() -> None:
    commands = _Commands()
    adapter = _backlight_adapter(mode="backlight", has_backlight=False)

    with patch("subprocess.run", side_effect=commands):
        adapter.turn_off()

    assert commands.calls == [["wlr-randr", "--output", "DSI-2", "--off"]]


def test_backlight_failure_falls_back_to_switching_the_output_off() -> None:
    commands = _Commands(fail={"set 0"})
    adapter = _backlight_adapter()

    with patch("subprocess.run", side_effect=commands):
        adapter.turn_off()

    assert commands.calls[-1] == ["wlr-randr", "--output", "DSI-2", "--off"]
    assert adapter.is_on() is False
    assert adapter.sleeps_with_backlight() is False


def test_waking_an_output_sleep_uses_wlr_randr_even_after_a_mode_change() -> None:
    commands = _Commands()
    adapter = _backlight_adapter(mode="output")

    with patch("subprocess.run", side_effect=commands):
        adapter.turn_off()
        adapter.set_sleep_mode("backlight")
        adapter.turn_on()

    assert commands.calls[-1] == ["wlr-randr", "--output", "DSI-2", "--on"]
    assert adapter.sleeps_with_backlight() is True


def test_failed_backlight_restore_reports_and_stays_off() -> None:
    commands = _Commands(fail={"set 2"})
    publisher = MagicMock()
    adapter = WaylandDisplayPower(
        display_output="DSI-2",
        sleep_mode="auto",
        backlight_probe=lambda: True,
        publisher=publisher,
    )

    with patch("subprocess.run", side_effect=commands):
        adapter.turn_off()
        adapter.turn_on()

    assert adapter.is_on() is False
    event = publisher.publish.call_args.args[0]
    assert isinstance(event, SystemErrorEvent)
    assert "backlight" in event.message


def test_unknown_sleep_mode_means_auto() -> None:
    adapter = _backlight_adapter(mode="sideways")

    assert adapter._sleep_mode == "auto"
    assert adapter.sleeps_with_backlight() is True


def test_get_brightness_reads_the_backlight_as_a_fraction() -> None:
    commands = _Commands(current="2\n", maximum="31\n")
    adapter = _backlight_adapter()

    with patch("subprocess.run", side_effect=commands):
        level = adapter.get_brightness()

    assert level == pytest.approx(2 / 31)


def test_get_brightness_while_asleep_reports_the_wake_level() -> None:
    commands = _Commands(current="2\n", maximum="31\n")
    adapter = _backlight_adapter()

    with patch("subprocess.run", side_effect=commands):
        adapter.turn_off()
        asleep = adapter.get_brightness()
        adapter.set_brightness(0.5)
        after_change = adapter.get_brightness()

    assert asleep == pytest.approx(2 / 31)
    assert after_change == pytest.approx(0.5)
    # Reading never lights the sleeping backlight.
    assert ["brightnessctl", "--quiet", "set", "2"] not in commands.calls


def test_get_brightness_is_unknown_for_external_or_failing_displays() -> None:
    external = WaylandDisplayPower(display_output="HDMI-A-1", is_external=True)
    assert external.get_brightness() is None

    commands = _Commands(fail={"brightnessctl get"})
    adapter = _backlight_adapter()
    with patch("subprocess.run", side_effect=commands):
        assert adapter.get_brightness() is None

    garbage = _Commands(current="n/a\n")
    with patch("subprocess.run", side_effect=garbage):
        assert adapter.get_brightness() is None
