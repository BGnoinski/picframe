"""Tests for the WebKitOverlayRenderer IPC client (mocked worker + probe)."""

import json
import logging
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from picframe.core.events.dto import (
    RENDER_PARK_VIDEO_REVEAL,
    RENDER_PROMOTE_VIDEO_REVEAL,
    RENDER_WAKE_VIDEO_REVEAL,
    Command,
    CommandEvent,
    CurrentMediaChangedEvent,
    DisplayPowerEvent,
    OverlayConfigChangedEvent,
    OverlayVisibilityChangedEvent,
    RenderCommand,
    State,
    StateEvent,
    SystemErrorEvent,
)
from picframe.core.exceptions import NetworkError
from picframe.core.models.media import DisplayItem, MediaItem, MediaType
from picframe.core.models.network import NetworkStatus, WifiNetwork
from picframe.core.models.overlay import PluginDescriptor
from picframe.core.renderers import webkit_overlay_renderer as wor
from picframe.core.renderers.overlay_ipc import (
    INPUT_ACTION_DISPLAY_OFF,
    INPUT_ACTION_NEXT,
    INPUT_ACTION_PREV,
    INPUT_ACTION_REBOOT_HOST,
    INPUT_ACTION_RESTART_SERVICE,
    INPUT_ACTION_ROTATE_DISPLAY,
    INPUT_ACTION_SHOW_IMAGES,
    INPUT_ACTION_SHOW_VIDEOS,
    INPUT_ACTION_SHUTDOWN_HOST,
    INPUT_ACTION_STOP,
    INPUT_ACTION_TOGGLE,
    InputEvent,
    MediaChangedCommand,
    NetworkRequestEvent,
    NetworkResultCommand,
    OnScreenPluginsChangedEvent,
    OverlayErrorEvent,
    PlaybackStateChangedCommand,
    ReadyEvent,
    SetConfigCommand,
    SettingsRequestEvent,
    SettingsResultCommand,
    VisiblePluginsChangedEvent,
)
from picframe.core.renderers.webkit_overlay_renderer import (
    WebKitOverlayRenderer,
    _command_for_input_action,
    _layer_shell_typelib_present,
    _resolve_layer_shell_so,
)
from picframe.core.services.frame_settings import FrameSettingsError
from picframe.core.utils.qr_code import qr_matrix
from picframe.infrastructure.overlay.plugin_loader import PluginLoader


@pytest.fixture
def mock_publisher() -> MagicMock:
    return MagicMock()


@pytest.fixture
def mock_subscriber() -> MagicMock:
    return MagicMock()


@pytest.fixture
def plugin_loader(tmp_path) -> PluginLoader:
    return PluginLoader(tmp_path)


@pytest.fixture(autouse=True)
def disable_listener_thread(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the real IPC listener thread from spinning against a mocked conn."""
    monkeypatch.setattr(WebKitOverlayRenderer, "_listen_for_events", lambda self: None)


def make_renderer(
    mock_publisher: MagicMock,
    mock_subscriber: MagicMock,
    plugin_loader: PluginLoader,
    tmp_path,
    *,
    available: bool = True,
) -> WebKitOverlayRenderer:
    renderer = WebKitOverlayRenderer(
        event_publisher=mock_publisher,
        event_subscriber=mock_subscriber,
        plugin_loader=plugin_loader,
        html_dir=str(tmp_path),
        plugin_dir=str(tmp_path),
        ws_port=9000,
        overlay_config={"enabled": True},
    )
    renderer._availability = available
    return renderer


@patch("picframe.core.renderers.webkit_overlay_renderer.subprocess.Popen")
@patch("picframe.core.renderers.webkit_overlay_renderer.Client")
@patch("picframe.core.renderers.webkit_overlay_renderer.os.path.exists", return_value=True)
def test_start_spawns_worker_and_applies_initial_config(
    mock_exists: MagicMock,
    mock_client: MagicMock,
    mock_popen: MagicMock,
    mock_publisher: MagicMock,
    mock_subscriber: MagicMock,
    plugin_loader: PluginLoader,
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The resolver shells out to ldconfig (subprocess.run -> Popen); since Popen
    # is mocked here, short-circuit it so no LD_PRELOAD is injected.
    monkeypatch.setattr(wor, "_resolve_layer_shell_so", lambda: None)
    renderer = make_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path)

    renderer.start()

    mock_popen.assert_called_once()
    args = mock_popen.call_args[0][0]
    assert "--socket" in args and "--html-dir" in args and "--plugin-dir" in args
    assert mock_popen.call_args.kwargs["env"]["GDK_BACKEND"] == "wayland"
    subscribed_types = {call.args[0] for call in mock_subscriber.subscribe.call_args_list}
    assert OverlayConfigChangedEvent in subscribed_types
    assert RenderCommand in subscribed_types
    assert CurrentMediaChangedEvent in subscribed_types
    assert StateEvent in subscribed_types  # #783: playback-state bridge
    assert CommandEvent in subscribed_types
    sent = mock_client.return_value.send.call_args_list[-1][0][0]
    assert '"type": "set_config"' in sent


def test_start_when_unavailable_publishes_system_error_and_does_not_spawn(
    mock_publisher: MagicMock,
    mock_subscriber: MagicMock,
    plugin_loader: PluginLoader,
    tmp_path,
) -> None:
    renderer = make_renderer(
        mock_publisher, mock_subscriber, plugin_loader, tmp_path, available=False
    )
    with patch.object(wor, "subprocess") as mock_sub:
        renderer.start()
        mock_sub.Popen.assert_not_called()
    mock_publisher.publish.assert_called_once()
    event = mock_publisher.publish.call_args[0][0]
    assert isinstance(event, SystemErrorEvent)
    assert event.code == "webkit_unavailable"


def test_is_available_caches_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = {"n": 0}

    def fake_probe() -> bool:
        calls["n"] += 1
        return False

    monkeypatch.setattr(wor, "_probe_webkit", fake_probe)
    renderer = WebKitOverlayRenderer(MagicMock(), MagicMock(), PluginLoader("/tmp"), "/h", "/p")
    assert renderer.is_available() is False
    assert renderer.is_available() is False
    assert calls["n"] == 1


def test_list_plugins_delegates_to_loader(
    mock_publisher: MagicMock,
    mock_subscriber: MagicMock,
    plugin_loader: PluginLoader,
    tmp_path,
) -> None:
    renderer = make_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path)
    assert renderer.list_plugins() == []
    with patch.object(plugin_loader, "list_plugins", return_value=[PluginDescriptor(id="clock")]):
        assert [p.id for p in renderer.list_plugins()] == ["clock"]


def test_handle_input_event_translates_to_command_event(
    mock_publisher: MagicMock,
    mock_subscriber: MagicMock,
    plugin_loader: PluginLoader,
    tmp_path,
) -> None:
    renderer = make_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path)
    cases = {
        INPUT_ACTION_PREV: Command.PREV,
        INPUT_ACTION_NEXT: Command.NEXT,
        # #783: the dock/keyboard toggle now maps to Command.PAUSE (the real
        # backend toggle) instead of Command.PLAY (resume-only), so the dock
        # and the `p` key can actually pause an image or video.
        INPUT_ACTION_TOGGLE: Command.PAUSE,
    }
    for action, expected in cases.items():
        mock_publisher.reset_mock()
        renderer._handle_event(InputEvent(action=action))
        mock_publisher.publish.assert_called_once()
        event = mock_publisher.publish.call_args[0][0]
        assert isinstance(event, CommandEvent)
        assert event.command == expected


def test_handle_input_event_unknown_action_publishes_nothing(
    mock_publisher: MagicMock,
    mock_subscriber: MagicMock,
    plugin_loader: PluginLoader,
    tmp_path,
) -> None:
    renderer = make_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path)
    renderer._handle_event(InputEvent(action="bogus"))
    mock_publisher.publish.assert_not_called()


def test_handle_ready_event_does_not_publish(
    mock_publisher: MagicMock,
    mock_subscriber: MagicMock,
    plugin_loader: PluginLoader,
    tmp_path,
) -> None:
    renderer = make_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path)
    renderer._handle_event(ReadyEvent())
    mock_publisher.publish.assert_not_called()


def test_handle_error_event_publishes_system_error(
    mock_publisher: MagicMock,
    mock_subscriber: MagicMock,
    plugin_loader: PluginLoader,
    tmp_path,
) -> None:
    renderer = make_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path)
    renderer._handle_event(OverlayErrorEvent(details="doh", code="webkit_unavailable"))
    mock_publisher.publish.assert_called_once()
    event = mock_publisher.publish.call_args[0][0]
    assert isinstance(event, SystemErrorEvent)
    assert event.message == "doh"
    assert event.code == "webkit_unavailable"


def test_state_event_forwards_playback_state_to_worker_and_caches(
    mock_publisher: MagicMock,
    mock_subscriber: MagicMock,
    plugin_loader: PluginLoader,
    tmp_path,
) -> None:
    """A StateEvent is forwarded to the worker as PlaybackStateChangedCommand
    and cached for a later REQUEST_STATE replay (#783)."""
    renderer = make_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path)
    renderer._running = True
    with patch.object(renderer, "_send_command") as mock_send:
        renderer._on_state_event(StateEvent(state=State.PAUSED))
    mock_send.assert_called_once()
    cmd = mock_send.call_args[0][0]
    assert isinstance(cmd, PlaybackStateChangedCommand)
    assert cmd.state == "PAUSED"
    assert renderer._last_playback_state == "PAUSED"


def test_state_event_skips_send_when_worker_not_running(
    mock_publisher: MagicMock,
    mock_subscriber: MagicMock,
    plugin_loader: PluginLoader,
    tmp_path,
) -> None:
    """The state is still cached when the worker is down so a later start /
    reconnect can replay it, but no IPC send is attempted (#783)."""
    renderer = make_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path)
    renderer._running = False
    with patch.object(renderer, "_send_command") as mock_send:
        renderer._on_state_event(StateEvent(state=State.PAUSED))
    mock_send.assert_not_called()
    assert renderer._last_playback_state == "PAUSED"


def test_state_event_ignores_config_changed_signal(
    mock_publisher: MagicMock,
    mock_subscriber: MagicMock,
    plugin_loader: PluginLoader,
    tmp_path,
) -> None:
    """CONFIG_CHANGED is a ConfigService signal, not the engine's playback
    state, so it must NOT be forwarded to the dock — otherwise every config
    change (e.g. a dock plugin toggle) would flip the Play/Pause icon while
    playback is still PLAYING (#783)."""
    renderer = make_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path)
    renderer._running = True
    with patch.object(renderer, "_send_command") as mock_send:
        renderer._on_state_event(StateEvent(state=State.CONFIG_CHANGED))
    mock_send.assert_not_called()
    assert renderer._last_playback_state is None


def test_state_event_forwards_idle_and_error(
    mock_publisher: MagicMock,
    mock_subscriber: MagicMock,
    plugin_loader: PluginLoader,
    tmp_path,
) -> None:
    """IDLE and ERROR are genuine playback states (published by
    ``_change_state``) and are forwarded so the dock icon matches the UI
    Remote tab's `isPlaying` (Play icon when not playing) — but neither pins
    the dock (only PAUSED pins, enforced in the shell) (#783)."""
    renderer = make_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path)
    renderer._running = True
    with patch.object(renderer, "_send_command") as mock_send:
        renderer._on_state_event(StateEvent(state=State.IDLE))
        renderer._on_state_event(StateEvent(state=State.ERROR))
    assert mock_send.call_count == 2
    assert mock_send.call_args_list[0][0][0].state == "IDLE"
    assert mock_send.call_args_list[1][0][0].state == "ERROR"


def test_request_state_replays_cached_playback_state(
    mock_publisher: MagicMock,
    mock_subscriber: MagicMock,
    plugin_loader: PluginLoader,
    tmp_path,
) -> None:
    """A REQUEST_STATE replays the last cached playback state to the worker so
    a respawned/reconnected overlay picks up the current Play/Pause icon +
    pause-pin instead of resetting to the default (#783)."""
    renderer = make_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path)
    renderer._running = True
    renderer._last_playback_state = "PAUSED"
    with patch.object(renderer, "_send_command") as mock_send:
        renderer._on_command_event(CommandEvent(command=Command.REQUEST_STATE))
    sent = [c for c in mock_send.call_args_list if isinstance(c[0][0], PlaybackStateChangedCommand)]
    assert len(sent) == 1
    assert sent[0][0][0].state == "PAUSED"


def test_request_state_does_not_replay_without_cached_playback_state(
    mock_publisher: MagicMock,
    mock_subscriber: MagicMock,
    plugin_loader: PluginLoader,
    tmp_path,
) -> None:
    """No playback state has been seen yet -> REQUEST_STATE sends no
    PlaybackStateChangedCommand (the dock keeps its default playing icon)."""
    renderer = make_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path)
    renderer._running = True
    with patch.object(renderer, "_send_command") as mock_send:
        renderer._on_command_event(CommandEvent(command=Command.REQUEST_STATE))
    sent = [c for c in mock_send.call_args_list if isinstance(c[0][0], PlaybackStateChangedCommand)]
    assert sent == []


def test_handle_visible_plugins_changed_publishes_set_config(
    mock_publisher: MagicMock,
    mock_subscriber: MagicMock,
    plugin_loader: PluginLoader,
    tmp_path,
) -> None:
    """A dock-driven visible-plugin change is republished as the exact
    ``CommandEvent(SET_CONFIG, {overlay: {visible_plugins}})`` the Remote/
    Appearance REST endpoint publishes, so ConfigService persists it to
    ``config.db3`` and both UIs refresh through ``OverlayConfigChangedEvent``
    (#765)."""
    renderer = make_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path)
    renderer._handle_event(VisiblePluginsChangedEvent(visible_plugins=("clock", "text")))
    mock_publisher.publish.assert_called_once()
    event = mock_publisher.publish.call_args[0][0]
    assert isinstance(event, CommandEvent)
    assert event.command == Command.SET_CONFIG
    assert event.payload == {"overlay": {"visible_plugins": ["clock", "text"]}}


def test_handle_visible_plugins_changed_empty_publishes_empty_list(
    mock_publisher: MagicMock,
    mock_subscriber: MagicMock,
    plugin_loader: PluginLoader,
    tmp_path,
) -> None:
    """Collapsing every panel persists an empty list (dock-only), not a drop
    of the key (#765)."""
    renderer = make_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path)
    renderer._handle_event(VisiblePluginsChangedEvent(visible_plugins=()))
    mock_publisher.publish.assert_called_once()
    event = mock_publisher.publish.call_args[0][0]
    assert isinstance(event, CommandEvent)
    assert event.command == Command.SET_CONFIG
    assert event.payload == {"overlay": {"visible_plugins": []}}


def test_handle_on_screen_plugins_changed_publishes_visibility_event(
    mock_publisher: MagicMock,
    mock_subscriber: MagicMock,
    plugin_loader: PluginLoader,
    tmp_path,
) -> None:
    """An on-screen (runtime) visibility change is republished as
    ``OverlayVisibilityChangedEvent`` (#766) — NOT a persisted
    ``CommandEvent(SET_CONFIG)``, because auto-hide is a client-side CSS fade
    that never writes ``config.db3``. The browser mirrors this set so Remote
    tile highlights mirror the dock icon during auto-hide/wake fades."""
    renderer = make_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path)
    renderer._handle_event(OnScreenPluginsChangedEvent(on_screen_plugins=("clock", "text")))
    mock_publisher.publish.assert_called_once()
    event = mock_publisher.publish.call_args[0][0]
    assert isinstance(event, OverlayVisibilityChangedEvent)
    assert event.on_screen_plugins == ("clock", "text")


def test_handle_on_screen_plugins_changed_empty_publishes_empty_tuple(
    mock_publisher: MagicMock,
    mock_subscriber: MagicMock,
    plugin_loader: PluginLoader,
    tmp_path,
) -> None:
    """Every panel auto-hidden publishes an empty on-screen set (#766)."""
    renderer = make_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path)
    renderer._handle_event(OnScreenPluginsChangedEvent(on_screen_plugins=()))
    mock_publisher.publish.assert_called_once()
    event = mock_publisher.publish.call_args[0][0]
    assert isinstance(event, OverlayVisibilityChangedEvent)
    assert event.on_screen_plugins == ()


def test_request_state_replays_cached_on_screen_visibility(
    mock_publisher: MagicMock,
    mock_subscriber: MagicMock,
    plugin_loader: PluginLoader,
    tmp_path,
) -> None:
    """A fresh browser connect publishes ``CommandEvent(REQUEST_STATE)``; the
    renderer replays the last on-screen set cached from the worker so the
    Remote tab's ``onScreenPlugins`` is seeded with the real (possibly
    auto-hidden) state instead of falling back to ``visible_plugins``
    (assume shown) (#766)."""
    renderer = make_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path)
    # Worker reports the text panel auto-hidden (only clock on screen).
    renderer._handle_event(OnScreenPluginsChangedEvent(on_screen_plugins=("clock",)))
    mock_publisher.publish.reset_mock()
    # A browser connects -> /ws/state publishes REQUEST_STATE.
    renderer._on_command_event(CommandEvent(command=Command.REQUEST_STATE))
    mock_publisher.publish.assert_called_once()
    event = mock_publisher.publish.call_args[0][0]
    assert isinstance(event, OverlayVisibilityChangedEvent)
    assert event.on_screen_plugins == ("clock",)


def test_request_state_replays_empty_on_screen_set(
    mock_publisher: MagicMock,
    mock_subscriber: MagicMock,
    plugin_loader: PluginLoader,
    tmp_path,
) -> None:
    """When every expanded plugin is auto-hidden the worker reports an empty
    on-screen set; REQUEST_STATE must replay that empty set (not skip it) so
    the Remote tab de-highlights all tiles instead of falling back to
    ``visible_plugins``."""
    renderer = make_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path)
    renderer._handle_event(OnScreenPluginsChangedEvent(on_screen_plugins=()))
    mock_publisher.publish.reset_mock()
    renderer._on_command_event(CommandEvent(command=Command.REQUEST_STATE))
    mock_publisher.publish.assert_called_once()
    event = mock_publisher.publish.call_args[0][0]
    assert isinstance(event, OverlayVisibilityChangedEvent)
    assert event.on_screen_plugins == ()


def test_request_state_without_cache_publishes_nothing(
    mock_publisher: MagicMock,
    mock_subscriber: MagicMock,
    plugin_loader: PluginLoader,
    tmp_path,
) -> None:
    """Before the worker has reported any on-screen change (e.g. overlay just
    started) the cache is ``None``; REQUEST_STATE replays nothing so the Remote
    tab keeps its ``null`` -> ``visible_plugins`` fallback."""
    renderer = make_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path)
    renderer._on_command_event(CommandEvent(command=Command.REQUEST_STATE))
    mock_publisher.publish.assert_not_called()


def test_request_state_ignores_non_request_state_commands(
    mock_publisher: MagicMock,
    mock_subscriber: MagicMock,
    plugin_loader: PluginLoader,
    tmp_path,
) -> None:
    """Only ``REQUEST_STATE`` triggers a replay; other commands (NEXT, PREV,
    SET_CONFIG, ...) must not republish visibility noise on every keystroke."""
    renderer = make_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path)
    renderer._handle_event(OnScreenPluginsChangedEvent(on_screen_plugins=("clock",)))
    mock_publisher.publish.reset_mock()
    renderer._on_command_event(CommandEvent(command=Command.NEXT))
    mock_publisher.publish.assert_not_called()


def test_cleanup_clears_on_screen_cache_so_restart_uses_fallback(
    mock_publisher: MagicMock,
    mock_subscriber: MagicMock,
    plugin_loader: PluginLoader,
    tmp_path,
) -> None:
    """``_cleanup`` (called by ``stop()`` and the display-power-on respawn)
    clears the cached on-screen set so a restarted worker replays nothing on
    the next ``REQUEST_STATE`` until it reports fresh runtime visibility.

    Without this, a browser connecting during the post-restart window — before
    the new worker emits its first ``OnScreenPluginsChangedEvent`` — would
    receive the *previous* worker's stale set, which can disagree with the new
    worker's initial boot state (#771 review)."""
    renderer = make_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path)
    renderer._handle_event(OnScreenPluginsChangedEvent(on_screen_plugins=("clock", "text")))
    assert renderer._last_on_screen_plugins is not None
    renderer._cleanup()
    assert renderer._last_on_screen_plugins is None
    mock_publisher.publish.reset_mock()
    renderer._on_command_event(CommandEvent(command=Command.REQUEST_STATE))
    mock_publisher.publish.assert_not_called()


def test_render_command_promote_sets_opacity_zero(
    mock_publisher: MagicMock,
    mock_subscriber: MagicMock,
    plugin_loader: PluginLoader,
    tmp_path,
) -> None:
    renderer = make_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path)
    with patch.object(renderer, "set_opacity") as mock_opacity:
        renderer._on_render_command(
            RenderCommand(image_path="x", render_action=RENDER_PROMOTE_VIDEO_REVEAL)
        )
        mock_opacity.assert_called_once_with(0.0)


def test_render_command_park_and_wake_set_opacity_one(
    mock_publisher: MagicMock,
    mock_subscriber: MagicMock,
    plugin_loader: PluginLoader,
    tmp_path,
) -> None:
    renderer = make_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path)
    with patch.object(renderer, "set_opacity") as mock_opacity:
        renderer._on_render_command(
            RenderCommand(image_path="x", render_action=RENDER_PARK_VIDEO_REVEAL)
        )
        renderer._on_render_command(
            RenderCommand(image_path="x", render_action=RENDER_WAKE_VIDEO_REVEAL)
        )
        assert mock_opacity.call_args_list == [((1.0,),), ((1.0,),)]


def test_render_command_unrelated_action_does_not_change_opacity(
    mock_publisher: MagicMock,
    mock_subscriber: MagicMock,
    plugin_loader: PluginLoader,
    tmp_path,
) -> None:
    renderer = make_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path)
    with patch.object(renderer, "set_opacity") as mock_opacity:
        renderer._on_render_command(RenderCommand(image_path="x", render_action=None))
        mock_opacity.assert_not_called()


def test_overlay_config_changed_forwards_set_config(
    mock_publisher: MagicMock,
    mock_subscriber: MagicMock,
    plugin_loader: PluginLoader,
    tmp_path,
) -> None:
    renderer = make_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path)
    with patch.object(renderer, "_send_command") as mock_send:
        renderer._on_overlay_config_changed(
            OverlayConfigChangedEvent(
                overlay_config={
                    "enabled_plugins": ["clock"],
                    "key_bindings": {
                        "prev": ["ArrowLeft"],
                        "next": ["ArrowRight"],
                        "toggle": ["p"],
                    },
                },
                updated_plugin_id=None,
            )
        )
        mock_send.assert_called_once()
        cmd = mock_send.call_args[0][0]
        assert isinstance(cmd, SetConfigCommand)
        # #757: the renderer injects the live blend time (time_fade) into the
        # worker config so the shell's media_change wake-after-blend driver
        # waits for the image crossfade.
        # #777: key_bindings passes through unchanged so the shell's
        # InputRouter live-applies configurable shortcuts.
        assert cmd.config == {
            "enabled_plugins": ["clock"],
            "key_bindings": {"prev": ["ArrowLeft"], "next": ["ArrowRight"], "toggle": ["p"]},
            "time_fade": 2.0,
        }
        assert renderer._overlay_config == {
            "enabled_plugins": ["clock"],
            "key_bindings": {"prev": ["ArrowLeft"], "next": ["ArrowRight"], "toggle": ["p"]},
        }
        assert renderer._time_fade == 2.0


def test_worker_config_injects_time_fade(
    mock_publisher: MagicMock,
    mock_subscriber: MagicMock,
    plugin_loader: PluginLoader,
    tmp_path,
) -> None:
    """The config pushed to the worker carries time_fade for the shell (#757)."""
    renderer = make_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path)
    renderer._time_fade = 7.5
    renderer._overlay_config = {"enabled": True, "enabled_plugins": ["text"]}
    cfg = renderer._worker_config()
    assert cfg["enabled"] is True
    assert cfg["time_fade"] == 7.5
    # The original overlay config dict is not mutated.
    assert "time_fade" not in renderer._overlay_config


def test_renderer_config_updated_updates_time_fade_and_repushes(
    mock_publisher: MagicMock,
    mock_subscriber: MagicMock,
    plugin_loader: PluginLoader,
    tmp_path,
) -> None:
    """A RendererConfigUpdatedEvent updates time_fade and re-pushes config (#757)."""
    from picframe.core.events.dto import RendererConfig, RendererConfigUpdatedEvent

    renderer = make_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path)
    renderer._running = True
    renderer._overlay_config = {"enabled": True}
    with patch.object(renderer, "_send_command") as mock_send:
        renderer._on_renderer_config_updated(
            RendererConfigUpdatedEvent(config=RendererConfig(time_fade=12.0))
        )
        assert renderer._time_fade == 12.0
        mock_send.assert_called_once()
        cmd = mock_send.call_args[0][0]
        assert isinstance(cmd, SetConfigCommand)
        assert cmd.config["time_fade"] == 12.0


def test_renderer_config_updated_skips_unchanged_config(
    mock_publisher: MagicMock,
    mock_subscriber: MagicMock,
    plugin_loader: PluginLoader,
    tmp_path,
) -> None:
    """A change the shell does not show (e.g. screen times) is not re-pushed.

    Every push re-mounts the open panels, so the Settings panel would lose
    the second of two edited times while the first one saves.
    """
    from picframe.core.events.dto import RendererConfig, RendererConfigUpdatedEvent

    renderer = make_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path)
    renderer._running = True
    renderer._overlay_config = {"enabled": True}
    renderer._time_fade = 4.0
    renderer._worker_config()  # what the worker was last given
    with patch.object(renderer, "_send_command") as mock_send:
        renderer._on_renderer_config_updated(
            RendererConfigUpdatedEvent(config=RendererConfig(time_fade=4.0))
        )
        mock_send.assert_not_called()
        renderer._on_renderer_config_updated(
            RendererConfigUpdatedEvent(config=RendererConfig(time_fade=5.0))
        )
        mock_send.assert_called_once()
        assert mock_send.call_args[0][0].config["time_fade"] == 5.0


def test_renderer_config_updated_skips_push_when_not_running(
    mock_publisher: MagicMock,
    mock_subscriber: MagicMock,
    plugin_loader: PluginLoader,
    tmp_path,
) -> None:
    from picframe.core.events.dto import RendererConfig, RendererConfigUpdatedEvent

    renderer = make_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path)
    renderer._running = False
    with patch.object(renderer, "_send_command") as mock_send:
        renderer._on_renderer_config_updated(
            RendererConfigUpdatedEvent(config=RendererConfig(time_fade=9.0))
        )
        assert renderer._time_fade == 9.0
        mock_send.assert_not_called()


def _make_media_item(**overrides) -> MediaItem:
    """Build a minimal ``MediaItem`` for media-change tests."""
    defaults: dict[str, Any] = dict(
        filepath="/photos/IMG_001.jpg",
        filename="IMG_001.jpg",
        directory_id=1,
        media_type=MediaType.IMAGE,
        file_size=1024,
        last_modified=0.0,
    )
    defaults.update(overrides)
    return MediaItem(**defaults)


def test_media_changed_forwards_media_changed_command(
    mock_publisher: MagicMock,
    mock_subscriber: MagicMock,
    plugin_loader: PluginLoader,
    tmp_path,
) -> None:
    """A ``CurrentMediaChangedEvent`` sends a ``MediaChangedCommand`` with the
    primary media item mapped to the ``CurrentMedia`` shape (#757)."""
    renderer = make_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path)
    renderer._running = True
    item = _make_media_item(
        latitude=48.1,
        longitude=11.6,
        location="Munich, Germany",
        title="Sunset",
        caption="A nice sunset",
        make="Canon",
        model="EOS R6",
    )
    display = DisplayItem.single(item)
    with patch.object(renderer, "_send_command") as mock_send:
        renderer._on_media_changed(CurrentMediaChangedEvent(media_item=display))
        mock_send.assert_called_once()
        cmd = mock_send.call_args[0][0]
        assert isinstance(cmd, MediaChangedCommand)
        assert cmd.media["file_path"] == "/photos/IMG_001.jpg"
        assert cmd.media["media_type"] == "image"
        assert cmd.media["location"] == {"lat": 48.1, "lon": 11.6}
        # The resolved location-name string surfaces as ``location_name`` in exif.
        assert cmd.media["exif"]["location_name"] == "Munich, Germany"
        assert cmd.media["exif"]["title"] == "Sunset"
        assert cmd.media["exif"]["caption"] == "A nice sunset"
        assert cmd.media["exif"]["make"] == "Canon"


def test_media_changed_skips_push_when_not_running(
    mock_publisher: MagicMock,
    mock_subscriber: MagicMock,
    plugin_loader: PluginLoader,
    tmp_path,
) -> None:
    """Before the worker is up (or after a stop) media events are dropped."""
    renderer = make_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path)
    renderer._running = False
    item = _make_media_item()
    with patch.object(renderer, "_send_command") as mock_send:
        renderer._on_media_changed(CurrentMediaChangedEvent(media_item=DisplayItem.single(item)))
        mock_send.assert_not_called()


def test_display_item_to_overlay_dict_video_type() -> None:
    """A video ``MediaItem`` maps to ``media_type == "video"``."""
    item = _make_media_item(media_type=MediaType.VIDEO, filepath="/v/clip.mp4")
    media = wor._display_item_to_overlay_dict(DisplayItem.single(item))
    assert media["media_type"] == "video"
    assert media["file_path"] == "/v/clip.mp4"


def test_display_item_to_overlay_dict_no_location() -> None:
    """A ``MediaItem`` without GPS coords yields ``location is None``."""
    item = _make_media_item()
    media = wor._display_item_to_overlay_dict(DisplayItem.single(item))
    assert media["location"] is None


def test_display_item_to_overlay_dict_unknown_payload_returns_placeholder() -> None:
    """An unexpected payload shape never crashes the listener."""
    media = wor._display_item_to_overlay_dict({"not": "a display item"})
    assert media["file_path"] == "no_pictures.jpg"


def test_set_opacity_sends_set_opacity_command(
    mock_publisher: MagicMock,
    mock_subscriber: MagicMock,
    plugin_loader: PluginLoader,
    tmp_path,
) -> None:
    renderer = make_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path)
    renderer._conn = MagicMock()
    renderer.set_opacity(0.25)
    sent = renderer._conn.send.call_args[0][0]
    assert '"type": "set_opacity"' in sent
    assert "0.25" in sent


@patch("picframe.core.renderers.webkit_overlay_renderer.subprocess.Popen")
@patch("picframe.core.renderers.webkit_overlay_renderer.Client")
@patch("picframe.core.renderers.webkit_overlay_renderer.os.path.exists", return_value=True)
def test_stop_unsubscribes_and_sends_shutdown_and_terminates(
    mock_exists: MagicMock,
    mock_client: MagicMock,
    mock_popen: MagicMock,
    mock_publisher: MagicMock,
    mock_subscriber: MagicMock,
    plugin_loader: PluginLoader,
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(wor, "_resolve_layer_shell_so", lambda: None)
    renderer = make_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path)
    renderer.start()
    conn = renderer._conn
    renderer.stop()
    unsubscribed_types = {call.args[0] for call in mock_subscriber.unsubscribe.call_args_list}
    assert OverlayConfigChangedEvent in unsubscribed_types
    assert RenderCommand in unsubscribed_types
    assert CurrentMediaChangedEvent in unsubscribed_types
    assert StateEvent in unsubscribed_types  # #783: playback-state bridge
    sent = conn.send.call_args_list[-1][0][0]
    assert '"type": "shutdown"' in sent
    mock_popen.return_value.terminate.assert_called_once()


def test_command_for_input_action_mapping() -> None:
    assert _command_for_input_action(INPUT_ACTION_PREV) == Command.PREV
    assert _command_for_input_action(INPUT_ACTION_NEXT) == Command.NEXT
    # #783: toggle maps to Command.PAUSE (the real toggle), not Command.PLAY.
    assert _command_for_input_action(INPUT_ACTION_TOGGLE) == Command.PAUSE
    # Danger-menu actions (#763) map to system/display commands.
    assert _command_for_input_action(INPUT_ACTION_DISPLAY_OFF) == Command.DISPLAY_OFF
    assert _command_for_input_action(INPUT_ACTION_RESTART_SERVICE) == Command.RESTART_SERVICE
    assert _command_for_input_action(INPUT_ACTION_REBOOT_HOST) == Command.REBOOT_HOST
    assert _command_for_input_action(INPUT_ACTION_SHUTDOWN_HOST) == Command.SHUTDOWN_HOST
    assert _command_for_input_action(INPUT_ACTION_STOP) == Command.STOP
    assert _command_for_input_action(INPUT_ACTION_ROTATE_DISPLAY) == Command.ROTATE_DISPLAY
    assert _command_for_input_action("??") is None


def test_worker_environment_sets_gdk_backend_wayland(
    mock_publisher: MagicMock,
    mock_subscriber: MagicMock,
    plugin_loader: PluginLoader,
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    renderer = make_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path)
    monkeypatch.setattr(wor, "_resolve_layer_shell_so", lambda: None)
    env = renderer._worker_environment()
    assert env["GDK_BACKEND"] == "wayland"
    assert "LD_PRELOAD" not in env


def test_worker_environment_preloads_layer_shell_so(
    mock_publisher: MagicMock,
    mock_subscriber: MagicMock,
    plugin_loader: PluginLoader,
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    renderer = make_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path)
    so_path = "/usr/lib/aarch64-linux-gnu/libgtk4-layer-shell.so.0"
    monkeypatch.setattr(wor, "_resolve_layer_shell_so", lambda: so_path)
    env = renderer._worker_environment()
    assert env["GDK_BACKEND"] == "wayland"
    assert env["LD_PRELOAD"] == so_path


def test_worker_environment_preserves_existing_ld_preload(
    mock_publisher: MagicMock,
    mock_subscriber: MagicMock,
    plugin_loader: PluginLoader,
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    renderer = make_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path)
    monkeypatch.setenv("LD_PRELOAD", "/usr/lib/preexisting.so")
    so_path = "/usr/lib/aarch64-linux-gnu/libgtk4-layer-shell.so.0"
    monkeypatch.setattr(wor, "_resolve_layer_shell_so", lambda: so_path)
    env = renderer._worker_environment()
    assert env["LD_PRELOAD"] == f"{so_path}:/usr/lib/preexisting.so"


def test_resolve_layer_shell_so_returns_none_when_absent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Simulate an ldconfig that has no gtk4-layer-shell entry and no fallback dir.
    def _empty_ldconfig(*_args: Any, **_kwargs: Any) -> Any:
        m = MagicMock()
        m.returncode = 0
        m.stdout = ""
        return m

    monkeypatch.setattr(wor.subprocess, "run", _empty_ldconfig)
    monkeypatch.setattr(wor.os.path, "exists", lambda p: False)
    assert _resolve_layer_shell_so() is None


def test_resolve_layer_shell_so_parses_ldconfig_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _ldconfig(*_args: Any, **_kwargs: Any) -> Any:
        m = MagicMock()
        m.returncode = 0
        m.stdout = (
            "\tlibgtk4-layer-shell.so.0 (libc6,AArch64) "
            "=> /usr/lib/aarch64-linux-gnu/libgtk4-layer-shell.so.0\n"
        )
        return m

    monkeypatch.setattr(wor.subprocess, "run", _ldconfig)
    monkeypatch.setattr(
        wor.os.path,
        "exists",
        lambda p: p == "/usr/lib/aarch64-linux-gnu/libgtk4-layer-shell.so.0",
    )
    assert _resolve_layer_shell_so() == "/usr/lib/aarch64-linux-gnu/libgtk4-layer-shell.so.0"


def test_layer_shell_typelib_present_returns_bool() -> None:
    """The probe returns a bool whether or not gi/the typelib is installed."""
    assert isinstance(_layer_shell_typelib_present(), bool)


def test_worker_environment_warns_when_typelib_present_but_so_missing(
    mock_publisher: MagicMock,
    mock_subscriber: MagicMock,
    plugin_loader: PluginLoader,
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Typelib installed + runtime .so absent is the "no clock" failure mode;
    surface it at WARNING level so it is not buried in INFO-piped worker logs."""
    renderer = make_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path)
    monkeypatch.setattr(wor, "_resolve_layer_shell_so", lambda: None)
    monkeypatch.setattr(wor, "_layer_shell_typelib_present", lambda: True)
    with caplog.at_level(logging.WARNING, logger=wor.logger.name):
        env = renderer._worker_environment()
    assert env["GDK_BACKEND"] == "wayland"
    assert "LD_PRELOAD" not in env
    assert any("libgtk4-layer-shell0" in r.message for r in caplog.records)


def test_worker_environment_no_warning_when_both_typelib_and_so_absent(
    mock_publisher: MagicMock,
    mock_subscriber: MagicMock,
    plugin_loader: PluginLoader,
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """On dev boxes / OSes without the package at all, keep quiet (graceful)."""
    renderer = make_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path)
    monkeypatch.setattr(wor, "_resolve_layer_shell_so", lambda: None)
    monkeypatch.setattr(wor, "_layer_shell_typelib_present", lambda: False)
    with caplog.at_level(logging.WARNING, logger=wor.logger.name):
        env = renderer._worker_environment()
    assert "LD_PRELOAD" not in env
    assert not any("libgtk4-layer-shell0" in r.message for r in caplog.records)


def test_worker_environment_no_warning_when_so_resolved(
    mock_publisher: MagicMock,
    mock_subscriber: MagicMock,
    plugin_loader: PluginLoader,
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """When the runtime .so is found and preloaded there is nothing to warn."""
    renderer = make_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path)
    so_path = "/usr/lib/aarch64-linux-gnu/libgtk4-layer-shell.so.0"
    monkeypatch.setattr(wor, "_resolve_layer_shell_so", lambda: so_path)
    # Even if the typelib probe would say True, the resolved .so wins.
    monkeypatch.setattr(wor, "_layer_shell_typelib_present", lambda: True)
    with caplog.at_level(logging.WARNING, logger=wor.logger.name):
        env = renderer._worker_environment()
    assert env["LD_PRELOAD"] == so_path
    assert not any("libgtk4-layer-shell0" in r.message for r in caplog.records)


class _SyncThread:
    """A drop-in for ``threading.Thread`` that runs ``target`` synchronously.

    Makes the display-power-on restart path deterministic in tests (no real
    worker thread, no real subprocess).
    """

    def __init__(self, target=None, args=(), kwargs=None, daemon=False) -> None:
        self._target = target

    def start(self) -> None:
        if self._target is not None:
            self._target()

    def join(self, timeout=None) -> None:  # noqa: D401 - matches Thread API
        return None


def test_display_power_on_restarts_worker(
    mock_publisher: MagicMock,
    mock_subscriber: MagicMock,
    plugin_loader: PluginLoader,
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """On display power-on (worker running) the renderer respawns the worker."""
    renderer = make_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path)
    renderer._running = True  # simulate a live worker without spawning a subprocess
    monkeypatch.setattr(wor.threading, "Thread", _SyncThread)
    with (
        patch.object(renderer, "_unsubscribe_events") as mock_unsub,
        patch.object(renderer, "_cleanup") as mock_cleanup,
        patch.object(renderer, "start") as mock_start,
    ):
        renderer._on_display_power_event(DisplayPowerEvent(power_on=True))
        mock_unsub.assert_called_once()
        mock_cleanup.assert_called_once()
        mock_start.assert_called_once()
    assert renderer._restarting is False


def test_display_power_off_does_not_restart_worker(
    mock_publisher: MagicMock,
    mock_subscriber: MagicMock,
    plugin_loader: PluginLoader,
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A display power-off event must not respawn the worker."""
    renderer = make_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path)
    renderer._running = True
    monkeypatch.setattr(wor.threading, "Thread", _SyncThread)
    with patch.object(renderer, "stop") as mock_stop, patch.object(renderer, "start") as mock_start:
        renderer._on_display_power_event(DisplayPowerEvent(power_on=False))
        mock_stop.assert_not_called()
        mock_start.assert_not_called()
    assert renderer._restarting is False


def test_backlight_only_wake_does_not_restart_worker(
    mock_publisher: MagicMock,
    mock_subscriber: MagicMock,
    plugin_loader: PluginLoader,
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Waking from a backlight sleep keeps the output, so the surface is still attached."""
    renderer = make_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path)
    renderer._running = True
    monkeypatch.setattr(wor.threading, "Thread", _SyncThread)
    with (
        patch.object(renderer, "_cleanup") as mock_cleanup,
        patch.object(renderer, "start") as mock_start,
    ):
        renderer._on_display_power_event(DisplayPowerEvent(power_on=True, backlight_only=True))
        mock_cleanup.assert_not_called()
        mock_start.assert_not_called()
    assert renderer._restarting is False


def test_display_power_on_noop_when_overlay_not_running(
    mock_publisher: MagicMock,
    mock_subscriber: MagicMock,
    plugin_loader: PluginLoader,
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Display power-on never auto-enables a disabled/stopped overlay."""
    renderer = make_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path)
    renderer._stopped = True  # overlay intentionally stopped (shutdown)
    monkeypatch.setattr(wor.threading, "Thread", _SyncThread)
    with patch.object(renderer, "stop") as mock_stop, patch.object(renderer, "start") as mock_start:
        renderer._on_display_power_event(DisplayPowerEvent(power_on=True))
        mock_stop.assert_not_called()
        mock_start.assert_not_called()
    assert renderer._restarting is False


def test_display_power_on_restarts_after_worker_crash(
    mock_publisher: MagicMock,
    mock_subscriber: MagicMock,
    plugin_loader: PluginLoader,
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Power-on respawns even when the worker died (_running=False, _stopped=False).

    This is the external power-cycle case (#755): the monitor's power button
    destroys the Wayland output, the worker subprocess crashes, the IPC
    listener gets EOFError and sets ``_running = False`` — but the overlay was
    NOT intentionally stopped. The handler must still respawn.
    """
    renderer = make_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path)
    renderer._running = False  # worker crashed (IPC EOF); NOT intentionally stopped
    renderer._stopped = False
    monkeypatch.setattr(wor.threading, "Thread", _SyncThread)
    with (
        patch.object(renderer, "_unsubscribe_events") as mock_unsub,
        patch.object(renderer, "_cleanup") as mock_cleanup,
        patch.object(renderer, "start") as mock_start,
    ):
        renderer._on_display_power_event(DisplayPowerEvent(power_on=True))
        mock_unsub.assert_called_once()
        mock_cleanup.assert_called_once()
        mock_start.assert_called_once()
    assert renderer._restarting is False


def test_display_power_on_guard_skips_concurrent_restart(
    mock_publisher: MagicMock,
    mock_subscriber: MagicMock,
    plugin_loader: PluginLoader,
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A second power-on event while a restart is in flight is dropped."""
    renderer = make_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path)
    renderer._running = True
    renderer._restarting = True  # a restart is already underway
    monkeypatch.setattr(wor.threading, "Thread", _SyncThread)
    with patch.object(renderer, "stop") as mock_stop, patch.object(renderer, "start") as mock_start:
        renderer._on_display_power_event(DisplayPowerEvent(power_on=True))
        mock_stop.assert_not_called()
        mock_start.assert_not_called()
    # The in-flight flag must be left untouched by the skipped attempt.
    assert renderer._restarting is True
    renderer._restarting = False  # tidy up so the fixture's renderer is clean


def _network_renderer(
    mock_publisher: MagicMock,
    mock_subscriber: MagicMock,
    plugin_loader: PluginLoader,
    tmp_path,
    network_manager: Any,
) -> WebKitOverlayRenderer:
    return WebKitOverlayRenderer(
        event_publisher=mock_publisher,
        event_subscriber=mock_subscriber,
        plugin_loader=plugin_loader,
        html_dir=str(tmp_path),
        plugin_dir=str(tmp_path),
        ws_port=8123,
        network_manager=network_manager,
    )


def test_network_request_without_manager_reports_error(
    mock_publisher, mock_subscriber, plugin_loader, tmp_path
) -> None:
    renderer = _network_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path, None)
    result = renderer._handle_network_request(NetworkRequestEvent(request_id="r1", request="scan"))
    assert result.ok is False
    assert result.request_id == "r1"
    assert "not available" in result.error


def test_network_request_status_and_scan(
    mock_publisher, mock_subscriber, plugin_loader, tmp_path
) -> None:
    manager = MagicMock()
    manager.status.return_value = NetworkStatus(
        connected=True,
        connection="Home",
        device_type="wifi",
        wifi_available=True,
        hostname="picframe.local",
        ip_address="192.168.1.42",
    )
    manager.scan_wifi.return_value = [WifiNetwork(ssid="Home", signal=80, secured=True)]
    renderer = _network_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path, manager)

    status = renderer._handle_network_request(
        NetworkRequestEvent(request_id="r1", request="status")
    )
    scan = renderer._handle_network_request(NetworkRequestEvent(request_id="r2", request="scan"))

    assert status == NetworkResultCommand(
        request_id="r1",
        request="status",
        ok=True,
        data={
            "connected": True,
            "connection": "Home",
            "device_type": "wifi",
            "wifi_available": True,
            "hostname": "picframe.local",
            "ip_address": "192.168.1.42",
            "web_port": 8123,
            "upload_qr": qr_matrix("http://192.168.1.42:8123/upload"),
        },
    )
    assert scan.ok is True
    assert scan.data == [{"ssid": "Home", "signal": 80, "secured": True, "in_use": False}]


def test_network_request_connect_returns_new_status(
    mock_publisher, mock_subscriber, plugin_loader, tmp_path
) -> None:
    manager = MagicMock()
    manager.status.return_value = NetworkStatus(connected=True, connection="Home")
    renderer = _network_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path, manager)

    result = renderer._handle_network_request(
        NetworkRequestEvent(request_id="r1", request="connect", ssid="Home", password="secret")
    )
    open_result = renderer._handle_network_request(
        NetworkRequestEvent(request_id="r2", request="connect", ssid="Cafe")
    )

    assert manager.connect_wifi.call_args_list[0].args == ("Home", "secret")
    assert manager.connect_wifi.call_args_list[1].args == ("Cafe", None)
    assert result.ok is True
    assert open_result.ok is True
    assert result.data["connection"] == "Home"
    assert result.data["web_port"] == 8123
    # Connected but without an address: no QR code to show.
    assert result.data["upload_qr"] is None


def test_network_request_connect_failure_and_validation(
    mock_publisher, mock_subscriber, plugin_loader, tmp_path, caplog
) -> None:
    manager = MagicMock()
    manager.connect_wifi.side_effect = NetworkError("Secrets were required")
    renderer = _network_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path, manager)

    with caplog.at_level(logging.INFO):
        failed = renderer._handle_network_request(
            NetworkRequestEvent(request_id="r1", request="connect", ssid="Home", password="pw123")
        )
    empty = renderer._handle_network_request(
        NetworkRequestEvent(request_id="r2", request="connect", ssid="")
    )
    long_password = renderer._handle_network_request(
        NetworkRequestEvent(request_id="r3", request="connect", ssid="Home", password="x" * 64)
    )

    assert failed.ok is False
    assert failed.error == "Secrets were required"
    assert "pw123" not in caplog.text
    assert empty.ok is False
    assert long_password.ok is False
    assert manager.connect_wifi.call_count == 1


def test_network_request_event_is_answered_over_ipc(
    mock_publisher, mock_subscriber, plugin_loader, tmp_path
) -> None:
    manager = MagicMock()
    manager.status.return_value = NetworkStatus(connected=False)
    renderer = _network_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path, manager)
    conn = MagicMock()
    renderer._conn = conn
    with patch.object(wor.threading, "Thread") as thread_cls:
        thread_cls.side_effect = lambda target, **kwargs: MagicMock(start=target)
        renderer._handle_event(NetworkRequestEvent(request_id="r1", request="status"))
    sent = NetworkResultCommand.from_dict(json.loads(conn.send.call_args[0][0]))
    assert sent.request_id == "r1"
    assert sent.ok is True


def test_network_request_answers_on_unexpected_errors(
    mock_publisher, mock_subscriber, plugin_loader, tmp_path, caplog
) -> None:
    manager = MagicMock()
    manager.scan_wifi.side_effect = UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid")
    renderer = _network_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path, manager)

    result = renderer._handle_network_request(NetworkRequestEvent(request_id="r1", request="scan"))

    assert result.ok is False
    assert result.request_id == "r1"
    assert result.error == "The frame could not complete the request."
    assert "failed unexpectedly" in caplog.text


def test_network_status_skips_qr_code_when_disconnected(
    mock_publisher, mock_subscriber, plugin_loader, tmp_path
) -> None:
    manager = MagicMock()
    manager.status.return_value = NetworkStatus(connected=False, ip_address=None)
    renderer = _network_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path, manager)

    result = renderer._handle_network_request(
        NetworkRequestEvent(request_id="r1", request="status")
    )

    assert result.ok is True
    assert result.data["upload_qr"] is None


def test_network_status_survives_qr_code_failure(
    mock_publisher, mock_subscriber, plugin_loader, tmp_path, caplog
) -> None:
    manager = MagicMock()
    manager.status.return_value = NetworkStatus(connected=True, ip_address="10.0.0.5")
    renderer = _network_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path, manager)

    with patch(
        "picframe.core.renderers.webkit_overlay_renderer.qr_matrix",
        side_effect=ValueError("data too long"),
    ):
        result = renderer._handle_network_request(
            NetworkRequestEvent(request_id="r1", request="status")
        )

    assert result.ok is True
    assert result.data["upload_qr"] is None
    assert "Could not build the upload QR code" in caplog.text


def test_network_status_qr_code_omits_default_http_port(
    mock_publisher, mock_subscriber, plugin_loader, tmp_path
) -> None:
    manager = MagicMock()
    manager.status.return_value = NetworkStatus(connected=True, ip_address="10.0.0.5")
    renderer = WebKitOverlayRenderer(
        event_publisher=mock_publisher,
        event_subscriber=mock_subscriber,
        plugin_loader=plugin_loader,
        html_dir=str(tmp_path),
        plugin_dir=str(tmp_path),
        ws_port=80,
        network_manager=manager,
    )

    result = renderer._handle_network_request(
        NetworkRequestEvent(request_id="r1", request="status")
    )

    assert result.data["upload_qr"] == qr_matrix("http://10.0.0.5/upload")


# --- Private Mesa workaround (GTK gets no EGL config from the system Mesa) ---


def test_worker_environment_disables_gtk_vulkan(
    mock_publisher: MagicMock,
    mock_subscriber: MagicMock,
    plugin_loader: PluginLoader,
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    renderer = make_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path)
    monkeypatch.setattr(wor, "_resolve_layer_shell_so", lambda: None)
    monkeypatch.delenv("GDK_DISABLE", raising=False)
    env = renderer._worker_environment()
    assert env["GDK_DISABLE"] == "vulkan"
    assert "GBM_BACKENDS_PATH" not in env


def test_worker_environment_keeps_an_existing_gdk_disable(
    mock_publisher: MagicMock,
    mock_subscriber: MagicMock,
    plugin_loader: PluginLoader,
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    renderer = make_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path)
    monkeypatch.setattr(wor, "_resolve_layer_shell_so", lambda: None)
    monkeypatch.setenv("GDK_DISABLE", "vulkan,dmabuf")
    assert renderer._worker_environment()["GDK_DISABLE"] == "vulkan,dmabuf"


def test_worker_environment_loads_the_private_mesa(
    mock_publisher: MagicMock,
    mock_subscriber: MagicMock,
    plugin_loader: PluginLoader,
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    renderer = make_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path)
    monkeypatch.setattr(wor, "_resolve_layer_shell_so", lambda: None)
    monkeypatch.setenv("LD_LIBRARY_PATH", "/opt/other")
    env = renderer._worker_environment("/usr/local/lib/picframe-mesa")
    assert env["LD_LIBRARY_PATH"] == "/usr/local/lib/picframe-mesa:/opt/other"
    assert env["GBM_BACKENDS_PATH"] == "/usr/local/lib/picframe-mesa/gbm"


def test_private_mesa_installed_checks_for_libegl_mesa(tmp_path) -> None:
    assert wor._private_mesa_installed(str(tmp_path)) is False
    (tmp_path / "libEGL_mesa.so.0").touch()
    assert wor._private_mesa_installed(str(tmp_path)) is True


@pytest.mark.parametrize(
    ("installed", "system_ok", "expected"),
    [
        (False, False, None),
        (True, False, wor.PRIVATE_MESA_DIR),
        (True, True, None),
        (True, None, None),
    ],
)
def test_private_mesa_dir_is_used_only_when_installed_and_needed(
    mock_publisher: MagicMock,
    mock_subscriber: MagicMock,
    plugin_loader: PluginLoader,
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    installed: bool,
    system_ok: bool | None,
    expected: str | None,
) -> None:
    renderer = make_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path)
    monkeypatch.setattr(wor, "_private_mesa_installed", lambda: installed)
    monkeypatch.setattr(wor, "_system_egl_has_gtk_configs", lambda: system_ok)
    assert renderer._private_mesa_dir() == expected


def test_private_mesa_dir_runs_the_check_once(
    mock_publisher: MagicMock,
    mock_subscriber: MagicMock,
    plugin_loader: PluginLoader,
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    renderer = make_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path)
    calls: list[int] = []
    monkeypatch.setattr(wor, "_private_mesa_installed", lambda: True)
    monkeypatch.setattr(wor, "_system_egl_has_gtk_configs", lambda: calls.append(1) or False)
    renderer._private_mesa_dir()
    renderer._private_mesa_dir()
    assert calls == [1]


@pytest.mark.parametrize(
    ("returncode", "expected"),
    [(0, True), (1, False), (2, None)],
)
def test_system_egl_has_gtk_configs_maps_the_check_exit_code(
    monkeypatch: pytest.MonkeyPatch, returncode: int, expected: bool | None
) -> None:
    result = MagicMock(returncode=returncode, stderr="")
    run = MagicMock(return_value=result)
    monkeypatch.setattr(wor.subprocess, "run", run)
    assert wor._system_egl_has_gtk_configs() is expected
    assert run.call_args.args[0][1:] == ["-m", "picframe.infrastructure.os.egl_probe"]


def test_system_egl_has_gtk_configs_is_unknown_when_the_check_times_out(
    monkeypatch: pytest.MonkeyPatch, caplog: Any
) -> None:
    def timeout(*args: Any, **kwargs: Any) -> Any:
        raise wor.subprocess.TimeoutExpired(cmd="egl_probe", timeout=10)

    monkeypatch.setattr(wor.subprocess, "run", timeout)
    assert wor._system_egl_has_gtk_configs() is None
    assert "Could not run the EGL check" in caplog.text


def test_start_worker_retries_with_the_system_mesa_when_the_private_one_fails(
    mock_publisher: MagicMock,
    mock_subscriber: MagicMock,
    plugin_loader: PluginLoader,
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: Any,
) -> None:
    renderer = make_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path)
    monkeypatch.setattr(wor, "_resolve_layer_shell_so", lambda: None)
    monkeypatch.setattr(wor, "_private_mesa_installed", lambda: True)
    monkeypatch.setattr(wor, "_system_egl_has_gtk_configs", lambda: False)
    envs: list[dict[str, str]] = []

    def spawn(env: dict[str, str]) -> None:
        envs.append(env)
        if len(envs) == 1:
            raise RuntimeError("Overlay worker exited before creating IPC socket (exit code -11).")
        renderer._running = True

    monkeypatch.setattr(renderer, "_spawn_worker", spawn)
    monkeypatch.setattr(renderer, "_cleanup", lambda: None)

    renderer._start_worker()

    assert envs[0]["GBM_BACKENDS_PATH"] == f"{wor.PRIVATE_MESA_DIR}/gbm"
    assert "GBM_BACKENDS_PATH" not in envs[1]
    assert renderer._running is True
    assert "retrying with the system Mesa" in caplog.text
    # The private copy is not tried again on a later respawn.
    assert renderer._private_mesa_dir() is None
    mock_publisher.publish.assert_not_called()


def test_start_worker_reports_an_error_when_the_system_mesa_also_fails(
    mock_publisher: MagicMock,
    mock_subscriber: MagicMock,
    plugin_loader: PluginLoader,
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    renderer = make_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path)
    monkeypatch.setattr(wor, "_resolve_layer_shell_so", lambda: None)
    monkeypatch.setattr(wor, "_private_mesa_installed", lambda: False)

    def spawn(env: dict[str, str]) -> None:
        raise RuntimeError("no display")

    monkeypatch.setattr(renderer, "_spawn_worker", spawn)
    monkeypatch.setattr(renderer, "_cleanup", lambda: None)

    renderer._start_worker()

    assert renderer._running is False
    event = mock_publisher.publish.call_args.args[0]
    assert "no display" in event.message


def _settings_renderer(
    mock_publisher: MagicMock,
    mock_subscriber: MagicMock,
    plugin_loader: PluginLoader,
    tmp_path,
    frame_settings: Any,
    network_manager: Any = None,
) -> WebKitOverlayRenderer:
    return WebKitOverlayRenderer(
        event_publisher=mock_publisher,
        event_subscriber=mock_subscriber,
        plugin_loader=plugin_loader,
        html_dir=str(tmp_path),
        plugin_dir=str(tmp_path),
        ws_port=8123,
        network_manager=network_manager,
        frame_settings=frame_settings,
    )


def test_settings_request_without_service_reports_error(
    mock_publisher, mock_subscriber, plugin_loader, tmp_path
) -> None:
    renderer = _settings_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path, None)
    result = renderer._handle_settings_request(
        SettingsRequestEvent(request_id="s1", request="status")
    )
    assert result.ok is False
    assert result.request_id == "s1"
    assert "not available" in result.error


def test_settings_requests_are_routed_to_the_service(
    mock_publisher, mock_subscriber, plugin_loader, tmp_path
) -> None:
    service = MagicMock()
    service.snapshot.return_value = {"uploads": False}
    service.set_value.return_value = {"uploads": True}
    service.set_password.return_value = {"password_set": True}
    service.clear_password.return_value = {"password_set": False}
    renderer = _settings_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path, service)

    status = renderer._handle_settings_request(
        SettingsRequestEvent(request_id="s1", request="status")
    )
    changed = renderer._handle_settings_request(
        SettingsRequestEvent(request_id="s2", request="set", setting="uploads", value=True)
    )
    password = renderer._handle_settings_request(
        SettingsRequestEvent(request_id="s3", request="set_password", password="pw")
    )
    cleared = renderer._handle_settings_request(
        SettingsRequestEvent(request_id="s4", request="clear_password")
    )

    service.set_value.assert_called_once_with("uploads", True)
    service.set_password.assert_called_once_with("pw")
    service.clear_password.assert_called_once_with()
    no_network = {"hostname": None, "ip_address": None, "web_port": 8123, "upload_qr": None}
    assert status == SettingsResultCommand(
        request_id="s1", request="status", ok=True, data={"uploads": False, "upload": no_network}
    )
    assert changed.data == {"uploads": True, "upload": no_network}
    assert password.data["password_set"] is True
    assert cleared.data["password_set"] is False


def test_settings_answer_carries_the_upload_address(
    mock_publisher, mock_subscriber, plugin_loader, tmp_path
) -> None:
    service = MagicMock()
    service.snapshot.return_value = {}
    manager = MagicMock()
    manager.status.return_value = NetworkStatus(
        connected=True, hostname="picframe.local", ip_address="192.168.1.42"
    )
    renderer = _settings_renderer(
        mock_publisher, mock_subscriber, plugin_loader, tmp_path, service, manager
    )

    result = renderer._handle_settings_request(
        SettingsRequestEvent(request_id="s1", request="status")
    )

    assert result.data["upload"] == {
        "hostname": "picframe.local",
        "ip_address": "192.168.1.42",
        "web_port": 8123,
        "upload_qr": qr_matrix("http://192.168.1.42:8123/upload"),
    }


def test_settings_answer_survives_a_network_status_failure(
    mock_publisher, mock_subscriber, plugin_loader, tmp_path
) -> None:
    service = MagicMock()
    service.snapshot.return_value = {"uploads": True}
    manager = MagicMock()
    manager.status.side_effect = NetworkError("nmcli missing")
    renderer = _settings_renderer(
        mock_publisher, mock_subscriber, plugin_loader, tmp_path, service, manager
    )

    result = renderer._handle_settings_request(
        SettingsRequestEvent(request_id="s1", request="status")
    )

    assert result.ok is True
    assert result.data["upload"]["ip_address"] is None


def test_settings_request_refusal_and_failure_are_answered(
    mock_publisher, mock_subscriber, plugin_loader, tmp_path, caplog
) -> None:
    service = MagicMock()
    service.set_value.side_effect = FrameSettingsError("clock_format must be 12h or 24h.")
    service.set_password.side_effect = RuntimeError("disk full")
    renderer = _settings_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path, service)

    refused = renderer._handle_settings_request(
        SettingsRequestEvent(request_id="s1", request="set", setting="clock_format", value="9h")
    )
    with caplog.at_level(logging.INFO):
        failed = renderer._handle_settings_request(
            SettingsRequestEvent(request_id="s2", request="set_password", password="pw-secret")
        )
    unknown = renderer._handle_settings_request(
        SettingsRequestEvent(request_id="s3", request="reboot")
    )

    assert refused.ok is False
    assert refused.error == "clock_format must be 12h or 24h."
    assert failed.ok is False
    assert failed.error == "The frame could not change the setting."
    assert "pw-secret" not in caplog.text
    assert unknown.ok is False


def test_settings_request_event_is_answered_over_ipc(
    mock_publisher, mock_subscriber, plugin_loader, tmp_path
) -> None:
    service = MagicMock()
    service.snapshot.return_value = {"uploads": False}
    renderer = _settings_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path, service)
    conn = MagicMock()
    renderer._conn = conn
    with patch.object(wor.threading, "Thread") as thread_cls:
        thread_cls.side_effect = lambda target, **kwargs: MagicMock(start=target)
        renderer._handle_event(SettingsRequestEvent(request_id="s1", request="status"))
    sent = SettingsResultCommand.from_dict(json.loads(conn.send.call_args[0][0]))
    assert sent.request_id == "s1"
    assert sent.ok is True


def test_worker_config_carries_display_rotation_state(
    mock_publisher: MagicMock,
    mock_subscriber: MagicMock,
    plugin_loader: PluginLoader,
    tmp_path,
) -> None:
    """The dock's orientation button state is read fresh for every config push."""
    renderer = make_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path)
    state = {"available": True, "rotation": 0, "portrait": True}
    renderer._display_rotation_state = lambda: state
    renderer._overlay_config = {"enabled": True}
    assert renderer._worker_config()["display_rotation"] == state
    assert "display_rotation" not in renderer._overlay_config


def test_worker_config_omits_display_rotation_without_a_provider(
    mock_publisher: MagicMock,
    mock_subscriber: MagicMock,
    plugin_loader: PluginLoader,
    tmp_path,
) -> None:
    renderer = make_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path)
    assert "display_rotation" not in renderer._worker_config()


class _InlineThread:
    """Runs a thread target at ``start()`` so tests see its effect at once."""

    def __init__(self, target: Any, args: tuple[Any, ...] = (), **_kwargs: Any) -> None:
        self._target = target
        self._args = args

    def start(self) -> None:
        self._target(*self._args)


def test_dock_media_action_stores_the_choice_through_frame_settings(
    mock_publisher, mock_subscriber, plugin_loader, tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr(
        "picframe.core.renderers.webkit_overlay_renderer.threading.Thread", _InlineThread
    )
    service = MagicMock()
    renderer = _settings_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path, service)

    renderer._handle_event(InputEvent(action=INPUT_ACTION_SHOW_VIDEOS))

    service.set_value.assert_called_once_with("media_types", "videos")
    # No playback command: the change travels as SET_CONFIG from FrameSettings.
    mock_publisher.publish.assert_not_called()


def test_dock_media_action_without_settings_is_logged_and_dropped(
    mock_publisher, mock_subscriber, plugin_loader, tmp_path, caplog
) -> None:
    renderer = _settings_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path, None)

    with caplog.at_level("WARNING"):
        renderer._handle_event(InputEvent(action=INPUT_ACTION_SHOW_IMAGES))

    mock_publisher.publish.assert_not_called()
    assert "settings are not available" in caplog.text


def test_dock_media_action_failure_is_logged(
    mock_publisher, mock_subscriber, plugin_loader, tmp_path, caplog
) -> None:
    service = MagicMock()
    service.set_value.side_effect = RuntimeError("disk full")
    renderer = _settings_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path, service)

    with caplog.at_level("ERROR"):
        renderer._apply_media_types("images")

    assert "could not show images" in caplog.text


def test_media_type_actions_are_not_playback_commands() -> None:
    assert _command_for_input_action(INPUT_ACTION_SHOW_IMAGES) is None


def test_worker_config_carries_media_types(
    mock_publisher, mock_subscriber, plugin_loader, tmp_path
) -> None:
    service = MagicMock()
    service.media_types.return_value = "images"
    renderer = _settings_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path, service)

    assert renderer._worker_config()["media_types"] == "images"


def test_worker_config_omits_media_types_without_settings(
    mock_publisher, mock_subscriber, plugin_loader, tmp_path
) -> None:
    renderer = _settings_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path, None)

    assert "media_types" not in renderer._worker_config()


def _model_config_changed() -> StateEvent:
    return StateEvent(state=State.CONFIG_CHANGED, payload={"updated_sections": ["model"]})


def test_model_config_change_pushes_new_media_types_to_the_dock(
    mock_publisher, mock_subscriber, plugin_loader, tmp_path
) -> None:
    service = MagicMock()
    service.media_types.return_value = "all"
    renderer = _settings_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path, service)
    renderer._worker_config()
    renderer._running = True
    sent: list[Any] = []
    renderer._send_command = sent.append  # type: ignore[method-assign]

    service.media_types.return_value = "videos"
    renderer._on_state_event(_model_config_changed())

    assert len(sent) == 1
    assert isinstance(sent[0], SetConfigCommand)
    assert sent[0].config["media_types"] == "videos"
    # The playback-state cache is untouched by a config signal.
    assert renderer._last_playback_state is None


def test_model_config_change_without_new_media_types_sends_nothing(
    mock_publisher, mock_subscriber, plugin_loader, tmp_path
) -> None:
    service = MagicMock()
    service.media_types.return_value = "images"
    renderer = _settings_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path, service)
    renderer._worker_config()
    renderer._running = True
    sent: list[Any] = []
    renderer._send_command = sent.append  # type: ignore[method-assign]

    renderer._on_state_event(_model_config_changed())
    renderer._on_state_event(
        StateEvent(state=State.CONFIG_CHANGED, payload={"updated_sections": ["viewer"]})
    )

    assert sent == []


def _dock_renderer(
    mock_publisher: MagicMock,
    mock_subscriber: MagicMock,
    plugin_loader: PluginLoader,
    tmp_path: Any,
    *,
    display_power: Any = None,
    media_library: Any = None,
    network_manager: Any = None,
) -> WebKitOverlayRenderer:
    renderer = WebKitOverlayRenderer(
        event_publisher=mock_publisher,
        event_subscriber=mock_subscriber,
        plugin_loader=plugin_loader,
        html_dir=str(tmp_path),
        plugin_dir=str(tmp_path),
        ws_port=9000,
        overlay_config={"enabled": True},
        display_power=display_power,
        media_library=media_library,
        network_manager=network_manager,
    )
    renderer._availability = True
    return renderer


def test_dock_brightness_value_is_published_as_set_brightness(
    mock_publisher, mock_subscriber, plugin_loader, tmp_path
) -> None:
    from picframe.core.renderers.overlay_ipc import BrightnessRequestEvent

    renderer = _dock_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path)

    with patch.object(renderer, "_send_command") as mock_send:
        renderer._handle_event(BrightnessRequestEvent(value=0.3))

    event = mock_publisher.publish.call_args[0][0]
    assert event == CommandEvent(command=Command.SET_BRIGHTNESS, payload=0.3)
    mock_send.assert_not_called()


def test_dock_brightness_question_is_answered_with_the_display_level(
    mock_publisher, mock_subscriber, plugin_loader, tmp_path, monkeypatch
) -> None:
    from picframe.core.renderers.overlay_ipc import (
        BrightnessRequestEvent,
        BrightnessResultCommand,
    )

    monkeypatch.setattr(
        "picframe.core.renderers.webkit_overlay_renderer.threading.Thread", _InlineThread
    )
    display_power = MagicMock()
    display_power.get_brightness.return_value = 0.06
    renderer = _dock_renderer(
        mock_publisher, mock_subscriber, plugin_loader, tmp_path, display_power=display_power
    )

    with patch.object(renderer, "_send_command") as mock_send:
        renderer._handle_event(BrightnessRequestEvent(value=None))

    mock_send.assert_called_once_with(BrightnessResultCommand(value=0.06))
    mock_publisher.publish.assert_not_called()


def test_dock_brightness_question_without_display_power_answers_unknown(
    mock_publisher, mock_subscriber, plugin_loader, tmp_path, monkeypatch
) -> None:
    from picframe.core.renderers.overlay_ipc import (
        BrightnessRequestEvent,
        BrightnessResultCommand,
    )

    monkeypatch.setattr(
        "picframe.core.renderers.webkit_overlay_renderer.threading.Thread", _InlineThread
    )
    renderer = _dock_renderer(mock_publisher, mock_subscriber, plugin_loader, tmp_path)

    with patch.object(renderer, "_send_command") as mock_send:
        renderer._handle_event(BrightnessRequestEvent(value=None))

    mock_send.assert_called_once_with(BrightnessResultCommand(value=None))


def test_dock_remove_moves_everything_on_screen_to_the_bin_and_moves_on(
    mock_publisher, mock_subscriber, plugin_loader, tmp_path, monkeypatch
) -> None:
    from picframe.core.models.media import DisplayLayout
    from picframe.core.renderers.overlay_ipc import INPUT_ACTION_TRASH_CURRENT

    monkeypatch.setattr(
        "picframe.core.renderers.webkit_overlay_renderer.threading.Thread", _InlineThread
    )
    library = MagicMock()
    library.trash.return_value = {"trashed": [7, 8], "failed": []}
    renderer = _dock_renderer(
        mock_publisher, mock_subscriber, plugin_loader, tmp_path, media_library=library
    )
    renderer._running = True
    pair = DisplayItem(
        layout=DisplayLayout.PORTRAIT_PAIR,
        items=[_make_media_item(id=7), _make_media_item(id=8, filepath="/photos/b.jpg")],
    )
    with patch.object(renderer, "_send_command"):
        renderer._on_media_changed(CurrentMediaChangedEvent(media_item=pair))

    renderer._handle_event(InputEvent(action=INPUT_ACTION_TRASH_CURRENT))

    library.trash.assert_called_once_with((7, 8))
    mock_publisher.publish.assert_called_once_with(CommandEvent(command=Command.NEXT))


def test_dock_remove_does_not_skip_when_nothing_was_moved(
    mock_publisher, mock_subscriber, plugin_loader, tmp_path, monkeypatch
) -> None:
    from picframe.core.renderers.overlay_ipc import INPUT_ACTION_TRASH_CURRENT
    from picframe.core.services.media_library import MediaLibraryError

    monkeypatch.setattr(
        "picframe.core.renderers.webkit_overlay_renderer.threading.Thread", _InlineThread
    )
    library = MagicMock()
    library.trash.return_value = {"trashed": [], "failed": [{"id": 7, "reason": "outside"}]}
    renderer = _dock_renderer(
        mock_publisher, mock_subscriber, plugin_loader, tmp_path, media_library=library
    )
    renderer._on_screen_media_ids = (7,)

    renderer._handle_event(InputEvent(action=INPUT_ACTION_TRASH_CURRENT))
    mock_publisher.publish.assert_not_called()

    library.trash.side_effect = MediaLibraryError("bin inside pictures")
    renderer._handle_event(InputEvent(action=INPUT_ACTION_TRASH_CURRENT))
    published = mock_publisher.publish.call_args[0][0]
    assert isinstance(published, SystemErrorEvent)


def test_dock_remove_without_a_bin_or_media_does_nothing(
    mock_publisher, mock_subscriber, plugin_loader, tmp_path, caplog
) -> None:
    from picframe.core.renderers.overlay_ipc import INPUT_ACTION_TRASH_CURRENT

    library = MagicMock()
    renderer = _dock_renderer(
        mock_publisher, mock_subscriber, plugin_loader, tmp_path, media_library=library
    )

    with caplog.at_level("WARNING"):
        renderer._handle_event(InputEvent(action=INPUT_ACTION_TRASH_CURRENT))

    library.trash.assert_not_called()
    mock_publisher.publish.assert_not_called()
    assert "nothing is on screen" in caplog.text


def test_address_panel_gets_the_frame_url_and_qr_once(
    mock_publisher, mock_subscriber, plugin_loader, tmp_path, monkeypatch
) -> None:
    from picframe.core.renderers.overlay_ipc import PluginDataCommand

    monkeypatch.setattr(
        "picframe.core.renderers.webkit_overlay_renderer.threading.Thread", _InlineThread
    )
    network = MagicMock()
    network.status.return_value = NetworkStatus(
        connected=True, hostname="picframe", ip_address="10.0.0.93"
    )
    renderer = _dock_renderer(
        mock_publisher, mock_subscriber, plugin_loader, tmp_path, network_manager=network
    )

    with patch.object(renderer, "_send_command") as mock_send:
        renderer._handle_event(ReadyEvent())
        renderer._refresh_address(force=True)

    mock_send.assert_called_once()
    command = mock_send.call_args[0][0]
    assert isinstance(command, PluginDataCommand)
    assert command.plugin_id == "address"
    assert command.key == "address"
    assert command.value["url"] == "http://10.0.0.93:9000/"
    assert command.value["hostname"] == "picframe"
    assert command.value["qr"] and set("".join(command.value["qr"])) <= {"0", "1"}


def test_address_panel_says_offline_when_disconnected(
    mock_publisher, mock_subscriber, plugin_loader, tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr(
        "picframe.core.renderers.webkit_overlay_renderer.threading.Thread", _InlineThread
    )
    network = MagicMock()
    network.status.return_value = NetworkStatus(connected=False)
    renderer = _dock_renderer(
        mock_publisher, mock_subscriber, plugin_loader, tmp_path, network_manager=network
    )

    with patch.object(renderer, "_send_command") as mock_send:
        renderer._refresh_address(force=True)

    assert mock_send.call_args[0][0].value == {"url": None, "qr": None, "hostname": None}


def test_address_refresh_is_rate_limited(
    mock_publisher, mock_subscriber, plugin_loader, tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr(
        "picframe.core.renderers.webkit_overlay_renderer.threading.Thread", _InlineThread
    )
    network = MagicMock()
    network.status.return_value = NetworkStatus(connected=False)
    renderer = _dock_renderer(
        mock_publisher, mock_subscriber, plugin_loader, tmp_path, network_manager=network
    )

    with patch.object(renderer, "_send_command"):
        renderer._refresh_address(force=True)
        renderer._refresh_address()

    assert network.status.call_count == 1
