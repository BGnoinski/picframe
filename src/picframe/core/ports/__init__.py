"""
Hardware Abstraction Layer (HAL) Ports package.
"""

from .hal import (
    IDisplayOutput,
    IDisplayPower,
    IHardwareInput,
    INetworkManager,
    ISystemManager,
    IThermalSensor,
    IWakeInputListener,
)
from .overlay import IOverlayController

__all__ = [
    "IDisplayOutput",
    "IDisplayPower",
    "IHardwareInput",
    "INetworkManager",
    "ISystemManager",
    "IThermalSensor",
    "IWakeInputListener",
    "IOverlayController",
]
