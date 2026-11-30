"""Tests for the nmcli network manager adapter."""

import subprocess
from typing import Any
from unittest.mock import patch

import pytest

from picframe.core.exceptions import NetworkError
from picframe.core.models.network import NetworkStatus, WifiNetwork
from picframe.infrastructure.os.nmcli_network_manager import (
    NmcliNetworkManager,
    split_terse_line,
)


def completed(stdout: str = "", returncode: int = 0) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=["nmcli"], returncode=returncode, stdout=stdout)


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("wifi:connected:Home", ["wifi", "connected", "Home"]),
        (r"*:Cafe\:Guest:72:WPA2", ["*", "Cafe:Guest", "72", "WPA2"]),
        (r" :back\\slash:40:--", [" ", "back\\slash", "40", "--"]),
        ("ethernet:unavailable:", ["ethernet", "unavailable", ""]),
    ],
)
def test_split_terse_line_unescapes_fields(line: str, expected: list[str]) -> None:
    assert split_terse_line(line) == expected


@patch("picframe.infrastructure.os.nmcli_network_manager.subprocess.run")
def test_status_prefers_connected_wifi(mock_run: Any) -> None:
    mock_run.return_value = completed(
        "ethernet:connected:Wired connection 1\n"
        "wifi:connected:Home\n"
        "loopback:connected (externally):lo\n"
    )

    status = NmcliNetworkManager("/usr/bin/nmcli").status()

    assert status == NetworkStatus(
        connected=True, connection="Home", device_type="wifi", wifi_available=True
    )
    assert mock_run.call_args.args[0] == [
        "/usr/bin/nmcli",
        "--terse",
        "--fields",
        "TYPE,STATE,CONNECTION",
        "device",
        "status",
    ]


@patch("picframe.infrastructure.os.nmcli_network_manager.subprocess.run")
def test_status_reports_disconnected_wifi(mock_run: Any) -> None:
    mock_run.return_value = completed("wifi:disconnected:\nloopback:connected (externally):lo\n")

    status = NmcliNetworkManager("/usr/bin/nmcli").status()

    assert status == NetworkStatus(connected=False, wifi_available=True)


@patch("picframe.infrastructure.os.nmcli_network_manager.subprocess.run")
def test_status_returns_disconnected_when_nmcli_fails(mock_run: Any, caplog: Any) -> None:
    mock_run.side_effect = FileNotFoundError("nmcli")

    status = NmcliNetworkManager("/usr/bin/nmcli").status()

    assert status == NetworkStatus(connected=False)
    assert "Could not read device status" in caplog.text


@patch("picframe.infrastructure.os.nmcli_network_manager.subprocess.run")
def test_scan_wifi_dedupes_ssids_and_sorts_by_signal(mock_run: Any) -> None:
    mock_run.return_value = completed(
        " :Neighbour:35:WPA2\n"
        "*:Home:60:WPA2\n"
        " :Home:81:WPA2\n"
        r" :Cafe\:Guest:50:--" + "\n"
        " ::90:WPA2\n"
    )

    networks = NmcliNetworkManager("/usr/bin/nmcli").scan_wifi()

    assert networks == [
        WifiNetwork(ssid="Home", signal=81, secured=True, in_use=True),
        WifiNetwork(ssid="Cafe:Guest", signal=50, secured=False, in_use=False),
        WifiNetwork(ssid="Neighbour", signal=35, secured=True, in_use=False),
    ]
    assert mock_run.call_args.args[0][-3:] == ["list", "--rescan", "yes"]


@patch("picframe.infrastructure.os.nmcli_network_manager.subprocess.run")
def test_connect_wifi_passes_password(mock_run: Any) -> None:
    mock_run.return_value = completed()

    NmcliNetworkManager("/usr/bin/nmcli").connect_wifi("Home", "hunter22")

    assert mock_run.call_args.args[0] == [
        "/usr/bin/nmcli",
        "--wait",
        "45",
        "device",
        "wifi",
        "connect",
        "Home",
        "password",
        "hunter22",
    ]


@patch("picframe.infrastructure.os.nmcli_network_manager.subprocess.run")
def test_connect_wifi_open_network_omits_password(mock_run: Any) -> None:
    mock_run.return_value = completed()

    NmcliNetworkManager("/usr/bin/nmcli").connect_wifi("Cafe", None)

    assert mock_run.call_args.args[0][-2:] == ["connect", "Cafe"]


@patch("picframe.infrastructure.os.nmcli_network_manager.subprocess.run")
def test_connect_wifi_raises_with_nmcli_error(mock_run: Any) -> None:
    mock_run.side_effect = subprocess.CalledProcessError(
        returncode=4,
        cmd=["nmcli"],
        stderr="Error: Connection activation failed: Secrets were required, but not provided.\n",
    )

    with pytest.raises(NetworkError, match="Secrets were required"):
        NmcliNetworkManager("/usr/bin/nmcli").connect_wifi("Home", "wrong")


@patch("picframe.infrastructure.os.nmcli_network_manager.subprocess.run")
def test_run_raises_on_timeout(mock_run: Any) -> None:
    mock_run.side_effect = subprocess.TimeoutExpired(cmd=["nmcli"], timeout=30)

    with pytest.raises(NetworkError, match="timed out"):
        NmcliNetworkManager("/usr/bin/nmcli").scan_wifi()
