"""Makes everything that main() needs one time at the start: the backends, the
D-Bus agents and the StatusWorker.

curses must already be started, because setup_theme() uses it.
"""

from dataclasses import dataclass, field

from tuicc.config import load_config, Config
from tuicc.render import apply_auto_fh
from tuicc.theme_setup import setup_theme, assign_control_toggle_pairs
from tuicc.actions import ActionContext
from tuicc.providers.base import Provider
from tuicc.providers.registry import build_provider
from tuicc.connectivity.base import WifiAgent
from tuicc.connectivity.registry import build_wifi_backend, build_wifi_agent, build_bluetooth_backend
from tuicc.connectivity.bluez_agent import BluezAgent
from tuicc.audio.registry import build_audio_backend
from tuicc.media.mpris import MprisBackend
from tuicc.media.cava import CavaReader
from tuicc.status_worker import StatusWorker, Domain
from tuicc.push_worker import PushWorker, PushDomain
from tuicc.combined_status import CombinedStatus
from tuicc import control
from tuicc import battery
from tuicc import brightness
from tuicc import procmon
from tuicc import sysinfo
from tuicc import sensors
from tuicc import diagnostics
from tuicc import weather
from tuicc import tree_refresh
from tuicc.tree_refresh import TreeRefresh


@dataclass
class AppContext:
    """What main() needs from build_app(). It exists until tuicc stops.
    RenderContext and ActionContext are different: they are for one frame or
    one action.
    """
    cfg: Config
    theme_pairs: dict
    control_colors: dict
    provider: Provider
    wifi_agent: WifiAgent
    bluez_agent: BluezAgent | None
    pid_feed: procmon.PidFeed
    # A CombinedStatus. Weather, and battery if pyudev is available, are in
    # the PushWorker. All other domains are in the StatusWorker.
    status_worker: CombinedStatus
    cava_reader: CavaReader
    action_ctx: ActionContext
    # The result of Provider.wm_config(), or None.
    wm_config: object
    # Decides when to read the WM tree again, see tree_refresh.py. The
    # default reads it in each frame, which is correct for tests.
    tree_refresh: TreeRefresh = field(default_factory=TreeRefresh)


def build_app(preset_override: int | None = None) -> AppContext:
    """Make the AppContext.

    There is no unit test, because this needs curses, a WM and D-Bus.
    preset_override goes to load_config(). main() calculates it, because it
    needs the size of the terminal.
    """
    cfg = load_config(preset_override=preset_override)
    # The heights of fh_auto boxes depend on the config, so this must run
    # after load_config(). See render.apply_auto_fh().
    apply_auto_fh(cfg.layout, cfg)
    theme_pairs = setup_theme(cfg.theme)
    # The colors of [[control.toggle]] use curses pairs after those of the
    # theme. They also contain the background color.
    control_colors = assign_control_toggle_pairs(
        cfg.control_toggles, len(theme_pairs) + 1, cfg.theme.get("background", -1)
    )
    provider = build_provider(cfg.provider_name)
    # This must run before mark_self(), see
    # Provider.cleanup_stale_self_marks().
    provider.cleanup_stale_self_marks()
    provider.mark_self(cfg.self_app_id)
    # One time only, because the config of the WM rarely changes.
    wm_config = provider.wm_config()

    wifi_backend = build_wifi_backend(cfg.wifi_backend_name)
    bluetooth_backend = build_bluetooth_backend(cfg.bluetooth_backend_name)
    # Each WiFi backend has an agent, see registry.py.
    wifi_agent = build_wifi_agent(cfg.wifi_backend_name)
    # There is only one Bluetooth backend.
    bluez_agent = BluezAgent() if cfg.bluetooth_backend_name == "bluez" else None
    audio_backend = build_audio_backend(cfg.audio_backend_name)
    media_backend = MprisBackend()
    # The "windows" domain runs in the background and must not use the
    # provider. It gets the list of windows from the PidFeed, see
    # procmon.py. The samplers compare two polls, so they are made one time
    # only.
    pid_feed = procmon.PidFeed()
    # The "windows" domain below uses these.
    proc_sampler = procmon.ProcMonSampler()
    sysinfo_sampler = sysinfo.SysInfoSampler()
    sensors_source = sensors.SensorsSource()
    # One shared worker for every domain below: polled one after another
    # on one thread, actions on threads of their own (status_worker.py).
    domains = [
        Domain(
            name="wifi",
            poll=wifi_backend.get_networks,
            actions={
                "connect": wifi_backend.connect,
                # disconnect() has no argument, because only one network can
                # be connected.
                "disconnect": lambda ssid: wifi_backend.disconnect(),
                "scan": lambda _arg: wifi_backend.scan(),
                "forget": wifi_backend.forget,
                "connect_hidden": wifi_backend.connect_hidden,
                "set_powered": lambda powered: wifi_backend.set_powered(powered),
            },
            announce={
                "scan": "WiFi scan",
                "forget": "Forgetting the network",
                "connect_hidden": "Connecting to the hidden network",
                "set_powered": "WiFi on/off",
            },
        ),
        # One object, not a list. It has no actions. The power action is in
        # the "wifi" domain, because the module looks there for errors of
        # all WiFi actions.
        Domain(
            name="wifi_adapter",
            poll=wifi_backend.get_adapter_info,
            actions={},
        ),
        # Data about the current connection, see ConnectionDiagnostics.
        Domain(
            name="wifi_diagnostics",
            poll=wifi_backend.get_connection_diagnostics,
            actions={},
        ),
        Domain(
            name="bluetooth",
            poll=bluetooth_backend.get_devices,
            actions={
                "connect": bluetooth_backend.connect,
                "disconnect": bluetooth_backend.disconnect,
                "discover": lambda _arg: bluetooth_backend.start_discovery(),
                "set_powered": lambda powered: bluetooth_backend.set_powered(powered),
                "set_pairable": lambda pairable: bluetooth_backend.set_pairable(pairable),
                # A (device_id, trusted) tuple, as audio's set_volume below.
                "set_trusted": lambda arg: bluetooth_backend.set_trusted(arg[0], arg[1]),
            },
            announce={
                "discover": "Bluetooth scan",
                "set_powered": "Bluetooth on/off",
                "set_pairable": "Pairable on/off",
                "set_trusted": "Bluetooth trust",
            },
        ),
        # The adapter, not a device.
        Domain(
            name="bluetooth_adapter",
            poll=bluetooth_backend.get_adapter_info,
            actions={},
        ),
        # A scan action ends immediately, so its pending state is too short.
        # These domains read the real scan state.
        Domain(
            name="wifi_scanning",
            poll=wifi_backend.is_scanning,
            actions={},
            poll_interval=0.5,
        ),
        Domain(
            name="bluetooth_discovering",
            poll=bluetooth_backend.is_discovering,
            actions={},
            poll_interval=0.5,
        ),
        Domain(
            name="audio",
            poll=audio_backend.get_sinks,
            actions={
                # The argument is (sink_id, value), see status_worker.py.
                "set_default_sink": audio_backend.set_default_sink,
                "set_volume": lambda arg: audio_backend.set_volume(arg[0], arg[1]),
                "set_mute": lambda arg: audio_backend.set_mute(arg[0], arg[1]),
            },
            announce={"set_default_sink": "Output switch"},
            # A short interval, because other programs can change the
            # default output.
            poll_interval=1,
        ),
        Domain(
            name="media",
            poll=media_backend.get_players,
            actions={
                "play_pause": media_backend.play_pause,
                "next": media_backend.next,
                "previous": media_backend.previous,
            },
            announce={"play_pause": "Play/pause", "next": "Next track", "previous": "Previous track"},
            poll_interval=1,  # the same reason as for "audio"
        ),
        Domain(
            name="brightness",
            poll=brightness.get_percent,
            actions={"set": brightness.set_percent},
            poll_interval=0.3,  # the same as battery
        ),
        Domain(
            name="windows",
            poll=lambda: proc_sampler.poll(pid_feed.get()),
            actions={},
        ),
        Domain(
            name="sysinfo",
            poll=sysinfo_sampler.poll,
            actions={},
        ),
        Domain(
            name="sensors",
            poll=sensors_source.poll,
            actions={},
        ),
        Domain(
            name="diagnostics",
            poll=diagnostics.poll_diagnostics,
            actions={},
            # journalctl and systemctl are slow, so the usual interval
            # applies.
        ),
    ]
    # One domain for each toggle, so that an error in one does not change
    # the others. modules/control.py calculates the next state.
    for i, toggle in enumerate(cfg.control_toggles):
        domains.append(Domain(
            name=f"toggle:{i}",
            poll=lambda toggle=toggle: control.find_current_state(toggle["states"], toggle["shell_true"]),
            actions={
                "advance": lambda target_name, toggle=toggle: control.run_state_command(
                    toggle["states"], target_name, toggle["shell_true"]
                ),
            },
        ))
    # The domains with a thread of their own.
    push_domains = []
    # Only if [weather] is in the config. If not, the domain would always
    # have an error.
    if cfg.weather_lat is not None or cfg.weather_geoclue or cfg.weather_ip_approx:
        weather_source = weather.WeatherSource(cfg)
        push_domains.append(PushDomain(name="weather", watch=weather_source.watch, refresh=weather_source.refresh))

    # If pyudev works, the kernel reports changes of the battery. If not,
    # the battery is read again and again. See
    # CLAUDE/NOTES/design-decisions.md#battery-push-pyudev.
    if battery.PYUDEV_AVAILABLE:
        push_domains.append(PushDomain(name="battery", watch=battery.watch, refresh=battery.read_status))
    else:
        domains.append(Domain(name="battery", poll=battery.read_status, poll_interval=0.3))

    status_worker = CombinedStatus(StatusWorker(domains), PushWorker(push_domains))
    status_worker.start()

    # The agents must be registered before the first connection. If this
    # fails, get_error() has the reason.
    wifi_agent.start()
    if bluez_agent is not None:
        bluez_agent.start()

    # cava gives data all the time, so it is not a domain. It runs only
    # while music plays.
    cava_reader = CavaReader()

    action_ctx = ActionContext(provider=provider, status=status_worker)

    return AppContext(
        cfg=cfg,
        theme_pairs=theme_pairs,
        control_colors=control_colors,
        provider=provider,
        wifi_agent=wifi_agent,
        bluez_agent=bluez_agent,
        pid_feed=pid_feed,
        status_worker=status_worker,
        cava_reader=cava_reader,
        action_ctx=action_ctx,
        wm_config=wm_config,
        tree_refresh=tree_refresh.start(provider),
    )
