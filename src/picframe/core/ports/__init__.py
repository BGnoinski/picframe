"""
Hardware Abstraction Layer (HAL) Ports package.
"""

from .hal import (
    IDisplayPower,
    IHardwareInput,
    ISystemManager,
    IThermalSensor,
    IWakeInputListener,
)
from .overlay import IOverlayController

__all__ = [
    "IDisplayPower",
    "IHardwareInput",
    "ISystemManager",
    "IThermalSensor",
    "IWakeInputListener",
    "IOverlayController",
]
