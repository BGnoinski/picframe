"""The few settings the frame's own touchscreen may change.

The built-in ``settings`` overlay plugin talks to this service through the
overlay bridge. It is deliberately narrow: each setting has a fixed name, a
fixed set of allowed values, and the config keys it writes are decided here,
never by the plugin. Config changes take the same path as the web API: the
values are stored in the config repository, then a ``SET_CONFIG`` command lets
running services (playback timing, the renderer, the overlay) apply them. The
web password goes through :class:`BasicAuthStore`, the same store the web
Settings page uses, which every web request reads afresh.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from typing import Any

from picframe.core.events.dto import Command, CommandEvent
from picframe.core.events.interfaces import IEventPublisher
from picframe.core.models.playlist import (
    MEDIA_TYPES_ALL,
    SUPPORTED_MEDIA_TYPES,
    normalize_media_types,
)
from picframe.core.repositories.interfaces import IConfigRepository
from picframe.core.services.basic_auth import BasicAuthStore

logger = logging.getLogger(__name__)

SETTING_UPLOADS = "uploads"
SETTING_UPLOAD_AUTH = "upload_auth"
SETTING_CLOCK_FORMAT = "clock_format"
SETTING_SLIDE_SECONDS = "slide_seconds"
SETTING_PICTURE_FIT = "picture_fit"
SETTING_MEDIA_TYPES = "media_types"
SETTING_SCREEN_SCHEDULE = "screen_schedule"
SETTING_SCREEN_OFF_TIME = "screen_off_time"
SETTING_SCREEN_ON_TIME = "screen_on_time"
SETTING_SCREEN_WAKE_TIMEOUT = "screen_wake_timeout"

CLOCK_FORMATS = ("12h", "24h")
# Time each picture stays on screen, offered as touch-friendly presets.
SLIDE_SECONDS_CHOICES = (10.0, 30.0, 60.0, 120.0, 300.0, 600.0, 1800.0)

PICTURE_FIT_BLUR = "blur"
PICTURE_FIT_CROP = "crop"
PICTURE_FIT_MAT = "mat"
PICTURE_FIT_CUSTOM = "custom"
# The mat threshold the "mat" choice restores (the earlier shipped default).
MAT_THRESHOLD = 0.01
# Viewer keys each picture fit choice writes. Blurred edges win over mats in
# the image preparer, so the crop and mat choices turn blur off.
PICTURE_FITS: dict[str, dict[str, Any]] = {
    PICTURE_FIT_BLUR: {"fit": True, "blur_edges": True, "mat_images": False},
    PICTURE_FIT_CROP: {"fit": False, "blur_edges": False, "mat_images": False},
    PICTURE_FIT_MAT: {"fit": False, "blur_edges": False, "mat_images": MAT_THRESHOLD},
}

PASSWORD_MAX_LENGTH = 128
_DEFAULT_TIME_DELAY = 60.0
_DEFAULT_SCREEN_ON_TIME = "07:00"
_DEFAULT_SCREEN_OFF_TIME = "22:00"
# How long a screen woken at night stays on: off, 5 minutes, 30 minutes, 1 hour.
SCREEN_WAKE_TIMEOUT_CHOICES = (0, 300, 1800, 3600)
_DEFAULT_SCREEN_WAKE_TIMEOUT = 300
_SCREEN_TIME_KEYS = {
    SETTING_SCREEN_OFF_TIME: "display_off_time",
    SETTING_SCREEN_ON_TIME: "display_on_time",
}
_MAT_OFF_WORDS = {"false", "no", "off"}


class FrameSettingsError(ValueError):
    """A setting name, value or password the touchscreen may not use."""


@dataclass(frozen=True)
class _ConfigChange:
    """One validated change: the flat keys to store and the nested payload."""

    flat: dict[str, Any]
    nested: dict[str, Any]


def _mat_threshold(raw: Any) -> float | None:
    """Return the mat threshold a ``viewer.mat_images`` value stands for.

    ``None`` means matting is off. ``True`` (mat every picture) is reported as
    ``-1.0`` so it never equals the preset threshold.
    """
    if isinstance(raw, bool):
        return -1.0 if raw else None
    text = str(raw).strip().lower()
    if text in _MAT_OFF_WORDS:
        return None
    if text in {"true", "yes", "on"}:
        return -1.0
    try:
        value = float(text)
    except ValueError:
        return -2.0  # Unparseable: never matches a preset.
    return None if value == 0.0 else value


class FrameSettings:
    """Reads and changes the settings offered on the frame's touchscreen."""

    def __init__(
        self,
        config_repository: IConfigRepository,
        auth_store: BasicAuthStore,
        event_publisher: IEventPublisher,
    ) -> None:
        self._config = config_repository
        self._auth = auth_store
        self._publisher = event_publisher

    def snapshot(self) -> dict[str, Any]:
        """Return the current values in the panel's vocabulary.

        The password itself is never included, only whether one is set.
        """
        auth = self._auth.load()
        return {
            SETTING_UPLOADS: self._config.get_app_config_bool("model.ingest_enabled", False),
            SETTING_UPLOAD_AUTH: self._config.get_app_config_bool(
                "model.ingest_upload_auth", False
            ),
            SETTING_CLOCK_FORMAT: self._clock_format(),
            SETTING_SLIDE_SECONDS: self._slide_seconds(),
            "slide_seconds_choices": list(SLIDE_SECONDS_CHOICES),
            SETTING_PICTURE_FIT: self._picture_fit(),
            SETTING_MEDIA_TYPES: self.media_types(),
            "media_types_choices": list(SUPPORTED_MEDIA_TYPES),
            SETTING_SCREEN_SCHEDULE: self._config.get_app_config_bool(
                "viewer.display_schedule_enabled", False
            ),
            SETTING_SCREEN_OFF_TIME: str(
                self._config.get_app_config("viewer.display_off_time", _DEFAULT_SCREEN_OFF_TIME)
            ),
            SETTING_SCREEN_ON_TIME: str(
                self._config.get_app_config("viewer.display_on_time", _DEFAULT_SCREEN_ON_TIME)
            ),
            SETTING_SCREEN_WAKE_TIMEOUT: self._screen_wake_timeout(),
            "screen_wake_timeout_choices": list(SCREEN_WAKE_TIMEOUT_CHOICES),
            "password_set": auth.enabled and auth.password_set,
            "protection": auth.scope,
        }

    def set_value(self, setting: str, value: Any) -> dict[str, Any]:
        """Validate and apply one setting, then return the new snapshot.

        Raises:
            FrameSettingsError: If the setting is unknown or the value is not
                one it allows.
        """
        change = self._change_for(setting, value)
        for key, stored in change.flat.items():
            self._config.set_app_config(key, stored)
        self._publisher.publish(CommandEvent(command=Command.SET_CONFIG, payload=change.nested))
        logger.info("Touchscreen settings: %s changed to %r", setting, value)
        return self.snapshot()

    def set_password(self, password: str) -> dict[str, Any]:
        """Set or change the web password and make sure protection is on.

        Protection that is already on keeps its scope (Settings only, or the
        whole site); protection that was off is turned on for Settings, the
        same default the web Settings page offers. The username is kept.

        Raises:
            FrameSettingsError: If the password is empty, too long or contains
                control characters.
        """
        if not isinstance(password, str) or not password:
            raise FrameSettingsError("Enter a password.")
        if len(password) > PASSWORD_MAX_LENGTH:
            raise FrameSettingsError(
                f"The password can be at most {PASSWORD_MAX_LENGTH} characters."
            )
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in password):
            raise FrameSettingsError("The password contains characters that cannot be typed.")
        current = self._auth.load()
        scope = current.scope if current.enabled else "settings"
        self._auth.update(scope=scope, username=current.username, password=password)
        logger.info("Touchscreen settings: web password set (protection: %s)", scope)
        return self.snapshot()

    def clear_password(self) -> dict[str, Any]:
        """Turn web password protection off and forget the password."""
        self._auth.clear()
        logger.info("Touchscreen settings: web password protection turned off")
        return self.snapshot()

    def _change_for(self, setting: str, value: Any) -> _ConfigChange:
        if setting in (SETTING_UPLOADS, SETTING_UPLOAD_AUTH):
            if not isinstance(value, bool):
                raise FrameSettingsError(f"{setting} must be on or off.")
            key = "ingest_enabled" if setting == SETTING_UPLOADS else "ingest_upload_auth"
            return _ConfigChange({f"model.{key}": value}, {"model": {key: value}})
        if setting == SETTING_CLOCK_FORMAT:
            if value not in CLOCK_FORMATS:
                raise FrameSettingsError("clock_format must be 12h or 24h.")
            return _ConfigChange(
                {"overlay.plugin_config.clock.clock_format": value},
                {"overlay": {"plugin_config": {"clock": {"clock_format": value}}}},
            )
        if setting == SETTING_SLIDE_SECONDS:
            seconds = self._preset_seconds(value)
            return _ConfigChange({"model.time_delay": seconds}, {"model": {"time_delay": seconds}})
        if setting == SETTING_PICTURE_FIT:
            keys = PICTURE_FITS.get(value) if isinstance(value, str) else None
            if keys is None:
                raise FrameSettingsError("picture_fit must be blur, crop or mat.")
            return _ConfigChange(
                {f"viewer.{key}": stored for key, stored in keys.items()},
                {"viewer": dict(keys)},
            )
        if setting == SETTING_MEDIA_TYPES:
            if value not in SUPPORTED_MEDIA_TYPES:
                raise FrameSettingsError("media_types must be all, images or videos.")
            return _ConfigChange({"model.media_types": value}, {"model": {"media_types": value}})
        if setting == SETTING_SCREEN_SCHEDULE:
            if not isinstance(value, bool):
                raise FrameSettingsError("screen_schedule must be on or off.")
            return _ConfigChange(
                {"viewer.display_schedule_enabled": value},
                {"viewer": {"display_schedule_enabled": value}},
            )
        if setting in _SCREEN_TIME_KEYS:
            hhmm = self._screen_time(value)
            key = _SCREEN_TIME_KEYS[setting]
            return _ConfigChange({f"viewer.{key}": hhmm}, {"viewer": {key: hhmm}})
        if setting == SETTING_SCREEN_WAKE_TIMEOUT:
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or value not in SCREEN_WAKE_TIMEOUT_CHOICES
            ):
                raise FrameSettingsError("screen_wake_timeout must be one of the offered choices.")
            seconds = int(value)
            return _ConfigChange(
                {"viewer.display_wake_timeout": seconds},
                {"viewer": {"display_wake_timeout": seconds}},
            )
        raise FrameSettingsError(f"Unknown setting: {setting!r}")

    def media_types(self) -> str:
        """Return which kinds of media the slideshow shows: all, images or videos."""
        return normalize_media_types(
            self._config.get_app_config("model.media_types", MEDIA_TYPES_ALL)
        )

    @staticmethod
    def _preset_seconds(value: Any) -> float:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise FrameSettingsError("slide_seconds must be a number of seconds.")
        seconds = float(value)
        if not math.isfinite(seconds) or seconds not in SLIDE_SECONDS_CHOICES:
            raise FrameSettingsError("slide_seconds must be one of the offered choices.")
        return seconds

    @staticmethod
    def _screen_time(value: Any) -> str:
        """Validate an ``HH:MM`` time of day and return it zero-padded."""
        text = value.strip() if isinstance(value, str) else ""
        hours, sep, minutes = text.partition(":")
        if (
            sep != ":"
            or not hours.isdigit()
            or not minutes.isdigit()
            or len(hours) > 2
            or len(minutes) != 2
            or int(hours) > 23
            or int(minutes) > 59
        ):
            raise FrameSettingsError("Screen times must be HH:MM, for example 22:00.")
        return f"{int(hours):02d}:{minutes}"

    def _screen_wake_timeout(self) -> int:
        raw = self._config.get_app_config(
            "viewer.display_wake_timeout", _DEFAULT_SCREEN_WAKE_TIMEOUT
        )
        try:
            return max(0, int(float(raw)))
        except (TypeError, ValueError):
            return _DEFAULT_SCREEN_WAKE_TIMEOUT

    def _clock_format(self) -> str:
        raw = self._config.get_app_config("overlay.plugin_config.clock.clock_format", "24h")
        return raw if raw in CLOCK_FORMATS else "24h"

    def _slide_seconds(self) -> float:
        raw = self._config.get_app_config("model.time_delay", _DEFAULT_TIME_DELAY)
        try:
            return float(raw)
        except (TypeError, ValueError):
            return _DEFAULT_TIME_DELAY

    def _picture_fit(self) -> str:
        """Name the current viewer fit keys, or ``custom`` for any other mix."""
        fit = self._config.get_app_config_bool("viewer.fit", False)
        blur = self._config.get_app_config_bool("viewer.blur_edges", False)
        mat = _mat_threshold(self._config.get_app_config("viewer.mat_images", False))
        for name, keys in PICTURE_FITS.items():
            if (
                fit == keys["fit"]
                and blur == keys["blur_edges"]
                and mat == _mat_threshold(keys["mat_images"])
            ):
                return name
        return PICTURE_FIT_CUSTOM
