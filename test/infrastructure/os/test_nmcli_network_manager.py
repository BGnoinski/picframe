"""Tests for the nmcli network manager adapter."""

import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from picframe.core.exceptions import NetworkError
from picframe.core.models.network import NetworkStatus, WifiNetwork
from picframe.infrastructure.os.nmcli_network_manager import (
    NmcliNetworkManager,
    mdns_hostname,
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


@pytest.fixture
def no_mdns(tmp_path: Path) -> Iterator[None]:
    with patch(
        "picframe.infrastructure.os.nmcli_network_manager.AVAHI_SOCKET_PATH",
        tmp_path / "missing",
    ):
        yield


@pytest.fixture
def avahi_running(tmp_path: Path) -> Iterator[None]:
    socket_path = tmp_path / "socket"
    socket_path.touch()
    with patch("picframe.infrastructure.os.nmcli_network_manager.AVAHI_SOCKET_PATH", socket_path):
        yield


@pytest.mark.usefixtures("no_mdns")
@patch("picframe.infrastructure.os.nmcli_network_manager.subprocess.run")
def test_status_prefers_connected_wifi(mock_run: Any) -> None:
    mock_run.side_effect = [
        completed(
            "eth0:ethernet:connected:Wired connection 1\n"
            "wlan0:wifi:connected:Home\n"
            "lo:loopback:connected (externally):lo\n"
        ),
        completed("192.168.1.42/24\n"),
        completed("Home\n"),
    ]

    status = NmcliNetworkManager("/usr/bin/nmcli").status()

    assert status == NetworkStatus(
        connected=True,
        connection="Home",
        device_type="wifi",
        wifi_available=True,
        ip_address="192.168.1.42",
    )
    assert mock_run.call_args_list[0].args[0] == [
        "/usr/bin/nmcli",
        "--terse",
        "--fields",
        "DEVICE,TYPE,STATE,CONNECTION",
        "device",
        "status",
    ]
    assert mock_run.call_args_list[1].args[0] == [
        "/usr/bin/nmcli",
        "--get-values",
        "IP4.ADDRESS",
        "device",
        "show",
        "wlan0",
    ]
    assert mock_run.call_args_list[2].args[0] == [
        "/usr/bin/nmcli",
        "--escape",
        "no",
        "--get-values",
        "802-11-wireless.ssid",
        "connection",
        "show",
        "id",
        "Home",
    ]


@pytest.mark.usefixtures("no_mdns")
@patch("picframe.infrastructure.os.nmcli_network_manager.subprocess.run")
def test_status_reports_ssid_not_profile_name(mock_run: Any) -> None:
    mock_run.side_effect = [
        completed("wlan0:wifi:connected:netplan-wlan0-Home\n"),
        completed("192.168.1.42/24\n"),
        completed("Home\n"),
    ]

    status = NmcliNetworkManager("/usr/bin/nmcli").status()

    assert status.connection == "Home"


@pytest.mark.usefixtures("no_mdns")
@patch("picframe.infrastructure.os.nmcli_network_manager.subprocess.run")
def test_status_falls_back_to_profile_name_when_ssid_lookup_fails(
    mock_run: Any, caplog: Any
) -> None:
    mock_run.side_effect = [
        completed("wlan0:wifi:connected:netplan-wlan0-Home\n"),
        completed("192.168.1.42/24\n"),
        subprocess.CalledProcessError(
            returncode=10, cmd=["nmcli"], stderr="Error: no such connection profile.\n"
        ),
    ]

    status = NmcliNetworkManager("/usr/bin/nmcli").status()

    assert status.connection == "netplan-wlan0-Home"
    assert "Could not read the SSID of netplan-wlan0-Home" in caplog.text


@pytest.mark.usefixtures("no_mdns")
@patch("picframe.infrastructure.os.nmcli_network_manager.subprocess.run")
def test_status_does_not_look_up_ssid_for_ethernet(mock_run: Any) -> None:
    mock_run.side_effect = [
        completed("eth0:ethernet:connected:Wired connection 1\n"),
        completed("10.0.0.5/24\n"),
    ]

    status = NmcliNetworkManager("/usr/bin/nmcli").status()

    assert status.connection == "Wired connection 1"
    assert mock_run.call_count == 2


@pytest.mark.usefixtures("no_mdns")
@patch("picframe.infrastructure.os.nmcli_network_manager.subprocess.run")
def test_status_uses_first_of_several_addresses(mock_run: Any) -> None:
    mock_run.side_effect = [
        completed("eth0:ethernet:connected:Wired connection 1\n"),
        completed("10.0.0.5/24 | 10.0.0.6/24\n"),
    ]

    status = NmcliNetworkManager("/usr/bin/nmcli").status()

    assert status.ip_address == "10.0.0.5"
    assert status.device_type == "ethernet"


@pytest.mark.usefixtures("no_mdns")
@patch("picframe.infrastructure.os.nmcli_network_manager.subprocess.run")
def test_status_keeps_connection_when_address_lookup_fails(mock_run: Any, caplog: Any) -> None:
    mock_run.side_effect = [
        completed("wlan0:wifi:connected:Home\n"),
        subprocess.CalledProcessError(returncode=10, cmd=["nmcli"], stderr="Error: no device\n"),
        completed("Home\n"),
    ]

    status = NmcliNetworkManager("/usr/bin/nmcli").status()

    assert status.connected is True
    assert status.ip_address is None
    assert "Could not read the address of wlan0" in caplog.text


@pytest.mark.usefixtures("no_mdns")
@patch("picframe.infrastructure.os.nmcli_network_manager.subprocess.run")
def test_status_reports_disconnected_wifi(mock_run: Any) -> None:
    mock_run.return_value = completed(
        "wlan0:wifi:disconnected:\nlo:loopback:connected (externally):lo\n"
    )

    status = NmcliNetworkManager("/usr/bin/nmcli").status()

    assert status == NetworkStatus(connected=False, wifi_available=True)
    assert mock_run.call_count == 1


@pytest.mark.usefixtures("avahi_running")
@patch("picframe.infrastructure.os.nmcli_network_manager.socket.gethostname")
@patch("picframe.infrastructure.os.nmcli_network_manager.subprocess.run")
def test_status_reports_mdns_hostname(mock_run: Any, mock_hostname: Any) -> None:
    mock_hostname.return_value = "picframe"
    mock_run.side_effect = [
        completed("wlan0:wifi:connected:Home\n"),
        completed("192.168.1.42/24\n"),
        completed("Home\n"),
    ]

    status = NmcliNetworkManager("/usr/bin/nmcli").status()

    assert status.hostname == "picframe.local"


@pytest.mark.usefixtures("avahi_running")
@patch("picframe.infrastructure.os.nmcli_network_manager.socket.gethostname")
def test_mdns_hostname_strips_domain(mock_hostname: Any) -> None:
    mock_hostname.return_value = "frame.example.lan"

    assert mdns_hostname() == "frame.local"


@pytest.mark.usefixtures("avahi_running")
@patch("picframe.infrastructure.os.nmcli_network_manager.socket.gethostname")
def test_mdns_hostname_ignores_localhost(mock_hostname: Any) -> None:
    mock_hostname.return_value = "localhost"

    assert mdns_hostname() is None


@pytest.mark.usefixtures("no_mdns")
def test_mdns_hostname_is_none_without_avahi() -> None:
    assert mdns_hostname() is None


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


@patch("picframe.infrastructure.os.nmcli_network_manager.subprocess.run")
def test_run_tolerates_non_utf8_output(mock_run: Any) -> None:
    mock_run.return_value = completed(" :Caf\ufffd:50:WPA2\n")

    networks = NmcliNetworkManager("/usr/bin/nmcli").scan_wifi()

    assert networks[0].ssid == "Caf\ufffd"
    assert mock_run.call_args.kwargs["errors"] == "replace"
