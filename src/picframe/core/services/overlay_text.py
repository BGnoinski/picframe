"""Helpers for building display overlay text."""

from __future__ import annotations

import os
from collections.abc import Iterable

#: Separates the sender's name from the original file name in uploaded files,
#: e.g. ``"Ben Gnoinski - IMG2096.jpeg"``.
WHO_SEPARATOR = " - "


def who_from_filename(filename: object) -> str:
    """Return the sender's name from a ``"<who> - <name>"`` file name.

    Only the base name is inspected. Everything before the first ``" - "``
    (space, hyphen, space) is the sender, trimmed. A name without that
    separator, or with nothing before it, has no sender and returns ``""``.
    Hyphens without surrounding spaces (``"2026-11-26.jpg"``) are not a
    separator.
    """
    name = os.path.basename(str(filename or "").replace("\\", "/"))
    who, separator, _rest = name.partition(WHO_SEPARATOR)
    if not separator:
        return ""
    return who.strip()


def apply_geo_suppress_list(location: object, suppress_list: Iterable[object] | None) -> str:
    """Remove configured substrings from a human-readable location string."""
    text = str(location or "").strip()
    if not text:
        return ""

    for raw_item in suppress_list or ():
        item = str(raw_item or "").strip()
        if item:
            text = text.replace(item, "")

    parts = [part.strip(" ,") for part in text.split(",")]
    return ", ".join(part for part in parts if part)
