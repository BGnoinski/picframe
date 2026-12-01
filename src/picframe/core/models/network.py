"""Network status and Wi-Fi access point models."""

from dataclasses import dataclass


@dataclass(frozen=True)
class WifiNetwork:
    """
    A Wi-Fi network visible to the host.

    Attributes:
        ssid: The network name.
        signal: Signal strength from 0 to 100.
        secured: Whether the network needs a password.
        in_use: Whether the host is currently connected to this network.
    """

    ssid: str
    signal: int
    secured: bool
    in_use: bool = False


@dataclass(frozen=True)
class NetworkStatus:
    """
    The host's current network connection.

    Attributes:
        connected: Whether any network connection is active.
        connection: The active connection name (the SSID for Wi-Fi), if any.
        device_type: The active device type, e.g. "wifi" or "ethernet".
        wifi_available: Whether the host has a usable Wi-Fi device.
        hostname: The host's mDNS name, e.g. "picframe.local", if an mDNS
                  responder is running.
        ip_address: The IPv4 address of the active connection, if any.
    """

    connected: bool
    connection: str | None = None
    device_type: str | None = None
    wifi_available: bool = False
    hostname: str | None = None
    ip_address: str | None = None
