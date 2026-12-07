"""Tests for the wlr-randr based Wayland output adapter."""

import json
import subprocess
from typing import Any

from picframe.core.models.display import OutputInfo
from picframe.infrastructure.os.wayland_output import (
    WaylandDisplayOutput,
    parse_wlr_randr_json,
    parse_wlr_randr_text,
)

# Trimmed from a Raspberry Pi 5 with the Touch Display 2 (wlr-randr --json).
PI_JSON = json.dumps(
    [
        {
            "name": "DSI-2",
            "description": "(null) (null) (DSI-2)",
            "enabled": True,
            "modes": [
                {
                    "width": 1200,
                    "height": 1920,
                    "refresh": 60.018,
                    "preferred": True,
                    "current": True,
                }
            ],
            "transform": "normal",
        }
    ]
)

# The plain listing of the same host.
PI_TEXT = """DSI-2 "(null) (null) (DSI-2)"
  Make: (null)
  Physical size: 135x216 mm
  Enabled: yes
  Modes:
    1200x1920 px, 60.018002 Hz (preferred, current)
  Position: 0,0
  Transform: 90
  Scale: 1.000000
HDMI-A-1 "Samsung (HDMI-A-1)"
  Enabled: no
  Modes:
    1920x1080 px, 60.000000 Hz (preferred)
    1280x720 px, 60.000000 Hz
"""


def completed(returncode: int, stdout: str = "", stderr: str = "") -> Any:
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


class FakeRunner:
    """Answers wlr-randr calls from a queue and records the commands."""

    def __init__(self, *results: Any) -> None:
        self.results = list(results)
        self.commands: list[list[str]] = []

    def __call__(self, command: list[str], **kwargs: Any) -> Any:
        self.commands.append(command)
        result = self.results.pop(0)
        if isinstance(result, BaseException):
            raise result
        return result


def test_parse_json_reads_name_state_mode_and_transform() -> None:
    assert parse_wlr_randr_json(PI_JSON) == [
        OutputInfo(name="DSI-2", enabled=True, width=1200, height=1920, transform="normal")
    ]


def test_parse_json_ignores_entries_without_a_name() -> None:
    assert parse_wlr_randr_json(json.dumps([{"enabled": True}, "junk"])) == []


def test_parse_json_returns_nothing_for_a_non_list() -> None:
    assert parse_wlr_randr_json("{}") == []


def test_parse_text_reads_each_output() -> None:
    assert parse_wlr_randr_text(PI_TEXT) == [
        OutputInfo(name="DSI-2", enabled=True, width=1200, height=1920, transform="90"),
        OutputInfo(name="HDMI-A-1", enabled=False, width=0, height=0, transform="normal"),
    ]


def test_list_outputs_prefers_json() -> None:
    runner = FakeRunner(completed(0, PI_JSON))
    outputs = WaylandDisplayOutput(runner=runner).list_outputs()
    assert [o.name for o in outputs] == ["DSI-2"]
    assert runner.commands == [["wlr-randr", "--json"]]


def test_list_outputs_falls_back_to_text_when_json_is_unsupported() -> None:
    runner = FakeRunner(completed(1, stderr="unknown option"), completed(0, PI_TEXT))
    outputs = WaylandDisplayOutput(runner=runner).list_outputs()
    assert [o.name for o in outputs] == ["DSI-2", "HDMI-A-1"]
    assert runner.commands == [["wlr-randr", "--json"], ["wlr-randr"]]


def test_list_outputs_falls_back_to_text_when_json_is_garbage() -> None:
    runner = FakeRunner(completed(0, "not json"), completed(0, PI_TEXT))
    assert len(WaylandDisplayOutput(runner=runner).list_outputs()) == 2


def test_list_outputs_is_empty_when_wlr_randr_fails() -> None:
    runner = FakeRunner(completed(1), completed(1, stderr="failed to connect to display"))
    assert WaylandDisplayOutput(runner=runner).list_outputs() == []


def test_list_outputs_is_empty_when_wlr_randr_is_missing() -> None:
    runner = FakeRunner(FileNotFoundError("wlr-randr"))
    assert WaylandDisplayOutput(runner=runner).list_outputs() == []


def test_list_outputs_is_empty_on_timeout() -> None:
    runner = FakeRunner(subprocess.TimeoutExpired(cmd="wlr-randr", timeout=5))
    assert WaylandDisplayOutput(runner=runner).list_outputs() == []


def test_resolve_name_picks_the_dsi_panel_for_auto() -> None:
    runner = FakeRunner(completed(0, PI_JSON))
    assert WaylandDisplayOutput(runner=runner).resolve_name("auto") == "DSI-2"


def test_resolve_name_replaces_the_legacy_default_on_a_dsi_host() -> None:
    runner = FakeRunner(completed(0, PI_JSON))
    assert WaylandDisplayOutput(runner=runner).resolve_name("HDMI-A-1") == "DSI-2"


def test_set_rotation_runs_wlr_randr_transform() -> None:
    runner = FakeRunner(completed(0))
    assert WaylandDisplayOutput(runner=runner).set_rotation("DSI-2", 90) is True
    assert runner.commands == [["wlr-randr", "--output", "DSI-2", "--transform", "90"]]


def test_set_rotation_zero_uses_the_normal_transform() -> None:
    runner = FakeRunner(completed(0))
    WaylandDisplayOutput(runner=runner).set_rotation("DSI-2", 0)
    assert runner.commands[0][-1] == "normal"


def test_set_rotation_reports_a_wlr_randr_failure() -> None:
    runner = FakeRunner(completed(1, stderr="unknown output"))
    assert WaylandDisplayOutput(runner=runner).set_rotation("DSI-9", 90) is False


def test_set_rotation_reports_a_missing_wlr_randr() -> None:
    runner = FakeRunner(FileNotFoundError("wlr-randr"))
    assert WaylandDisplayOutput(runner=runner).set_rotation("DSI-2", 90) is False
