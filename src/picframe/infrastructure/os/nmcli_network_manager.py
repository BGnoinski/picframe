"""
NetworkManager (nmcli) Adapter.

This module provides the `NmcliNetworkManager` class, which implements the
`INetworkManager` interface by running ``nmcli`` in terse mode. Raspberry Pi
OS Bookworm and later manage networking with NetworkManager.
"""

import logging
import shutil
import socket
import subprocess
from pathlib import Path

from picframe.core.exceptions import NetworkError
from picframe.core.models.network import NetworkStatus, WifiNetwork
from picframe.core.ports import INetworkManager

logger = logging.getLogger(__name__)

NMCLI_TIMEOUT_SECONDS = 30.0
# nmcli waits up to this long for the connection to activate; keep the
# subprocess timeout above it.
CONNECT_WAIT_SECONDS = 45
CONNECT_TIMEOUT_SECONDS = CONNECT_WAIT_SECONDS + 15.0
# avahi-daemon creates this socket while it runs; Raspberry Pi OS enables it
# by default, which publishes the host as <hostname>.local.
AVAHI_SOCKET_PATH = Path("/run/avahi-daemon/socket")


def split_terse_line(line: str) -> list[str]:
    """
    Split one line of ``nmcli --terse`` output into fields.

    nmcli separates fields with ``:`` and escapes literal ``:`` and ``\\``
    inside values with a backslash.

    Args:
        line: A single output line.

    Returns:
        list[str]: The unescaped field values.
    """
    fields: list[str] = []
    current: list[str] = []
    escaped = False
    for char in line:
        if escaped:
            current.append(char)
            escaped = False
        elif char == "\\":
            escaped = True
        elif char == ":":
            fields.append("".join(current))
            current = []
        else:
            current.append(char)
    fields.append("".join(current))
    return fields


def mdns_hostname() -> str | None:
    """
    Return the host's mDNS name when an mDNS responder is running.

    Returns:
        str | None: ``<hostname>.local``, or None if avahi-daemon is not
                    running or the hostname is unknown.
    """
    if not AVAHI_SOCKET_PATH.exists():
        return None
    hostname = socket.gethostname().split(".")[0]
    if not hostname or hostname == "localhost":
        return None
    return f"{hostname}.local"


class NmcliNetworkManager(INetworkManager):
    """
    Implementation of INetworkManager backed by the nmcli command line tool.
    """

    def __init__(self, nmcli_path: str | None = None) -> None:
        """
        Initialize the NmcliNetworkManager.

        Args:
            nmcli_path: Path to nmcli. Resolved from PATH when None.
        """
        self._nmcli = nmcli_path or shutil.which("nmcli") or "nmcli"
        logger.info(f"NmcliNetworkManager initialized using {self._nmcli}.")

    @staticmethod
    def is_available() -> bool:
        """Probe whether nmcli is installed."""
        return shutil.which("nmcli") is not None

    def _run(self, args: list[str], timeout: float = NMCLI_TIMEOUT_SECONDS) -> str:
        try:
            result = subprocess.run(
                [self._nmcli, *args],
                check=True,
                capture_output=True,
                text=True,
                # SSIDs are arbitrary bytes; do not fail on names that are not UTF-8.
                errors="replace",
                timeout=timeout,
            )
        except subprocess.CalledProcessError as e:
            detail = (e.stderr or "").strip() or f"exit code {e.returncode}"
            raise NetworkError(detail) from e
        except subprocess.TimeoutExpired as e:
            raise NetworkError("nmcli timed out") from e
        except OSError as e:
            raise NetworkError(f"nmcli could not be run: {e}") from e
        return result.stdout

    def status(self) -> NetworkStatus:
        """
        Report the active network connection.

        Returns:
            NetworkStatus: The current connection state; disconnected if
                           nmcli is unavailable.
        """
        try:
            output = self._run(
                ["--terse", "--fields", "DEVICE,TYPE,STATE,CONNECTION", "device", "status"]
            )
        except NetworkError as e:
            logger.warning(f"NmcliNetworkManager: Could not read device status: {e}")
            return NetworkStatus(connected=False)

        hostname = mdns_hostname()
        wifi_available = False
        active: list[tuple[str, str, str]] = []
        for line in output.splitlines():
            fields = split_terse_line(line)
            if len(fields) < 4:
                continue
            device, device_type, state, connection = fields[0], fields[1], fields[2], fields[3]
            if device_type == "wifi" and state != "unavailable":
                wifi_available = True
            if state == "connected" and device_type in ("wifi", "ethernet"):
                active.append((device_type, connection, device))

        if not active:
            return NetworkStatus(connected=False, wifi_available=wifi_available, hostname=hostname)
        # Prefer reporting Wi-Fi, which is what the user can change here.
        device_type, connection, device = sorted(active, key=lambda item: item[0] != "wifi")[0]
        ip_address = self._ip_address(device)
        if device_type == "wifi" and connection:
            # The profile name is not always the network name (netplan names
            # it "netplan-wlan0-<SSID>"), so report the profile's SSID.
            connection = self._wifi_ssid(connection) or connection
        return NetworkStatus(
            connected=True,
            connection=connection or None,
            device_type=device_type,
            wifi_available=wifi_available,
            hostname=hostname,
            ip_address=ip_address,
        )

    def _wifi_ssid(self, connection: str) -> str | None:
        """
        Read the SSID of a saved Wi-Fi connection profile.

        Args:
            connection: The connection profile name, e.g. "netplan-wlan0-Home".

        Returns:
            str | None: The SSID, or None if nmcli fails or the profile has none.
        """
        try:
            output = self._run(
                [
                    "--escape",
                    "no",
                    "--get-values",
                    "802-11-wireless.ssid",
                    "connection",
                    "show",
                    "id",
                    connection,
                ]
            )
        except NetworkError as e:
            logger.warning(f"NmcliNetworkManager: Could not read the SSID of {connection}: {e}")
            return None
        return output.strip() or None

    def _ip_address(self, device: str) -> str | None:
        """
        Read the primary IPv4 address of a device.

        Args:
            device: The network interface name, e.g. "wlan0".

        Returns:
            str | None: The address without its prefix length, or None if the
                        device has none or nmcli fails.
        """
        try:
            output = self._run(["--get-values", "IP4.ADDRESS", "device", "show", device])
        except NetworkError as e:
            logger.warning(f"NmcliNetworkManager: Could not read the address of {device}: {e}")
            return None
        # Several addresses are printed on one line separated by " | ".
        first = output.strip().split("|")[0].strip()
        return first.split("/")[0] or None

    def scan_wifi(self) -> list[WifiNetwork]:
        """
        List Wi-Fi networks visible to the host.

        Returns:
            list[WifiNetwork]: One entry per SSID, strongest signal first.
                               Hidden networks (empty SSID) are omitted.

        Raises:
            NetworkError: If nmcli fails.
        """
        output = self._run(
            [
                "--terse",
                "--fields",
                "IN-USE,SSID,SIGNAL,SECURITY",
                "device",
                "wifi",
                "list",
                "--rescan",
                "yes",
            ]
        )
        networks: dict[str, WifiNetwork] = {}
        for line in output.splitlines():
            fields = split_terse_line(line)
            if len(fields) < 4 or not fields[1]:
                continue
            in_use, ssid, signal_text, security = fields[0], fields[1], fields[2], fields[3]
            try:
                signal = int(signal_text)
            except ValueError:
                signal = 0
            network = WifiNetwork(
                ssid=ssid,
                signal=signal,
                secured=security not in ("", "--"),
                in_use=in_use.strip() == "*",
            )
            existing = networks.get(ssid)
            if existing is None:
                networks[ssid] = network
            else:
                # Several access points can share one SSID; keep the strongest
                # and remember if any of them is the active one.
                strongest = network if network.signal > existing.signal else existing
                networks[ssid] = WifiNetwork(
                    ssid=ssid,
                    signal=strongest.signal,
                    secured=strongest.secured,
                    in_use=existing.in_use or network.in_use,
                )
        return sorted(networks.values(), key=lambda n: (-n.signal, n.ssid.lower()))

    def connect_wifi(self, ssid: str, password: str | None = None) -> None:
        """
        Connect to a Wi-Fi network, creating a saved connection if needed.

        Args:
            ssid: The network name.
            password: The network password, or None for open networks.

        Raises:
            NetworkError: If the connection could not be activated.
        """
        args = ["--wait", str(CONNECT_WAIT_SECONDS), "device", "wifi", "connect", ssid]
        if password:
            args += ["password", password]
        logger.info(f"NmcliNetworkManager: Connecting to Wi-Fi network '{ssid}'.")
        self._run(args, timeout=CONNECT_TIMEOUT_SECONDS)
        logger.info(f"NmcliNetworkManager: Connected to Wi-Fi network '{ssid}'.")
