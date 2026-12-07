"""Display rotation service.

Applies ``viewer.display_rotation`` to the Wayland output and handles the
overlay dock's portrait/landscape button.

The picture renderer (pi3d) and the video worker size their windows once, when
they start, and do not follow a live change of the output size: a rotation
round trip leaves pi3d drawing into a stale viewport. So the rotation is only
ever applied at startup, before the renderer, video worker and overlay are
created, and changing it means restarting Picframe:

* The web Settings page lists ``viewer.display_rotation`` with the other
  restart-required settings and offers to restart the service on save.
* The dock button saves the new rotation and then asks for the restart itself
  (the dock confirms first, since the screen goes blank for a few seconds).

The restart also restarts labwc (the service runs ``labwc --session``), which
resets the output to its normal transform; startup then applies the saved
rotation again. The touchscreen calibration that matches the rotation is
written to labwc's ``rc.xml`` by the pi3d renderer when it starts.
"""

from __future__ import annotations

import logging
from typing import Any

from picframe.core.events.dto import (
    Command,
    CommandEvent,
    State,
    StateEvent,
)
from picframe.core.events.interfaces import IEventPublisher, IEventSubscriber
from picframe.core.models.display import (
    OutputInfo,
    is_portrait,
    normalize_rotation,
    toggled_rotation,
)
from picframe.core.ports import IDisplayOutput
from picframe.core.repositories.interfaces import IConfigRepository

logger = logging.getLogger(__name__)

ROTATION_CONFIG_KEY = "viewer.display_rotation"


class DisplayRotationService:
    """Apply the configured output rotation and toggle it from the dock."""

    def __init__(
        self,
        event_subscriber: IEventSubscriber,
        event_publisher: IEventPublisher,
        config_repository: IConfigRepository,
        display_output: IDisplayOutput,
        output_name: str,
    ) -> None:
        """
        Args:
            event_subscriber: Bus to receive the dock's ``ROTATE_DISPLAY`` command.
            event_publisher: Bus to publish the config change and the restart.
            config_repository: Where ``viewer.display_rotation`` is stored.
            display_output: Adapter that lists and rotates outputs.
            output_name: The output Picframe drives (already resolved).
        """
        self._publisher = event_publisher
        self._config = config_repository
        self._display_output = display_output
        self._output_name = output_name
        self._output: OutputInfo | None = None
        self._applied_rotation = 0
        event_subscriber.subscribe(CommandEvent, self._handle_command_event)
        logger.info("DisplayRotationService initialized for output %s.", output_name)

    def configured_rotation(self) -> int:
        """Return the saved rotation in degrees (0 when unset or invalid)."""
        return normalize_rotation(self._config.get_app_config(ROTATION_CONFIG_KEY, 0))

    def apply_configured_rotation(self) -> None:
        """Rotate the output to the saved rotation.

        Call once at startup, before the renderer, video worker and overlay
        create their windows. Nothing is changed at 0 degrees: the compositor
        has just started (with the service) and the output is already normal.
        """
        self._output = self._find_output()
        rotation = self.configured_rotation()
        if rotation == 0:
            return
        if self._output is None:
            logger.warning(
                "Display rotation %s is set but output %s is not listed; not rotating.",
                rotation,
                self._output_name,
            )
            return
        if self._display_output.set_rotation(self._output_name, rotation):
            self._applied_rotation = rotation

    def dock_state(self) -> dict[str, Any]:
        """Describe the rotation for the overlay dock's orientation button.

        Returns:
            ``available`` (whether the button should be shown), ``rotation``
            (the rotation in effect) and ``portrait`` (whether the picture is
            portrait now, so the button can offer the other orientation).
        """
        output = self._output
        if output is None:
            return {"available": False, "rotation": self._applied_rotation, "portrait": False}
        return {
            "available": True,
            "rotation": self._applied_rotation,
            "portrait": is_portrait(output, self._applied_rotation),
        }

    def _find_output(self) -> OutputInfo | None:
        for output in self._display_output.list_outputs():
            if output.name == self._output_name:
                return output
        return None

    def _handle_command_event(self, event: Any) -> None:
        if not isinstance(event, CommandEvent) or event.command != Command.ROTATE_DISPLAY:
            return
        if self._output is None:
            logger.warning(
                "ROTATE_DISPLAY ignored: output %s cannot be rotated.", self._output_name
            )
            return
        # Toggle from the rotation actually on screen, which is what the dock
        # button offers to change (it differs from the saved value only when
        # applying the saved rotation failed at startup).
        target = toggled_rotation(self._applied_rotation)
        logger.info("Switching display rotation to %s degrees; restarting Picframe.", target)
        # Save before the restart is requested: RESTART_SERVICE is a
        # high-priority command, so a SET_CONFIG published now could be handled
        # after the restart has already begun.
        self._config.set_app_config(ROTATION_CONFIG_KEY, target)
        self._publisher.publish(
            StateEvent(state=State.CONFIG_CHANGED, payload={"updated_sections": ["viewer"]})
        )
        self._publisher.publish(CommandEvent(command=Command.RESTART_SERVICE))
