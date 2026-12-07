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


#: Rotations ``viewer.display_rotation`` accepts, in degrees.
VALID_ROTATIONS = (0, 90, 180, 270)

#: Wayland output transform name for each rotation (``wlr-randr --transform``).
#: Wayland rotates the content counter-clockwise by the given angle.
_TRANSFORMS = {0: "normal", 90: "90", 180: "180", 270: "270"}

#: libinput calibration matrix (first two rows, row-major) that keeps a
#: touchscreen aligned with its rotated output. The compositor maps the
#: device's normalized coordinates straight onto the rotated output, so the
#: matrix turns panel coordinates into the rotated output's coordinates. For
#: transform 90 a touch at panel point (x, y) is at output point (1 - y, x).
_TOUCH_CALIBRATION = {
    90: (0.0, -1.0, 1.0, 1.0, 0.0, 0.0),
    180: (-1.0, 0.0, 1.0, 0.0, -1.0, 1.0),
    270: (0.0, 1.0, 0.0, -1.0, 0.0, 1.0),
}


def normalize_rotation(value: object) -> int:
    """Return ``value`` as one of :data:`VALID_ROTATIONS`, or 0 when invalid."""
    try:
        rotation = int(str(value).strip())
    except (TypeError, ValueError):
        return 0
    return rotation if rotation in VALID_ROTATIONS else 0


def transform_for_rotation(rotation: int) -> str:
    """Return the Wayland transform name for a rotation in degrees."""
    return _TRANSFORMS[normalize_rotation(rotation)]


def toggled_rotation(rotation: int) -> int:
    """Return the rotation that switches between portrait and landscape.

    The dock's orientation button turns the picture a quarter turn and back:
    0 <-> 90 and 180 <-> 270, so a panel mounted upside down (180) keeps that
    flip when it is turned to landscape.
    """
    return {0: 90, 90: 0, 180: 270, 270: 180}[normalize_rotation(rotation)]


def is_portrait(output: OutputInfo, rotation: int) -> bool:
    """Return whether ``output`` shows a portrait picture at ``rotation``."""
    quarter_turn = normalize_rotation(rotation) in (90, 270)
    return output.native_portrait != quarter_turn


def touch_calibration_matrix(rotation: int) -> tuple[float, ...] | None:
    """Return the touchscreen calibration for ``rotation``, or None at 0."""
    return _TOUCH_CALIBRATION.get(normalize_rotation(rotation))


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
