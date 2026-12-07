"""Tests for the GTK EGL config check."""

from typing import Any

import pytest

from picframe.infrastructure.os import egl_probe


class FakeEgl:
    """Stands in for libEGL: reports a fixed number of matching configs."""

    def __init__(self, matches: int, ok: bool = True) -> None:
        self.matches = matches
        self.ok = ok
        self.attribs: list[int] = []

    def eglChooseConfig(  # noqa: N802 - mirrors the EGL symbol name
        self, display: Any, attrs: Any, configs: Any, size: int, count: Any
    ) -> int:
        self.attribs = list(attrs)
        # ``count`` is the ``ctypes.byref`` argument; ``_obj`` is the c_int behind it.
        count._obj.value = self.matches
        return 1 if self.ok else 0

    def eglGetError(self) -> int:  # noqa: N802 - mirrors the EGL symbol name
        return 0x3004


def test_count_gtk_configs_returns_the_match_count() -> None:
    egl = FakeEgl(matches=8)
    assert egl_probe.count_gtk_configs(egl, display=object()) == 8


def test_count_gtk_configs_asks_with_gtk_attributes_and_no_renderable_type() -> None:
    egl = FakeEgl(matches=0)
    egl_probe.count_gtk_configs(egl, display=object())
    assert egl.attribs == list(egl_probe.GTK_CONFIG_ATTRIBS)
    assert 0x3040 not in egl.attribs[::2]  # EGL_RENDERABLE_TYPE


def test_count_gtk_configs_raises_when_egl_fails() -> None:
    with pytest.raises(egl_probe.EglProbeError, match="0x3004"):
        egl_probe.count_gtk_configs(FakeEgl(matches=0, ok=False), display=object())


@pytest.mark.parametrize(
    ("count", "expected"),
    [(8, egl_probe.EXIT_CONFIGS_FOUND), (0, egl_probe.EXIT_NO_CONFIGS)],
)
def test_main_reports_whether_configs_match(
    monkeypatch: pytest.MonkeyPatch, count: int, expected: int
) -> None:
    monkeypatch.setattr(egl_probe, "probe_wayland", lambda: count)
    assert egl_probe.main() == expected


def test_main_reports_unknown_when_the_check_cannot_run(
    monkeypatch: pytest.MonkeyPatch, caplog: Any
) -> None:
    def fail() -> int:
        raise egl_probe.EglProbeError("could not connect to the Wayland display")

    monkeypatch.setattr(egl_probe, "probe_wayland", fail)
    assert egl_probe.main() == egl_probe.EXIT_UNKNOWN
    assert "could not connect to the Wayland display" in caplog.text


def test_probe_wayland_raises_without_a_wayland_display(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeWayland:
        def __init__(self) -> None:
            self.wl_display_connect = lambda name: None
            self.wl_display_disconnect = lambda display: None

    class FakeLibEgl:
        def __getattr__(self, name: str) -> Any:
            return lambda *args: 0

    libs = {"libwayland-client.so.0": FakeWayland(), "libEGL.so.1": FakeLibEgl()}
    monkeypatch.setattr(egl_probe.ctypes, "CDLL", lambda name: libs[name])
    with pytest.raises(egl_probe.EglProbeError, match="Wayland display"):
        egl_probe.probe_wayland()
