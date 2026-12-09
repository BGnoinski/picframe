"""Tests for the settings the frame's touchscreen may change."""

import json
from pathlib import Path
from typing import Any

import pytest

from picframe.core.events.dto import Command, CommandEvent
from picframe.core.services.basic_auth import BasicAuthStore
from picframe.core.services.frame_settings import (
    SLIDE_SECONDS_CHOICES,
    FrameSettings,
    FrameSettingsError,
)
from picframe.core.services.resource_paths import ResourcePaths


class MemoryConfig:
    """In-memory stand-in for the config repository (values as stored)."""

    def __init__(self, values: dict[str, Any] | None = None) -> None:
        self.values: dict[str, Any] = dict(values or {})

    def get_app_config(self, key: str, default: Any = None) -> Any:
        return self.values.get(key, default)

    def get_app_config_bool(self, key: str, default: bool = False) -> bool:
        value = self.values.get(key, default)
        if isinstance(value, str):
            return value.lower() in ("true", "1", "t", "y", "yes")
        return bool(value)

    def set_app_config(self, key: str, value: Any) -> None:
        self.values[key] = value


class RecordingPublisher:
    def __init__(self) -> None:
        self.events: list[Any] = []

    def publish(self, event: Any) -> None:
        self.events.append(event)


DEFAULTS = {
    "model.ingest_enabled": False,
    "model.ingest_upload_auth": False,
    "model.time_delay": 200.0,
    "viewer.fit": True,
    "viewer.blur_edges": True,
    "viewer.mat_images": False,
}


@pytest.fixture
def auth_store(tmp_path: Path) -> BasicAuthStore:
    return BasicAuthStore(ResourcePaths.from_base_dir(tmp_path))


@pytest.fixture
def config() -> MemoryConfig:
    return MemoryConfig(DEFAULTS)


@pytest.fixture
def publisher() -> RecordingPublisher:
    return RecordingPublisher()


@pytest.fixture
def settings(
    config: MemoryConfig, auth_store: BasicAuthStore, publisher: RecordingPublisher
) -> FrameSettings:
    return FrameSettings(config, auth_store, publisher)


def stored_auth(store: BasicAuthStore) -> dict[str, Any]:
    return json.loads(store.path.read_text(encoding="utf-8"))


def test_snapshot_reports_current_values(settings: FrameSettings) -> None:
    assert settings.snapshot() == {
        "uploads": False,
        "upload_auth": False,
        "clock_format": "24h",
        "slide_seconds": 200.0,
        "slide_seconds_choices": list(SLIDE_SECONDS_CHOICES),
        "picture_fit": "blur",
        "media_types": "all",
        "media_types_choices": ["all", "images", "videos"],
        "screen_schedule": False,
        "screen_off_time": "22:00",
        "screen_on_time": "07:00",
        "screen_wake_timeout": 300,
        "screen_wake_timeout_choices": [0, 300, 1800, 3600],
        "password_set": False,
        "protection": "none",
    }


@pytest.mark.parametrize(
    ("setting", "value", "flat", "nested"),
    [
        ("uploads", True, {"model.ingest_enabled": True}, {"model": {"ingest_enabled": True}}),
        (
            "upload_auth",
            True,
            {"model.ingest_upload_auth": True},
            {"model": {"ingest_upload_auth": True}},
        ),
        (
            "clock_format",
            "12h",
            {"overlay.plugin_config.clock.clock_format": "12h"},
            {"overlay": {"plugin_config": {"clock": {"clock_format": "12h"}}}},
        ),
        ("slide_seconds", 30, {"model.time_delay": 30.0}, {"model": {"time_delay": 30.0}}),
        (
            "media_types",
            "videos",
            {"model.media_types": "videos"},
            {"model": {"media_types": "videos"}},
        ),
        (
            "media_types",
            "images",
            {"model.media_types": "images"},
            {"model": {"media_types": "images"}},
        ),
        (
            "screen_schedule",
            True,
            {"viewer.display_schedule_enabled": True},
            {"viewer": {"display_schedule_enabled": True}},
        ),
        (
            "screen_schedule",
            False,
            {"viewer.display_schedule_enabled": False},
            {"viewer": {"display_schedule_enabled": False}},
        ),
        (
            "screen_off_time",
            "23:30",
            {"viewer.display_off_time": "23:30"},
            {"viewer": {"display_off_time": "23:30"}},
        ),
        (
            "screen_on_time",
            "06:15",
            {"viewer.display_on_time": "06:15"},
            {"viewer": {"display_on_time": "06:15"}},
        ),
        (
            "screen_wake_timeout",
            1800,
            {"viewer.display_wake_timeout": 1800},
            {"viewer": {"display_wake_timeout": 1800}},
        ),
        (
            "screen_wake_timeout",
            0,
            {"viewer.display_wake_timeout": 0},
            {"viewer": {"display_wake_timeout": 0}},
        ),
    ],
)
def test_set_value_stores_and_publishes_the_change(
    settings: FrameSettings,
    config: MemoryConfig,
    publisher: RecordingPublisher,
    setting: str,
    value: Any,
    flat: dict[str, Any],
    nested: dict[str, Any],
) -> None:
    snapshot = settings.set_value(setting, value)

    for key, stored in flat.items():
        assert config.values[key] == stored
    assert publisher.events == [CommandEvent(command=Command.SET_CONFIG, payload=nested)]
    # The answer already reflects the change, before the bus delivers it.
    assert snapshot[setting] == (float(value) if setting == "slide_seconds" else value)


@pytest.mark.parametrize(
    ("choice", "keys"),
    [
        ("blur", {"fit": True, "blur_edges": True, "mat_images": False}),
        ("crop", {"fit": False, "blur_edges": False, "mat_images": False}),
        ("mat", {"fit": False, "blur_edges": False, "mat_images": 0.01}),
    ],
)
def test_picture_fit_choice_maps_to_viewer_keys(
    settings: FrameSettings,
    config: MemoryConfig,
    publisher: RecordingPublisher,
    choice: str,
    keys: dict[str, Any],
) -> None:
    config.values.update({"viewer.fit": "x", "viewer.blur_edges": "x", "viewer.mat_images": 0.3})

    snapshot = settings.set_value("picture_fit", choice)

    for key, value in keys.items():
        assert config.values[f"viewer.{key}"] == value
    assert publisher.events == [CommandEvent(command=Command.SET_CONFIG, payload={"viewer": keys})]
    assert snapshot["picture_fit"] == choice


@pytest.mark.parametrize(
    ("stored", "expected"),
    [
        ({"viewer.fit": True, "viewer.blur_edges": True, "viewer.mat_images": "off"}, "blur"),
        ({"viewer.fit": False, "viewer.blur_edges": False, "viewer.mat_images": 0}, "crop"),
        ({"viewer.fit": False, "viewer.blur_edges": False, "viewer.mat_images": "0.01"}, "mat"),
        ({"viewer.fit": True, "viewer.blur_edges": False, "viewer.mat_images": False}, "custom"),
        ({"viewer.fit": False, "viewer.blur_edges": False, "viewer.mat_images": True}, "custom"),
        ({"viewer.fit": False, "viewer.blur_edges": False, "viewer.mat_images": 0.2}, "custom"),
    ],
)
def test_picture_fit_names_the_current_combination(
    settings: FrameSettings, config: MemoryConfig, stored: dict[str, Any], expected: str
) -> None:
    config.values.update(stored)
    assert settings.snapshot()["picture_fit"] == expected


@pytest.mark.parametrize(
    ("setting", "value"),
    [
        ("uploads", "yes"),
        ("upload_auth", 1),
        ("clock_format", "13h"),
        ("slide_seconds", 45),
        ("slide_seconds", True),
        ("slide_seconds", "30"),
        ("slide_seconds", float("nan")),
        ("picture_fit", "custom"),
        ("picture_fit", None),
        ("media_types", "photos"),
        ("media_types", "IMAGES"),
        ("media_types", None),
        ("screen_schedule", "true"),
        ("screen_schedule", 1),
        ("screen_schedule", None),
        ("screen_off_time", "24:00"),
        ("screen_off_time", "22:60"),
        ("screen_off_time", "10pm"),
        ("screen_off_time", "22:0"),
        ("screen_on_time", 700),
        ("screen_on_time", None),
        ("screen_wake_timeout", 600),
        ("screen_wake_timeout", "300"),
        ("screen_wake_timeout", True),
        ("viewer.fit", True),
        ("http.password", "x"),
    ],
)
def test_set_value_rejects_anything_not_offered(
    settings: FrameSettings,
    config: MemoryConfig,
    publisher: RecordingPublisher,
    setting: str,
    value: Any,
) -> None:
    before = dict(config.values)
    with pytest.raises(FrameSettingsError):
        settings.set_value(setting, value)
    assert config.values == before
    assert publisher.events == []


def test_snapshot_shows_a_non_preset_slide_time(
    settings: FrameSettings, config: MemoryConfig
) -> None:
    config.values["model.time_delay"] = 45
    assert settings.snapshot()["slide_seconds"] == 45.0


def test_set_password_turns_settings_protection_on(
    settings: FrameSettings, auth_store: BasicAuthStore
) -> None:
    snapshot = settings.set_password("s3cret pw")

    saved = stored_auth(auth_store)
    assert saved["password"] == "s3cret pw"
    assert saved["scope"] == "settings"
    assert saved["username"] == "admin"
    assert snapshot["password_set"] is True
    assert snapshot["protection"] == "settings"
    assert "s3cret pw" not in json.dumps(snapshot)


def test_set_password_keeps_the_existing_scope_and_username(
    settings: FrameSettings, auth_store: BasicAuthStore
) -> None:
    auth_store.update(scope="site", username="owner", password="old")

    settings.set_password("new")

    saved = stored_auth(auth_store)
    assert saved == {"enabled": True, "username": "owner", "password": "new", "scope": "site"}


@pytest.mark.parametrize("password", ["", "a" * 129, "tab\there", 5])
def test_set_password_rejects_unusable_passwords(
    settings: FrameSettings, auth_store: BasicAuthStore, password: Any
) -> None:
    with pytest.raises(FrameSettingsError):
        settings.set_password(password)
    assert not auth_store.path.exists()


def test_clear_password_turns_protection_off_and_forgets_it(
    settings: FrameSettings, auth_store: BasicAuthStore
) -> None:
    auth_store.update(scope="settings", username="owner", password="old")

    snapshot = settings.clear_password()

    saved = stored_auth(auth_store)
    assert saved == {"enabled": False, "username": "owner", "password": "", "scope": "none"}
    assert snapshot["password_set"] is False
    assert snapshot["protection"] == "none"
    assert auth_store.verify_authorization_header(None) is True


def test_media_types_reads_the_stored_choice(settings: FrameSettings, config: MemoryConfig) -> None:
    assert settings.media_types() == "all"
    config.values["model.media_types"] = "videos"
    assert settings.media_types() == "videos"
    config.values["model.media_types"] = "nonsense"
    assert settings.media_types() == "all"


def test_snapshot_defaults_slide_time_to_sixty_seconds(
    auth_store: BasicAuthStore, publisher: RecordingPublisher
) -> None:
    settings = FrameSettings(MemoryConfig({}), auth_store, publisher)
    assert settings.snapshot()["slide_seconds"] == 60.0


def test_snapshot_reports_the_screen_schedule_times(
    settings: FrameSettings, config: MemoryConfig
) -> None:
    config.values.update(
        {
            "viewer.display_schedule_enabled": "true",
            "viewer.display_off_time": "23:30",
            "viewer.display_on_time": "06:15",
        }
    )
    snapshot = settings.snapshot()
    assert snapshot["screen_schedule"] is True
    assert snapshot["screen_off_time"] == "23:30"
    assert snapshot["screen_on_time"] == "06:15"


def test_screen_time_is_stored_zero_padded(settings: FrameSettings, config: MemoryConfig) -> None:
    snapshot = settings.set_value("screen_on_time", "7:05")
    assert config.values["viewer.display_on_time"] == "07:05"
    assert snapshot["screen_on_time"] == "07:05"


def test_snapshot_reports_a_stored_wake_timeout(
    settings: FrameSettings, config: MemoryConfig
) -> None:
    config.values["viewer.display_wake_timeout"] = "3600"
    assert settings.snapshot()["screen_wake_timeout"] == 3600
