"""Tests for the DisplayRotationService."""

from typing import Any
from unittest.mock import MagicMock

from picframe.core.events.dto import Command, CommandEvent, State, StateEvent
from picframe.core.models.display import OutputInfo
from picframe.core.services.display_rotation import ROTATION_CONFIG_KEY, DisplayRotationService

DSI = OutputInfo(name="DSI-2", enabled=True, width=1200, height=1920)


class FakeConfig:
    """Minimal config repository holding app config in a dict."""

    def __init__(self, values: dict[str, Any] | None = None) -> None:
        self.values = dict(values or {})

    def get_app_config(self, key: str, default: Any = None) -> Any:
        return self.values.get(key, default)

    def set_app_config(self, key: str, value: Any) -> None:
        self.values[key] = value


def make_service(
    rotation: Any = 0,
    outputs: list[OutputInfo] | None = None,
    set_ok: bool = True,
    order: list[str] | None = None,
) -> tuple[DisplayRotationService, MagicMock, MagicMock, FakeConfig]:
    bus = MagicMock()
    adapter = MagicMock()
    adapter.list_outputs.return_value = [DSI] if outputs is None else outputs
    adapter.set_rotation.return_value = set_ok
    config = FakeConfig({ROTATION_CONFIG_KEY: rotation})
    if order is not None:
        original_set = config.set_app_config

        def tracking_set(key: str, value: Any) -> None:
            order.append("save")
            original_set(key, value)

        config.set_app_config = tracking_set  # type: ignore[method-assign]
        bus.publish.side_effect = lambda event: order.append(type(event).__name__)
    service = DisplayRotationService(bus, bus, config, adapter, "DSI-2")
    return service, bus, adapter, config


def test_subscribes_to_commands() -> None:
    service, bus, _, _ = make_service()
    bus.subscribe.assert_called_once_with(CommandEvent, service._handle_command_event)


def test_configured_rotation_normalizes_invalid_values() -> None:
    assert make_service(rotation="90")[0].configured_rotation() == 90
    assert make_service(rotation=45)[0].configured_rotation() == 0
    assert make_service(rotation=None)[0].configured_rotation() == 0


def test_apply_at_zero_leaves_the_output_alone() -> None:
    service, _, adapter, _ = make_service(rotation=0)
    service.apply_configured_rotation()
    adapter.set_rotation.assert_not_called()
    assert service.dock_state() == {"available": True, "rotation": 0, "portrait": True}


def test_apply_rotates_the_output_to_the_saved_rotation() -> None:
    service, _, adapter, _ = make_service(rotation=90)
    service.apply_configured_rotation()
    adapter.set_rotation.assert_called_once_with("DSI-2", 90)
    assert service.dock_state() == {"available": True, "rotation": 90, "portrait": False}


def test_apply_failure_keeps_the_native_rotation() -> None:
    service, _, _, _ = make_service(rotation=90, set_ok=False)
    service.apply_configured_rotation()
    assert service.dock_state() == {"available": True, "rotation": 0, "portrait": True}


def test_apply_skips_an_output_that_is_not_listed() -> None:
    service, _, adapter, _ = make_service(rotation=90, outputs=[])
    service.apply_configured_rotation()
    adapter.set_rotation.assert_not_called()
    assert service.dock_state()["available"] is False


def test_dock_state_before_apply_is_unavailable() -> None:
    service, _, _, _ = make_service()
    assert service.dock_state()["available"] is False


def test_rotate_display_saves_then_restarts() -> None:
    order: list[str] = []
    service, bus, _, config = make_service(rotation=0, order=order)
    service.apply_configured_rotation()

    service._handle_command_event(CommandEvent(command=Command.ROTATE_DISPLAY))

    assert config.values[ROTATION_CONFIG_KEY] == 90
    assert order == ["save", "StateEvent", "CommandEvent"]
    bus.publish.assert_any_call(
        StateEvent(state=State.CONFIG_CHANGED, payload={"updated_sections": ["viewer"]})
    )
    bus.publish.assert_any_call(CommandEvent(command=Command.RESTART_SERVICE))


def test_rotate_display_from_landscape_goes_back_to_native() -> None:
    service, _, _, config = make_service(rotation=90)
    service.apply_configured_rotation()
    service._handle_command_event(CommandEvent(command=Command.ROTATE_DISPLAY))
    assert config.values[ROTATION_CONFIG_KEY] == 0


def test_rotate_display_is_ignored_without_an_output() -> None:
    service, bus, _, config = make_service(rotation=0, outputs=[])
    service.apply_configured_rotation()
    service._handle_command_event(CommandEvent(command=Command.ROTATE_DISPLAY))
    assert config.values[ROTATION_CONFIG_KEY] == 0
    bus.publish.assert_not_called()


def test_other_commands_are_ignored() -> None:
    service, bus, _, config = make_service(rotation=0)
    service.apply_configured_rotation()
    service._handle_command_event(CommandEvent(command=Command.NEXT))
    assert config.values[ROTATION_CONFIG_KEY] == 0
    bus.publish.assert_not_called()
