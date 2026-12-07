"""Display output models and the rules for picking the output Picframe drives."""

from __future__ import annotations

from dataclasses import dataclass

#: ``viewer.display_hdmi`` value that asks Picframe to pick the output itself.
AUTO_OUTPUT = "auto"

#: The output name older installs stored as the default. When an install still
#: carries it but the host has no such output (for example a DSI touch panel),
#: it is treated like :data:`AUTO_OUTPUT`.
LEGACY_DEFAULT_OUTPUT = "HDMI-A-1"


@dataclass(frozen=True)
class OutputInfo:
    """
    One Wayland output as the compositor reports it.

    Attributes:
        name: The connector name, e.g. "HDMI-A-1" or "DSI-2".
        enabled: Whether the output is currently enabled.
        width: Width of the current mode in panel pixels (before any
               transform), or 0 when unknown.
        height: Height of the current mode in panel pixels (before any
                transform), or 0 when unknown.
        transform: The compositor transform, e.g. "normal" or "90".
    """

    name: str
    enabled: bool = True
    width: int = 0
    height: int = 0
    transform: str = "normal"

    @property
    def native_portrait(self) -> bool:
        """Whether the panel is taller than it is wide before any rotation."""
        return self.height > self.width > 0


def is_auto_output(configured: str | None) -> bool:
    """Return whether a configured output name asks for automatic selection."""
    return str(configured or "").strip().lower() in ("", AUTO_OUTPUT)


def resolve_output_name(configured: str | None, outputs: list[OutputInfo]) -> str:
    """
    Pick the Wayland output Picframe should drive.

    ``"auto"`` (or an empty value) picks the first enabled output, or the first
    listed output when none is enabled. An explicit name is kept as long as the
    host lists it, or when the output list is unknown. The one exception is the
    old default ``HDMI-A-1``: when the host lists outputs but not that one, the
    install never chose it, so the output is picked automatically instead.

    Args:
        configured: The ``viewer.display_hdmi`` value.
        outputs: The outputs the compositor reports; empty when unknown.

    Returns:
        The output name to use. Falls back to ``HDMI-A-1`` when automatic
        selection has no outputs to choose from.
    """
    name = str(configured or "").strip()
    names = [output.name for output in outputs]
    if not is_auto_output(name):
        if not outputs or name in names:
            return name
        if name != LEGACY_DEFAULT_OUTPUT:
            return name
    for output in outputs:
        if output.enabled:
            return output.name
    if outputs:
        return outputs[0].name
    return LEGACY_DEFAULT_OUTPUT
