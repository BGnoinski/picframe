"""Tests for the display output models and output-name resolution."""

import pytest

from picframe.core.models.display import (
    AUTO_OUTPUT,
    LEGACY_DEFAULT_OUTPUT,
    OutputInfo,
    is_auto_output,
    resolve_output_name,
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
