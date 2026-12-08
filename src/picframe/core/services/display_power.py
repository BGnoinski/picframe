"""
Display Power Manager Service.

This module provides the `DisplayPowerManager` service, which subscribes
to the Event Bus and delegates display power commands to the injected
Hardware Abstraction Layer (HAL) adapter.
"""

import logging
from collections.abc import Callable
from typing import Any

from picframe.core.events.dto import (
    Command,
    CommandEvent,
    DisplayPowerEvent,
    State,
    StateEvent,
)
from picframe.core.events.interfaces import IEventPublisher, IEventSubscriber
from picframe.core.models.display import AUTO_OUTPUT
from picframe.core.ports import IDisplayPower
from picframe.core.repositories.interfaces import IConfigRepository

logger = logging.getLogger(__name__)


class DisplayPowerManager:
    """
    Service responsible for managing the physical display power state.
    """

    def __init__(
        self,
        event_bus: IEventSubscriber,
        display_power_adapter: IDisplayPower,
        config_repository: IConfigRepository | None = None,
        event_publisher: IEventPublisher | None = None,
        output_resolver: Callable[[str], str] | None = None,
    ) -> None:
        """
        Initialize the DisplayPowerManager.

        Args:
            event_bus: The event bus subscriber interface.
            display_power_adapter: The injected HAL adapter for display power.
            config_repository: Source of ``viewer.display_hdmi`` on config changes.
            event_publisher: Publisher for playback and display power events.
            output_resolver: Turns a configured output name (or "auto") into
                the output to drive; the configured value is used as-is when
                omitted.
        """
        self._event_bus = event_bus
        self._adapter = display_power_adapter
        self._config_repository = config_repository
        self._event_publisher = event_publisher
        self._output_resolver = output_resolver
        self._subscribe()
        logger.info("DisplayPowerManager initialized.")

    def _subscribe(self) -> None:
        """Subscribe to relevant events on the Event Bus."""
        self._event_bus.subscribe(CommandEvent, self._handle_command_event)
        self._event_bus.subscribe(StateEvent, self._handle_state_event)

    def _handle_command_event(self, event: Any) -> None:
        """
        Handle incoming CommandEvents.

        Args:
            event: The CommandEvent instance.
        """
        if not isinstance(event, CommandEvent):
            return

        if event.command == Command.DISPLAY_ON:
            logger.info("DisplayPowerManager: Received DISPLAY_ON command.")
            if self._adapter.is_on():
                logger.debug("DisplayPowerManager: Display already ON; ignoring DISPLAY_ON.")
                return
            # Asked before waking: how the screen was blanked.
            backlight_only = self._adapter.sleeps_with_backlight()
            self._adapter.turn_on()
            self._publish_playback_command(Command.PLAY)
            self._publish_display_power_event(power_on=True, backlight_only=backlight_only)
        elif event.command == Command.DISPLAY_OFF:
            logger.info("DisplayPowerManager: Received DISPLAY_OFF command.")
            if not self._adapter.is_on():
                logger.debug("DisplayPowerManager: Display already OFF; ignoring DISPLAY_OFF.")
                return
            self._adapter.turn_off()
            self._publish_playback_command(Command.PAUSE)
            self._publish_display_power_event(
                power_on=False, backlight_only=self._adapter.sleeps_with_backlight()
            )
        elif event.command == Command.DISPLAY_TOGGLE:
            logger.info("DisplayPowerManager: Received DISPLAY_TOGGLE command.")
            waking = not self._adapter.is_on()
            backlight_only = self._adapter.sleeps_with_backlight() if waking else False
            self._adapter.toggle()
            power_on = self._adapter.is_on()
            if not power_on:
                backlight_only = self._adapter.sleeps_with_backlight()
            self._publish_playback_command(Command.PLAY if power_on else Command.PAUSE)
            self._publish_display_power_event(power_on=power_on, backlight_only=backlight_only)
        elif event.command == Command.SET_BRIGHTNESS:
            if event.payload is not None:
                try:
                    brightness = float(event.payload)
                    # Ensure brightness is within 0.0 to 1.0 bounds
                    brightness = max(0.0, min(1.0, brightness))
                    logger.info(
                        "DisplayPowerManager: Received SET_BRIGHTNESS command (%s).",
                        brightness,
                    )
                    self._adapter.set_brightness(brightness)
                except ValueError:
                    logger.error(
                        "DisplayPowerManager: Invalid brightness payload: %s",
                        event.payload,
                    )

    def _publish_playback_command(self, command: Command) -> None:
        if self._event_publisher is None:
            return
        self._event_publisher.publish(CommandEvent(command=command))

    def _publish_display_power_event(self, *, power_on: bool, backlight_only: bool = False) -> None:
        """Publish a :class:`DisplayPowerEvent` after a real display state change.

        Subscribers (e.g. the WebKitGTK overlay worker) use this to rebuild
        surfaces that are bound to a specific Wayland output and would otherwise
        be orphaned when the compositor destroys and recreates that output on a
        display power-cycle. ``backlight_only`` tells them the output stayed up.
        Not published on the idempotent "already in that state" skip branches.
        """
        if self._event_publisher is None:
            return
        self._event_publisher.publish(
            DisplayPowerEvent(power_on=power_on, backlight_only=backlight_only)
        )

    def _handle_state_event(self, event: Any) -> None:
        """Retarget display-power commands after live viewer config changes."""
        if not isinstance(event, StateEvent):
            return
        if event.state != State.CONFIG_CHANGED or self._config_repository is None:
            return
        payload = event.payload if isinstance(event.payload, dict) else {}
        updated_sections = payload.get("updated_sections", [])
        if "viewer" not in updated_sections:
            return

        display_output = str(
            self._config_repository.get_app_config("viewer.display_hdmi", AUTO_OUTPUT)
        )
        if self._output_resolver is not None:
            display_output = self._output_resolver(display_output)
        self._adapter.set_display_output(display_output)
        self._adapter.set_sleep_mode(
            str(self._config_repository.get_app_config("viewer.display_sleep", "auto"))
        )
