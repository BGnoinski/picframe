import json
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from picframe.api.models import AppConfig


def test_model_ingest_defaults_match_seed_config() -> None:
    seed_path = Path(__file__).parents[2] / "src" / "picframe" / "config" / "default_config.yaml"
    seed_model = yaml.safe_load(seed_path.read_text(encoding="utf-8"))["model"]
    model = AppConfig().model.model_dump()

    ingest_keys = [key for key in model if key.startswith("ingest_")]

    assert ingest_keys
    for key in ingest_keys:
        assert seed_model[key] == model[key], key


def test_model_ingest_settings_round_trip() -> None:
    config = AppConfig(model={"ingest_enabled": True, "ingest_pause_temperature": 70})

    assert config.model.ingest_enabled is True
    assert config.model.ingest_pause_temperature == 70.0
    assert config.model.ingest_dir == "~/.picframe/incoming"


def test_viewer_display_schedule_defaults_match_seed_config() -> None:
    seed_path = Path(__file__).parents[2] / "src" / "picframe" / "config" / "default_config.yaml"
    seed_viewer = yaml.safe_load(seed_path.read_text(encoding="utf-8"))["viewer"]
    viewer = AppConfig().viewer.model_dump()

    for key in ("display_schedule_enabled", "display_on_time", "display_off_time"):
        assert seed_viewer[key] == viewer[key], key


def test_model_time_delay_defaults_to_one_minute_in_model_and_seed() -> None:
    seed_path = Path(__file__).parents[2] / "src" / "picframe" / "config" / "default_config.yaml"
    seed_model = yaml.safe_load(seed_path.read_text(encoding="utf-8"))["model"]

    assert AppConfig().model.time_delay == 60.0
    assert seed_model["time_delay"] == 60.0


def test_viewer_defaults_show_whole_picture_with_blurred_edges() -> None:
    config = AppConfig()

    assert config.viewer.fit is True
    assert config.viewer.blur_edges is True
    assert config.viewer.mat_images is False


def test_viewer_display_output_defaults_match_seed_config() -> None:
    seed_path = Path(__file__).parents[2] / "src" / "picframe" / "config" / "default_config.yaml"
    seed_viewer = yaml.safe_load(seed_path.read_text(encoding="utf-8"))["viewer"]
    viewer = AppConfig().viewer.model_dump()

    for key in ("display_hdmi", "display_rotation"):
        assert seed_viewer[key] == viewer[key], key
    assert viewer["display_rotation"] == 0


def test_frontend_config_schema_lists_display_rotation() -> None:
    schema_path = Path(__file__).parents[2] / "frontend" / "src" / "configSchema.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))

    rotation = schema["viewer"]["display_rotation"]
    assert rotation["type"] == "integer"
    assert rotation["options"] == [0, 90, 180, 270]


def test_viewer_mat_images_preserves_boolean_disabled() -> None:
    config = AppConfig(viewer={"mat_images": False})

    assert config.viewer.mat_images is False


def test_viewer_mat_images_preserves_boolean_always() -> None:
    config = AppConfig(viewer={"mat_images": True})

    assert config.viewer.mat_images is True


def test_viewer_mat_images_accepts_threshold_and_legacy_strings() -> None:
    threshold = AppConfig(viewer={"mat_images": 0.2})
    disabled = AppConfig(viewer={"mat_images": "off"})
    always = AppConfig(viewer={"mat_images": "on"})

    assert threshold.viewer.mat_images == 0.2
    assert disabled.viewer.mat_images == "off"
    assert always.viewer.mat_images == "on"


def test_frontend_config_schema_allows_boolean_mat_images() -> None:
    schema_path = Path(__file__).parents[2] / "frontend" / "src" / "configSchema.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))

    mat_images = schema["viewer"]["mat_images"]
    assert mat_images["type"] == "float"
    assert "boolean" in mat_images["acceptedTypes"]
    assert "float" in mat_images["acceptedTypes"]


def test_model_media_types_default_matches_seed_config() -> None:
    seed_path = Path(__file__).parents[2] / "src" / "picframe" / "config" / "default_config.yaml"
    seed_model = yaml.safe_load(seed_path.read_text(encoding="utf-8"))["model"]

    assert AppConfig().model.media_types == "all"
    assert seed_model["media_types"] == "all"


def test_model_media_types_accepts_only_known_choices() -> None:
    for choice in ("all", "images", "videos"):
        assert AppConfig(model={"media_types": choice}).model.media_types == choice
    with pytest.raises(ValidationError):
        AppConfig(model={"media_types": "photos"})


def test_frontend_config_schema_lists_media_types() -> None:
    schema_path = Path(__file__).parents[2] / "frontend" / "src" / "configSchema.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))

    assert schema["model"]["media_types"] == {
        "type": "select",
        "options": ["all", "images", "videos"],
    }


def test_viewer_display_wake_timeout_default_matches_seed_config() -> None:
    seed_path = Path(__file__).parents[2] / "src" / "picframe" / "config" / "default_config.yaml"
    seed_viewer = yaml.safe_load(seed_path.read_text(encoding="utf-8"))["viewer"]

    assert AppConfig().viewer.display_wake_timeout == 300
    assert seed_viewer["display_wake_timeout"] == 300
    with pytest.raises(ValidationError):
        AppConfig(viewer={"display_wake_timeout": -1})


def test_frontend_config_schema_lists_display_wake_timeout() -> None:
    schema_path = Path(__file__).parents[2] / "frontend" / "src" / "configSchema.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))

    assert schema["viewer"]["display_wake_timeout"] == {
        "type": "integer",
        "options": [0, 300, 1800, 3600],
    }
