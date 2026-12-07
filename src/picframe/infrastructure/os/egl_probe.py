"""
Check whether GTK 4 can get an EGL config from the system Mesa on Wayland.

GTK 4.18 picks its EGL config with ``eglChooseConfig`` and does not set
``EGL_RENDERABLE_TYPE``, so EGL applies the spec default ``EGL_OPENGL_ES_BIT``
(OpenGL ES 1). A Mesa built without OpenGL ES 1 (Raspberry Pi OS ships Mesa
26.2 this way, see Mesa issue 16934) matches no config at all. GTK then falls
back to its Cairo renderer and WebKitGTK disables hardware acceleration, and
the overlay stops repainting after its first fade.

The check asks EGL exactly what GTK asks. It runs in its own process
(``python -m picframe.infrastructure.os.egl_probe``) so loading libEGL never
touches the main process, which already drives the display through pi3d.

Exit codes: 0 when at least one config matches, 1 when none does, 2 when the
check could not run (no Wayland display, no libEGL).
"""

from __future__ import annotations

import ctypes
import logging
import sys
from typing import Any

logger = logging.getLogger(__name__)

EGL_PLATFORM_WAYLAND_KHR = 0x31D8
EGL_SURFACE_TYPE = 0x3033
EGL_WINDOW_BIT = 0x0004
EGL_COLOR_BUFFER_TYPE = 0x303F
EGL_RGB_BUFFER = 0x308E
EGL_RED_SIZE = 0x3024
EGL_GREEN_SIZE = 0x3023
EGL_BLUE_SIZE = 0x3022
EGL_ALPHA_SIZE = 0x3021
EGL_NONE = 0x3038

# The attribute list GTK 4.18 passes in gdk_display_create_egl_config
# (gdk/gdkdisplay.c). Note the missing EGL_RENDERABLE_TYPE.
GTK_CONFIG_ATTRIBS = (
    EGL_SURFACE_TYPE,
    EGL_WINDOW_BIT,
    EGL_COLOR_BUFFER_TYPE,
    EGL_RGB_BUFFER,
    EGL_RED_SIZE,
    8,
    EGL_GREEN_SIZE,
    8,
    EGL_BLUE_SIZE,
    8,
    EGL_ALPHA_SIZE,
    8,
    EGL_NONE,
)

EXIT_CONFIGS_FOUND = 0
EXIT_NO_CONFIGS = 1
EXIT_UNKNOWN = 2


class EglProbeError(Exception):
    """The check could not run, so the answer is unknown."""


def count_gtk_configs(egl: Any, display: Any) -> int:
    """
    Count the EGL configs that match GTK's attribute list.

    Args:
        egl: The loaded libEGL (a ``ctypes.CDLL``).
        display: An initialized ``EGLDisplay``.

    Returns:
        int: The number of matching configs.

    Raises:
        EglProbeError: If ``eglChooseConfig`` fails.
    """
    attrs = (ctypes.c_int * len(GTK_CONFIG_ATTRIBS))(*GTK_CONFIG_ATTRIBS)
    count = ctypes.c_int(0)
    if not egl.eglChooseConfig(display, attrs, None, 0, ctypes.byref(count)):
        raise EglProbeError(f"eglChooseConfig failed (EGL error 0x{egl.eglGetError():x})")
    return count.value


def probe_wayland() -> int:
    """
    Connect to the Wayland display named by the environment and count configs.

    Returns:
        int: The number of EGL configs matching GTK's attribute list.

    Raises:
        EglProbeError: If the libraries, the display or EGL cannot be used.
    """
    try:
        wayland = ctypes.CDLL("libwayland-client.so.0")
        egl = ctypes.CDLL("libEGL.so.1")
    except OSError as e:
        raise EglProbeError(f"could not load libwayland-client or libEGL: {e}") from e

    wayland.wl_display_connect.restype = ctypes.c_void_p
    wayland.wl_display_connect.argtypes = [ctypes.c_char_p]
    wayland.wl_display_disconnect.argtypes = [ctypes.c_void_p]
    egl.eglGetPlatformDisplay.restype = ctypes.c_void_p
    egl.eglGetPlatformDisplay.argtypes = [ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p]
    egl.eglInitialize.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
    egl.eglTerminate.argtypes = [ctypes.c_void_p]
    egl.eglChooseConfig.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_int),
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.POINTER(ctypes.c_int),
    ]
    egl.eglGetError.restype = ctypes.c_int

    wl_display = wayland.wl_display_connect(None)
    if not wl_display:
        raise EglProbeError("could not connect to the Wayland display")
    try:
        display = egl.eglGetPlatformDisplay(EGL_PLATFORM_WAYLAND_KHR, wl_display, None)
        if not display or not egl.eglInitialize(display, None, None):
            raise EglProbeError("could not initialize EGL on the Wayland display")
        try:
            return count_gtk_configs(egl, display)
        finally:
            egl.eglTerminate(display)
    finally:
        wayland.wl_display_disconnect(wl_display)


def main() -> int:
    """Run the check and report the result as the exit code."""
    logging.basicConfig(level=logging.WARNING, format="%(name)s: %(message)s")
    try:
        count = probe_wayland()
    except EglProbeError as e:
        logger.warning("EGL check could not run: %s", e)
        return EXIT_UNKNOWN
    return EXIT_CONFIGS_FOUND if count > 0 else EXIT_NO_CONFIGS


if __name__ == "__main__":
    sys.exit(main())
