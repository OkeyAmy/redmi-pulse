"""Device selection and read-only device context assembly."""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence

from .adb import AdbClient, AdbError, connect_device as _connect_device, validate_package_id
from .models import CommandResult, Device, DeviceContext
from .scan import collect_scan, parse_supported_refresh_rates

_COMPONENT_RE = re.compile(r"([A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)+)/")
_PACKAGE_RE = re.compile(r"\b([A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)+)\b")


def choose_device(
    devices: Sequence[Device],
    input_fn: Callable[[str], str] = input,
    output_fn: Callable[[str], object] = print,
) -> Device | None:
    """Show every device and keep prompting until an authorized row is selected."""
    if not devices:
        output_fn("No ADB devices found.")
        return None

    output_fn("Which phone do you want to check?")
    for index, device in enumerate(devices, start=1):
        model = re.sub(r"[^A-Za-z0-9._ -]", "", device.model or "") or "Unknown model"
        if device.ready:
            state_label = "connected"
        elif device.state == "unauthorized":
            state_label = "needs permission"
        else:
            state_label = device.state
        output_fn(
            f"{index}  {model} — {state_label} "
            f"({device.transport}; {device.masked_serial})"
        )

    while True:
        answer = input_fn("Type a device number: ").strip()
        if not answer.isdecimal():
            output_fn("Enter one of the listed device numbers.")
            continue
        index = int(answer)
        if not 1 <= index <= len(devices):
            output_fn("That number is not in the device list.")
            continue
        device = devices[index - 1]
        if not device.ready:
            output_fn(
                f"That device is {device.state}; only an authorized device can be scanned."
            )
            continue
        return device


def connect_device(
    adb_path: str,
    device: Device,
    runner: Callable[..., CommandResult] | None = None,
) -> AdbClient:
    """Create an ADB client pinned to the selected device."""
    return _connect_device(adb_path, device, runner=runner)


def _probe_ok(adb: AdbClient, *args: str, timeout: int = 10) -> str | None:
    try:
        result = adb.shell(*args, timeout=timeout)
    except AdbError:
        return None
    if result.returncode != 0:
        return None
    text = result.stdout.strip()
    return text if text else None


def _query_launchable_packages(adb: AdbClient) -> tuple[str, ...]:
    output = _probe_ok(
        adb,
        "cmd",
        "package",
        "query-activities",
        "--brief",
        "--user",
        "0",
        "-a",
        "android.intent.action.MAIN",
        "-c",
        "android.intent.category.LAUNCHER",
        timeout=15,
    )
    if not output:
        return ()
    packages: list[str] = []
    for match in _COMPONENT_RE.finditer(output):
        pkg = match.group(1)
        if pkg not in packages:
            packages.append(pkg)
    return tuple(packages)


def _discover_core_packages(adb: AdbClient) -> tuple[str, ...]:
    """Dynamically discover this device's launcher, dialer, SMS, keyboard, and core UI."""
    candidates: list[str] = []

    def add_pkg(pkg: str | None) -> None:
        if not pkg:
            return
        try:
            clean = validate_package_id(pkg)
        except ValueError:
            return
        if clean not in candidates:
            candidates.append(clean)

    home_out = _probe_ok(
        adb,
        "cmd",
        "package",
        "resolve-activity",
        "--brief",
        "-c",
        "android.intent.category.HOME",
        "-a",
        "android.intent.action.MAIN",
    )
    if home_out:
        match = _COMPONENT_RE.search(home_out)
        if match:
            add_pkg(match.group(1))

    for role in ("android.app.role.DIALER", "android.app.role.SMS"):
        role_out = _probe_ok(adb, "cmd", "role", "get-role-holders", role)
        if role_out:
            for match in _PACKAGE_RE.finditer(role_out):
                add_pkg(match.group(1))

    ime_out = _probe_ok(adb, "settings", "get", "secure", "default_input_method")
    if ime_out and "/" in ime_out:
        add_pkg(ime_out.split("/", 1)[0].strip())

    for fallback in (
        "com.android.systemui",
        "com.android.settings",
        "com.android.phone",
        "com.google.android.gms",
        "com.google.android.webview",
        "com.android.vending",
    ):
        if _probe_ok(adb, "pm", "path", fallback):
            add_pkg(fallback)

    return tuple(candidates)


def _discover_ad_bloat_packages(adb: AdbClient) -> tuple[str, ...]:
    """Return installed non-essential ad, telemetry, and carousel daemons (never user/system core apps)."""
    candidates = (
        "com.miui.msa.global",
        "com.miui.analytics",
        "com.miui.daemon",
        "com.miui.android.fashiongallery",
        "com.mi.appfinder",
        "com.xiaomi.mipicks",
        "com.xiaomi.discover",
        "com.xiaomi.aicr",
        "com.facebook.services",
        "com.facebook.system",
        "com.facebook.appmanager",
    )
    found: list[str] = []
    for pkg in candidates:
        if _probe_ok(adb, "pm", "path", pkg):
            found.append(pkg)
    return tuple(found)


def _discover_call_path_packages(adb: AdbClient) -> tuple[str, ...]:
    """Discover the active dialer and telephony packages to protect from Doze."""
    candidates: list[str] = []
    role_out = _probe_ok(adb, "cmd", "role", "get-role-holders", "android.app.role.DIALER")
    if role_out:
        for match in _PACKAGE_RE.finditer(role_out):
            pkg = match.group(1)
            try:
                clean = validate_package_id(pkg)
            except ValueError:
                continue
            if clean not in candidates:
                candidates.append(clean)
    for fallback in ("com.google.android.dialer", "com.android.phone"):
        if fallback not in candidates and _probe_ok(adb, "pm", "path", fallback):
            candidates.append(fallback)
    return tuple(candidates)


def build_device_context(adb: AdbClient, device: Device) -> DeviceContext:
    """Collect observations and real capability probes for one selected device."""
    observations = tuple(collect_scan(adb, device))
    capabilities: dict[str, object] = {item.key: item.status for item in observations}

    anim_keys = (
        "window_animation_scale",
        "transition_animation_scale",
        "animator_duration_scale",
    )
    capabilities["animation_scales"] = all(
        _probe_ok(adb, "settings", "get", "global", key) is not None for key in anim_keys
    )
    capabilities["disable_window_blurs"] = (
        _probe_ok(adb, "settings", "get", "global", "disable_window_blurs") is not None
    )
    capabilities["wallpaper_animation"] = (
        _probe_ok(adb, "settings", "get", "global", "wallpaper_animation_supported") is not None
    )

    display_dump = _probe_ok(adb, "dumpsys", "display", timeout=10)
    supported_rates = parse_supported_refresh_rates(display_dump)
    capabilities["supported_refresh_rates"] = supported_rates

    miui_rate = _probe_ok(adb, "settings", "get", "secure", "miui_refresh_rate")
    capabilities["miui_refresh_rate"] = bool(
        miui_rate and miui_rate.lower() != "null"
    )
    capabilities["standard_refresh_rate"] = len(supported_rates) > 1

    speed_mode = _probe_ok(adb, "settings", "get", "system", "speed_mode")
    capabilities["hyperos_speed_mode"] = speed_mode in {"0", "1"}

    mem_total = next((item for item in observations if item.key == "memory.total"), None)
    if mem_total and mem_total.status != "unknown":
        m = re.search(r"(\d+(?:\.\d+)?)\s*MiB", mem_total.value)
        capabilities["total_ram_gib"] = round(float(m.group(1)) / 1024.0, 2) if m else None
    else:
        capabilities["total_ram_gib"] = None

    appop_probe = _probe_ok(
        adb, "cmd", "appops", "get", "com.android.settings", "RUN_ANY_IN_BACKGROUND"
    )
    capabilities["run_any_in_background"] = bool(
        appop_probe
        and (
            "RUN_ANY_IN_BACKGROUND" in appop_probe
            or "Default mode:" in appop_probe
            or "No operations" in appop_probe
        )
    )
    capabilities["art_compile"] = any(
        item.key == "runtime.dexopt" and item.status != "unknown"
        for item in observations
    )
    capabilities["memory_oom_tuning"] = (
        _probe_ok(adb, "device_config", "get", "activity_manager", "max_cached_processes")
        is not None
    )
    freezer_setting = _probe_ok(adb, "settings", "get", "global", "cached_apps_freezer")
    powmillet = _probe_ok(adb, "getprop", "persist.sys.powmillet.enable")
    if (powmillet or "").strip().lower() == "true":
        capabilities["cached_apps_freezer"] = False
        capabilities["cached_apps_freezer_blocked_reason"] = (
            "Overridden by Xiaomi powmillet (persist.sys.powmillet.enable=true); "
            "ActivityManager keeps use_freezer=false."
        )
    else:
        capabilities["cached_apps_freezer"] = freezer_setting is not None
    capabilities["system_tracing_off"] = (
        _probe_ok(adb, "settings", "get", "global", "activity_starts_logging_enabled")
        is not None
        and _probe_ok(adb, "device_config", "get", "interaction_jank_monitor", "enabled")
        is not None
    )
    capabilities["background_scans_off"] = (
        _probe_ok(adb, "settings", "get", "global", "wifi_scan_always_enabled") is not None
        and _probe_ok(adb, "settings", "get", "global", "ble_scan_always_enabled") is not None
    )
    call_pkgs = _discover_call_path_packages(adb)
    capabilities["call_path_packages"] = call_pkgs
    capabilities["call_path_protection"] = bool(
        call_pkgs and _probe_ok(adb, "cmd", "deviceidle", "whitelist") is not None
    )
    rt_list = _probe_ok(adb, "settings", "get", "system", "rt_pkg_white_list")
    turbosched = _probe_ok(adb, "getprop", "persist.sys.turbosched.enable")
    if (turbosched or "").strip().lower() in {"false", "0"}:
        capabilities["hyperos_rt_scheduler"] = False
        capabilities["hyperos_rt_scheduler_blocked_reason"] = (
            "HyperOS TurboSched is disabled in firmware (persist.sys.turbosched.enable=false)."
        )
    else:
        capabilities["hyperos_rt_scheduler"] = bool(rt_list and rt_list.lower() != "null")
    ad_pref = _probe_ok(adb, "settings", "get", "global", "personalized_ad_enabled")
    dbg_log = _probe_ok(adb, "settings", "get", "secure", "upload_debug_log_pref")
    capabilities["hyperos_privacy_trim"] = any(
        val and val.lower() != "null" for val in (ad_pref, dbg_log)
    )
    ad_bloat = _discover_ad_bloat_packages(adb)
    capabilities["ad_bloat_packages"] = ad_bloat
    capabilities["ad_bloat_containment"] = bool(
        ad_bloat and capabilities["run_any_in_background"] is True
    )
    capabilities["launchable_packages"] = _query_launchable_packages(adb)
    capabilities["core_packages"] = _discover_core_packages(adb)

    return DeviceContext(
        device=device,
        observations=observations,
        capabilities=capabilities,
    )
