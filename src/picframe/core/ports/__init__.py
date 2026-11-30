"""
Hardware Abstraction Layer (HAL) Ports package.
"""

from .hal import (
    IDisplayPower,
    IHardwareInput,
    INetworkManager,
    ISystemManager,
    IWakeInputListener,
)
from .overlay import IOverlayController

__all__ = [
    "IDisplayPower",
    "IHardwareInput",
    "INetworkManager",
    "ISystemManager",
    "IWakeInputListener",
    "IOverlayController",
]
