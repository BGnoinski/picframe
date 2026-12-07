"""Tests for the display output models and output-name resolution."""

import pytest

from picframe.core.models.display import (
    AUTO_OUTPUT,
    LEGACY_DEFAULT_OUTPUT,
    OutputInfo,
    is_auto_output,
    is_portrait,
    normalize_rotation,
    resolve_output_name,
    toggled_rotation,
    touch_calibration_matrix,
    transform_for_rotation,
)

DSI = OutputInfo(name="DSI-2", enabled=True, width=1200, height=1920)
HDMI_OFF = OutputInfo(name="HDMI-A-2", enabled=False, width=1920, height=1080)


@pytest.mark.parametrize("value", ["auto", "AUTO", " auto ", "", None])
def test_is_auto_output_accepts_auto_and_empty(value: str | None) -> None:
    assert is_auto_output(value)


def test_is_auto_output_rejects_a_name() -> None:
    assert not is_auto_output("HDMI-A-2")


def test_auto_picks_the_first_enabled_output() -> None:
    assert resolve_output_name(AUTO_OUTPUT, [HDMI_OFF, DSI]) == "DSI-2"


def test_auto_picks_the_first_output_when_none_is_enabled() -> None:
    assert resolve_output_name(AUTO_OUTPUT, [HDMI_OFF]) == "HDMI-A-2"


def test_auto_without_outputs_falls_back_to_the_legacy_default() -> None:
    assert resolve_output_name(AUTO_OUTPUT, []) == LEGACY_DEFAULT_OUTPUT


def test_explicit_name_that_is_listed_is_kept() -> None:
    assert resolve_output_name("HDMI-A-2", [HDMI_OFF, DSI]) == "HDMI-A-2"


def test_explicit_name_is_kept_when_outputs_are_unknown() -> None:
    assert resolve_output_name("HDMI-A-2", []) == "HDMI-A-2"


def test_explicit_name_that_is_not_listed_is_kept() -> None:
    """A chosen output may be unplugged at startup; Picframe keeps the choice."""
    assert resolve_output_name("HDMI-A-2", [DSI]) == "HDMI-A-2"


def test_legacy_default_on_a_host_without_it_is_picked_automatically() -> None:
    assert resolve_output_name(LEGACY_DEFAULT_OUTPUT, [DSI]) == "DSI-2"


def test_legacy_default_is_kept_when_the_host_has_it() -> None:
    hdmi = OutputInfo(name=LEGACY_DEFAULT_OUTPUT)
    assert resolve_output_name(LEGACY_DEFAULT_OUTPUT, [DSI, hdmi]) == LEGACY_DEFAULT_OUTPUT


def test_native_portrait_follows_the_mode_size() -> None:
    assert DSI.native_portrait
    assert not HDMI_OFF.native_portrait
    assert not OutputInfo(name="X").native_portrait


@pytest.mark.parametrize(
    ("value", "expected"),
    [(0, 0), (90, 90), ("180", 180), (270, 270), (45, 0), ("left", 0), (None, 0), (-90, 0)],
)
def test_normalize_rotation_keeps_quarter_turns_only(value: object, expected: int) -> None:
    assert normalize_rotation(value) == expected


@pytest.mark.parametrize(
    ("rotation", "transform"), [(0, "normal"), (90, "90"), (180, "180"), (270, "270")]
)
def test_transform_for_rotation_names_the_wlr_randr_transform(
    rotation: int, transform: str
) -> None:
    assert transform_for_rotation(rotation) == transform


def test_transform_for_an_invalid_rotation_is_normal() -> None:
    assert transform_for_rotation(33) == "normal"


@pytest.mark.parametrize(("rotation", "toggled"), [(0, 90), (90, 0), (180, 270), (270, 180)])
def test_toggled_rotation_switches_between_portrait_and_landscape(
    rotation: int, toggled: int
) -> None:
    assert toggled_rotation(rotation) == toggled


def test_is_portrait_for_a_native_portrait_panel() -> None:
    assert is_portrait(DSI, 0)
    assert not is_portrait(DSI, 90)
    assert is_portrait(DSI, 180)
    assert not is_portrait(DSI, 270)


def test_is_portrait_for_a_native_landscape_monitor() -> None:
    assert not is_portrait(HDMI_OFF, 0)
    assert is_portrait(HDMI_OFF, 90)


def test_no_touch_calibration_without_rotation() -> None:
    assert touch_calibration_matrix(0) is None


def _apply(matrix: tuple[float, ...], x: float, y: float) -> tuple[float, float]:
    a, b, c, d, e, f = matrix
    return (a * x + b * y + c, d * x + e * y + f)


def test_touch_calibration_for_90_maps_panel_point_to_rotated_output() -> None:
    matrix = touch_calibration_matrix(90)
    assert matrix is not None
    # Wayland transform 90 turns the picture a quarter turn counter-clockwise,
    # so panel point (x, y) is shown at output point (1 - y, x).
    assert _apply(matrix, 0.25, 0.75) == pytest.approx((0.25, 0.25))
    assert _apply(matrix, 0.0, 0.0) == pytest.approx((1.0, 0.0))


def test_touch_calibration_for_180_mirrors_both_axes() -> None:
    matrix = touch_calibration_matrix(180)
    assert matrix is not None
    assert _apply(matrix, 0.25, 0.75) == pytest.approx((0.75, 0.25))


def test_touch_calibration_for_270_inverts_the_90_mapping() -> None:
    m90 = touch_calibration_matrix(90)
    m270 = touch_calibration_matrix(270)
    assert m90 is not None and m270 is not None
    assert _apply(m270, *_apply(m90, 0.3, 0.6)) == pytest.approx((0.3, 0.6))
