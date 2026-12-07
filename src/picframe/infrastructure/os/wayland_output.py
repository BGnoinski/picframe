"""Wayland output inspection through ``wlr-randr``.

Lists the compositor's outputs so Picframe can pick the output it drives when
``viewer.display_hdmi`` is ``auto`` (or still carries the old ``HDMI-A-1``
default on a host without that output, such as a DSI touch panel).

``wlr-randr --json`` is used when the installed ``wlr-randr`` supports it; the
plain listing is parsed otherwise. When ``wlr-randr`` is missing or the
compositor does not support ``wlr-output-management`` the output list is empty
and the configured name is used unchanged.
"""

from __future__ import annotations

import json
import logging
import re
import subprocess
from collections.abc import Callable
from typing import Any

from picframe.core.models.display import (
    OutputInfo,
    resolve_output_name,
    transform_for_rotation,
)
from picframe.core.ports import IDisplayOutput

logger = logging.getLogger(__name__)

WLR_RANDR = "wlr-randr"
_TIMEOUT_SECONDS = 5.0
_MODE_RE = re.compile(r"^\s*(\d+)x(\d+)\s+px\b.*\bcurrent\b")
_KEY_VALUE_RE = re.compile(r"^\s*([A-Za-z ]+):\s*(.*?)\s*$")

Runner = Callable[..., subprocess.CompletedProcess[str]]


def parse_wlr_randr_json(text: str) -> list[OutputInfo]:
    """Parse ``wlr-randr --json`` output into :class:`OutputInfo` entries."""
    data = json.loads(text)
    if not isinstance(data, list):
        return []
    outputs: list[OutputInfo] = []
    for entry in data:
        if not isinstance(entry, dict) or not entry.get("name"):
            continue
        width = height = 0
        for mode in entry.get("modes") or []:
            if isinstance(mode, dict) and mode.get("current"):
                width = int(mode.get("width") or 0)
                height = int(mode.get("height") or 0)
                break
        outputs.append(
            OutputInfo(
                name=str(entry["name"]),
                enabled=bool(entry.get("enabled", True)),
                width=width,
                height=height,
                transform=str(entry.get("transform") or "normal"),
            )
        )
    return outputs


def parse_wlr_randr_text(text: str) -> list[OutputInfo]:
    """Parse the plain ``wlr-randr`` listing into :class:`OutputInfo` entries.

    Each output starts with an unindented line whose first token is the
    connector name; its details follow as indented ``Key: value`` lines, and
    the current mode is the indented ``WxH px, ... current`` line under
    ``Modes:``.
    """
    outputs: list[OutputInfo] = []
    current: dict[str, Any] | None = None

    def finish() -> None:
        if current is not None:
            outputs.append(OutputInfo(**current))

    for line in text.splitlines():
        if not line.strip():
            continue
        if not line[:1].isspace():
            finish()
            current = {"name": line.split(None, 1)[0]}
            continue
        if current is None:
            continue
        mode = _MODE_RE.match(line)
        if mode:
            current["width"] = int(mode.group(1))
            current["height"] = int(mode.group(2))
            continue
        pair = _KEY_VALUE_RE.match(line)
        if not pair:
            continue
        key = pair.group(1).strip().lower()
        value = pair.group(2)
        if key == "enabled":
            current["enabled"] = value.lower() == "yes"
        elif key == "transform":
            current["transform"] = value or "normal"
    finish()
    return outputs


class WaylandDisplayOutput(IDisplayOutput):
    """Read the compositor's outputs with ``wlr-randr``."""

    def __init__(self, runner: Runner | None = None) -> None:
        """
        Args:
            runner: Replacement for :func:`subprocess.run`, for tests.
        """
        self._run: Runner = runner or subprocess.run

    def list_outputs(self) -> list[OutputInfo]:
        """List the compositor's outputs, or an empty list when unavailable."""
        try:
            listing = self._run(
                [WLR_RANDR, "--json"],
                check=False,
                capture_output=True,
                text=True,
                timeout=_TIMEOUT_SECONDS,
            )
            if listing.returncode == 0:
                try:
                    return parse_wlr_randr_json(listing.stdout or "")
                except (ValueError, TypeError) as exc:
                    logger.debug("wlr-randr --json output not usable (%s); reading text.", exc)
            listing = self._run(
                [WLR_RANDR],
                check=False,
                capture_output=True,
                text=True,
                timeout=_TIMEOUT_SECONDS,
            )
        except (FileNotFoundError, subprocess.TimeoutExpired, OSError) as exc:
            logger.warning("Could not list Wayland outputs with wlr-randr: %s", exc)
            return []
        if listing.returncode != 0:
            logger.warning(
                "wlr-randr exited %s while listing outputs: %s",
                listing.returncode,
                (listing.stderr or "").strip(),
            )
            return []
        return parse_wlr_randr_text(listing.stdout or "")

    def resolve_name(self, configured: str) -> str:
        """Turn a configured output name (or "auto") into the output to drive."""
        outputs = self.list_outputs()
        name = resolve_output_name(configured, outputs)
        if name != str(configured or "").strip():
            logger.info(
                "Display output %r resolved to %s (outputs: %s).",
                configured,
                name,
                ", ".join(output.name for output in outputs) or "none listed",
            )
        return name

    def set_rotation(self, name: str, rotation: int) -> bool:
        """Rotate ``name`` with ``wlr-randr --output NAME --transform T``."""
        transform = transform_for_rotation(rotation)
        try:
            result = self._run(
                [WLR_RANDR, "--output", name, "--transform", transform],
                check=False,
                capture_output=True,
                text=True,
                timeout=_TIMEOUT_SECONDS,
            )
        except (FileNotFoundError, subprocess.TimeoutExpired, OSError) as exc:
            logger.error("Could not rotate output %s to %s: %s", name, transform, exc)
            return False
        if result.returncode != 0:
            logger.error(
                "wlr-randr could not rotate output %s to %s: %s",
                name,
                transform,
                (result.stderr or "").strip(),
            )
            return False
        logger.info("Rotated output %s to transform %s.", name, transform)
        return True
