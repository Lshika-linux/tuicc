"""One-time construction of every long-lived dependency main()'s loop
needs — backends, D-Bus agents, the shared StatusWorker — split out so
this whole "build the world" step can be read independent of the render
loop and curses event handling that follows it.

Not curses-free despite taking no `stdscr` argument: build_app() calls
theme_setup.setup_theme(), which calls curses.start_color(), which
requires curses.initscr() to already have run. True by the time main()
calls this (curses.wrapper(main) in main.py's own __main__ block
guarantees it) — NOT true if build_app() is ever called standalone,
which is also why there's no test file here (see build_app()'s own
docstring).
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
    """What main()'s loop still needs once build_app() returns — every
    other name build_app() constructs (backends, samplers, the domains
    list itself) is folded into one of these fields and has no life of
    its own past that function.

    A third "*Context" type alongside RenderContext (context.py,
    per-frame render state) and ActionContext (actions.py, a
    TARGET_KIND handler's .provider/.connectivity) — same naming
    family, different scope: this one is whole-app-lifetime, built
    once, not rebuilt or narrowed per frame/action like the other two.
    """
    cfg: Config
    theme_pairs: dict
    control_colors: dict
    provider: Provider
    wifi_agent: WifiAgent
    bluez_agent: BluezAgent | None
    pid_feed: procmon.PidFeed
    # Always a CombinedStatus now (see build_app()) — routes every
    # domain to the shared StatusWorker except weather and (when
    # battery.PYUDEV_AVAILABLE) battery, which are PushDomains of the
    # PushWorker. An empty PushWorker (nothing pushed) is a harmless,
    # valid CombinedStatus too, so this stays one type regardless of
    # which case applies.
    status_worker: CombinedStatus
    cava_reader: CavaReader
    action_ctx: ActionContext
    # Provider.wm_config()'s result — None on i3/older setups or a WM
    # whose config wasn't parseable. See RenderContext.wm_config's own
    # docstring for why this is built once here, not per-frame.
    wm_config: object
    # When update_frame() re-reads the WM tree — see tree_refresh.py.
    # The default (no subscription) re-reads every frame, which is what
    # tests building an AppContext by hand get.
    tree_refresh: TreeRefresh = field(default_factory=TreeRefresh)


def build_app(preset_override: int | None = None) -> AppContext:
    """Not unit-tested: setup_theme() below hits curses.start_color(),
    which raises outside a real curses.initscr() session, and
    build_provider()/the backend constructors can hit real WM IPC or
    D-Bus — same untestable-by-design territory theme_setup.py's own
    curses-touching functions are already in (tests/test_theme.py only
    covers the curses-free theme.py). Covered by the full test suite
    staying green plus a live-start smoke check instead.

    preset_override passes straight through to load_config() — main()
    computes it (config.pick_preset_for_size() against the real
    terminal grid, only available once curses.wrapper() has handed it
    stdscr) before calling build_app(), since build_app() itself stays
    deliberately stdscr-free otherwise (see this module's own docstring).
    """
    cfg = load_config(preset_override=preset_override)
    # See render.py's apply_auto_fh()/layout.py's ModuleBox.fh_auto own
    # docstrings — must run after cfg is fully built (required_fh()
    # reads control_toggles/visible_slots/weather fields off it), so it
    # can't happen inside load_config() itself.
    apply_auto_fh(cfg.layout, cfg)
    theme_pairs = setup_theme(cfg.theme)
    # Second curses-pair range, for [[control.toggle]] colors — must
    # start past theme_pairs' own range or the two collide. cfg.theme's
    # own "background" (already resolved to a curses color number, or
    # -1 for "inherit") — see assign_control_toggle_pairs' own
    # docstring for why a toggle color pair needs this too.
    control_colors = assign_control_toggle_pairs(
        cfg.control_toggles, len(theme_pairs) + 1, cfg.theme.get("background", -1)
    )
    provider = build_provider(cfg.provider_name)
    # Before this instance marks its OWN window — see
    # Provider.cleanup_stale_self_marks()'s own docstring for why a
    # leftover bad mark from an earlier, crashed/killed launch has to
    # be swept up before it can keep hiding an unrelated window this
    # session too.
    provider.cleanup_stale_self_marks()
    provider.mark_self(cfg.self_app_id)
    # Once, not per-frame — see Provider.wm_config()'s own docstring
    # for why (an IPC round-trip + regex parse over the WM's whole
    # config text every single render tick would be real, needless
    # overhead for something that only changes on a WM config reload).
    wm_config = provider.wm_config()

    wifi_backend = build_wifi_backend(cfg.wifi_backend_name)
    bluetooth_backend = build_bluetooth_backend(cfg.bluetooth_backend_name)
    # Unconditional: every WIFI_BACKENDS name has a matching WIFI_AGENTS
    # entry (registry.py, enforced by test_registry.py) — no None-guard
    # needed, unlike bluez_agent below.
    wifi_agent = build_wifi_agent(cfg.wifi_backend_name)
    # Only one bluetooth backend exists today — conditional for parity
    # with wifi's config-driven selection, not a real branch yet.
    bluez_agent = BluezAgent() if cfg.bluetooth_backend_name == "bluez" else None
    audio_backend = build_audio_backend(cfg.audio_backend_name)
    media_backend = MprisBackend()
    # PidFeed: the "windows" Domain's poll() runs off the main thread
    # and must never touch `provider` — this is how it learns the
    # window list instead (procmon.py). Constructed once, not per-poll,
    # so CPU%/swap-rate/throttle samplers see consecutive polls' state.
    pid_feed = procmon.PidFeed()
    # Captured by the "windows" Domain's poll lambda below via a plain
    # closure — moving this whole function doesn't change that; the
    # lambda binds to build_app()'s own local scope same as it bound to
    # main()'s before.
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
                # WifiBackend.disconnect() takes no arg — only one
                # network connects at a time.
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
        # Single-object poll (not a list) — same precedent "battery"/
        # "wifi_scanning" below already set for a Domain that isn't a
        # per-item list. Read-only (empty actions): power toggling goes
        # through the "wifi" domain's own "set_powered" action above,
        # not a separate action here, since is_pending()/get_action_
        # error_for() keying off "wifi" is what modules/connectivity.py
        # already reads for every other wifi action.
        Domain(
            name="wifi_adapter",
            poll=wifi_backend.get_adapter_info,
            actions={},
        ),
        # Single-object poll, same shape as "wifi_adapter" above — the
        # live, negotiated details of whichever network is CURRENTLY
        # connected (frequency, real negotiated security...), genuinely
        # different information from WifiNetwork.security itself — see
        # ConnectionDiagnostics' own docstring for why the two answers
        # can differ for a real access point.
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
        # Single-object poll (not a list), same shape as "wifi_adapter"
        # — the controller/radio itself, not any one paired device.
        Domain(
            name="bluetooth_adapter",
            poll=bluetooth_backend.get_adapter_info,
            actions={},
        ),
        # Separate tiny Domains, not folded into wifi/bluetooth above:
        # scan()/start_discovery() are fire-and-forget, so is_pending()
        # alone would only flicker for one D-Bus call — these poll the
        # daemon's own real Scanning/Discovering property instead.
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
                # set_volume/set_mute take a (sink_id, value) tuple as
                # request_action's single arg — see status_worker.py.
                "set_default_sink": audio_backend.set_default_sink,
                "set_volume": lambda arg: audio_backend.set_volume(arg[0], arg[1]),
                "set_mute": lambda arg: audio_backend.set_mute(arg[0], arg[1]),
            },
            announce={"set_default_sink": "Output switch"},
            # Shorter than the 5s default: the default sink can change
            # outside tuicc's own control flow (WirePlumber auto-
            # switching) — polling is the only way to notice.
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
            poll_interval=1,  # same reasoning as "audio" above
        ),
        Domain(
            name="brightness",
            poll=brightness.get_percent,
            actions={"set": brightness.set_percent},
            poll_interval=0.3,  # matches battery; brightnessctl's own subprocess cost is cheap at this rate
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
            # journalctl/systemctl calls are real work, but not
            # time-sensitive enough to need a tighter poll_interval.
        ),
    ]
    # One Domain per toggle, not shared — one toggle's status_command
    # erroring shouldn't blank every other toggle. "advance" is the
    # only action: modules/control.py computes the next state name and
    # passes it as the arg, this domain doesn't track state itself.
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
    # Only registered when [weather] is actually configured — an
    # unconfigured feature shouldn't show up as a permanently-erroring
    # domain.
    if cfg.weather_lat is not None or cfg.weather_geoclue or cfg.weather_ip_approx:
        weather_source = weather.WeatherSource(cfg)
        push_domains.append(PushDomain(name="weather", watch=weather_source.watch, refresh=weather_source.refresh))

    # battery is a PushDomain (event-driven, pyudev-backed) when
    # actually available, a plain poll Domain otherwise — same
    # read_status() function either way, just a different worker
    # noticing when to call it. See CLAUDE/NOTES/design-decisions.md
    # #battery-push-pyudev for why pyudev specifically, and why this
    # check has to be a real runtime probe (battery.PYUDEV_AVAILABLE),
    # not just "did the package import" — no manual setup either way,
    # this falls back silently and automatically.
    if battery.PYUDEV_AVAILABLE:
        push_domains.append(PushDomain(name="battery", watch=battery.watch, refresh=battery.read_status))
    else:
        domains.append(Domain(name="battery", poll=battery.read_status, poll_interval=0.3))

    status_worker = CombinedStatus(StatusWorker(domains), PushWorker(push_domains))
    status_worker.start()

    # Unconditional, unlike cava_reader below — an agent must register
    # before any connect attempt could trigger a callback. Registration
    # failures surface via get_error(), not raised.
    wifi_agent.start()
    if bluez_agent is not None:
        bluez_agent.start()

    # Not a Domain — cava is a continuous stream, not poll-and-snapshot
    # (cava.py). Started/stopped lazily below, only while something's
    # actually playing.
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
