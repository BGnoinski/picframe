"""Tests for the Linux sysfs thermal sensor adapter."""

import logging
from pathlib import Path
from typing import Any

from picframe.infrastructure.os.linux_thermal_sensor import LinuxThermalSensor


def _make_zone(root: Path, name: str, zone_type: str, millidegrees: str) -> Path:
    zone = root / name
    zone.mkdir()
    (zone / "type").write_text(f"{zone_type}\n")
    (zone / "temp").write_text(f"{millidegrees}\n")
    return zone


def test_read_celsius_converts_millidegrees(tmp_path: Path) -> None:
    _make_zone(tmp_path, "thermal_zone0", "cpu-thermal", "52350")

    sensor = LinuxThermalSensor(thermal_root=str(tmp_path))

    assert sensor.read_celsius() == 52.35


def test_prefers_cpu_thermal_zone_over_first_zone(tmp_path: Path) -> None:
    _make_zone(tmp_path, "thermal_zone0", "acpitz", "27800")
    _make_zone(tmp_path, "thermal_zone1", "cpu-thermal", "61000")

    sensor = LinuxThermalSensor(thermal_root=str(tmp_path))

    assert sensor.read_celsius() == 61.0


def test_falls_back_to_first_readable_zone(tmp_path: Path) -> None:
    _make_zone(tmp_path, "thermal_zone0", "acpitz", "27800")
    _make_zone(tmp_path, "thermal_zone1", "iwlwifi_1", "41000")

    sensor = LinuxThermalSensor(thermal_root=str(tmp_path))

    assert sensor.read_celsius() == 27.8


def test_is_available_false_without_thermal_zones(tmp_path: Path) -> None:
    assert LinuxThermalSensor.is_available(thermal_root=str(tmp_path)) is False
    assert LinuxThermalSensor.is_available(thermal_root=str(tmp_path / "missing")) is False


def test_is_available_true_with_readable_zone(tmp_path: Path) -> None:
    _make_zone(tmp_path, "thermal_zone0", "cpu-thermal", "45000")

    assert LinuxThermalSensor.is_available(thermal_root=str(tmp_path)) is True


def test_read_celsius_returns_none_without_zone(tmp_path: Path) -> None:
    sensor = LinuxThermalSensor(thermal_root=str(tmp_path))

    assert sensor.read_celsius() is None


def test_read_celsius_logs_and_returns_none_for_bad_value(tmp_path: Path, caplog: Any) -> None:
    _make_zone(tmp_path, "thermal_zone0", "cpu-thermal", "not-a-number")
    sensor = LinuxThermalSensor(thermal_root=str(tmp_path))

    with caplog.at_level(logging.WARNING):
        assert sensor.read_celsius() is None

    assert "LinuxThermalSensor: Could not read" in caplog.text


def test_read_celsius_logs_a_repeated_error_once(tmp_path: Path, caplog: Any) -> None:
    temp_file = _make_zone(tmp_path, "thermal_zone0", "cpu-thermal", "garbage") / "temp"
    sensor = LinuxThermalSensor(str(tmp_path))

    for _ in range(5):
        assert sensor.read_celsius() is None
    assert caplog.text.count("Could not read") == 1

    temp_file.write_text("50000")
    assert sensor.read_celsius() == 50.0
    temp_file.write_text("garbage")
    assert sensor.read_celsius() is None
    assert caplog.text.count("Could not read") == 2
