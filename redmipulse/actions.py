"""Allowlisted reversible settings changes with read-back and rollback."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Callable

from redmipulse.adb import AdbCommandError
from redmipulse.journal import JournalRecord, LocalJournal, pending_mutations
from redmipulse.models import ActionResult, Device, DeviceContext


ART_COMPILE_TIMEOUT = 360
HEAVY_RUNTIME_PACKAGES = frozenset(
    {
        "com.google.android.gms",
        "com.android.vending",
        "com.google.android.webview",
        "com.android.webview",
    }
)
SETTINGS_WRITE_ACTIONS = frozenset(
    {
        "animation_scale",
        "disable_window_blurs",
        "wallpaper_animation",
        "miui_refresh_rate",
        "display_refresh_rate",
        "hyperos_speed_mode",
        "cached_apps_freezer",
        "system_tracing_off",
        "background_scans_off",
        "hyperos_rt_scheduler",
        "hyperos_privacy_trim",
    }
)


PACKAGE_ID_RE = re.compile(r"^[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)+$")
ANIMATION_KEYS = (
    "window_animation_scale",
    "transition_animation_scale",
    "animator_duration_scale",
)
APP_OP = "RUN_ANY_IN_BACKGROUND"
APP_OP_MODES = frozenset({"allow", "ignore", "default", "foreground", "deny"})
FORBIDDEN_COMMANDS = frozenset(
    {"pm", "fastboot", "reboot", "wipe", "format", "setprop", "rm", "uninstall", "clear"}
)
ALLOWED_COMPILE_MODES = frozenset({"speed-profile", "speed"})
STANDBY_BUCKETS = frozenset({"active", "working_set", "frequent", "rare", "restricted"})
STANDBY_CODE_TO_NAME: dict[str, str] = {
    "10": "active",
    "20": "working_set",
    "30": "frequent",
    "40": "rare",
    "45": "restricted",
}
HYPEROS_PRIVACY_KEYS: tuple[tuple[str, str, str], ...] = (
    ("personalized_ad_enabled", "global", "personalized_ad_enabled"),
    ("lock_screen_magazine_status", "secure", "lock_screen_magazine_status"),
    ("upload_log_pref", "secure", "upload_log_pref"),
    ("upload_debug_log_pref", "secure", "upload_debug_log_pref"),
    ("OFFLINE_FIND_SCAN", "global", "OFFLINE_FIND_SCAN"),
    ("bluetooth_support_xiao_ai_scan", "global", "bluetooth_support_xiao_ai_scan"),
)
ALLOWED_DEVICE_CONFIG_KEYS: dict[str, frozenset[str]] = {
    "activity_manager": frozenset(
        {
            "max_cached_processes",
            "use_oom_re_ranking",
            "proactive_kills_enabled",
            "low_swap_threshold_percent",
            "bg_current_drain_auto_restrict_abusive_apps_enabled",
        }
    ),
    "interaction_jank_monitor": frozenset({"enabled"}),
}
MEMORY_OOM_KEYS = (
    "max_cached_processes",
    "use_oom_re_ranking",
    "proactive_kills_enabled",
    "low_swap_threshold_percent",
    "bg_current_drain_auto_restrict_abusive_apps_enabled",
)
BACKGROUND_SCAN_KEYS = (
    "wifi_scan_always_enabled",
    "ble_scan_always_enabled",
)
SYSTEM_TRACING_KEYS = frozenset(
    {
        "activity_starts_logging_enabled",
        "binder_calls_stats",
        "jank_monitor_enabled",
        "looper_stats",
    }
)

ConfirmCallback = Callable[[dict[str, Any]], bool]


@dataclass(frozen=True)
class Action:
    action_id: str
    title: str
    precondition: Callable[[DeviceContext], tuple[bool, str]]
    read_current: Callable[[Any, str | None], Any]
    apply: Callable[[Any, Any, str | None], None]
    restore: Callable[[Any, Any, str | None], None]
    verify: Callable[[Any, Any, str | None], bool]
    setting: str
    operation: str
    restore_kind: str
    warning: str


def _checked_shell(adb: Any, *args: str, timeout: int = 15) -> Any:
    """Keep action execution inside the tiny, hard-coded command allowlist."""
    if not args:
        raise ValueError("Action attempted a command outside the allowlist.")
    if any(str(arg).strip().lower() in FORBIDDEN_COMMANDS for arg in args):
        raise ValueError("Action attempted a forbidden command.")
    root = args[0]
    if root == "settings":
        pass
    elif root == "cmd" and len(args) >= 3 and args[1] == "appops" and args[2] in {"get", "set"}:
        pass
    elif (
        root == "cmd"
        and len(args) >= 4
        and args[1] == "package"
        and args[2] == "compile"
    ):
        pass
    elif (
        root == "cmd"
        and len(args) == 3
        and args[1] == "looper_stats"
        and args[2] in {"enable", "disable", "reset"}
    ):
        pass
    elif (
        root == "cmd"
        and len(args) == 3
        and args[1] == "deviceidle"
        and args[2] == "whitelist"
    ):
        pass
    elif (
        root == "cmd"
        and len(args) == 4
        and args[1] == "deviceidle"
        and args[2] == "whitelist"
        and len(args[3]) > 1
        and args[3][0] in {"+", "-"}
        and PACKAGE_ID_RE.fullmatch(args[3][1:]) is not None
    ):
        pass
    elif (
        root == "cmd"
        and args[1:3] == ("display", "get-match-content-frame-rate-pref")
        and len(args) == 3
    ):
        pass
    elif (
        root == "cmd"
        and args[1:3] == ("display", "set-match-content-frame-rate-pref")
        and len(args) == 4
        and args[3] in {"0", "1", "2"}
    ):
        pass
    elif (
        root == "cmd"
        and len(args) == 4
        and args[1] == "power"
        and args[2] == "set-adaptive-power-saver-enabled"
        and args[3] in {"true", "false"}
    ):
        pass
    elif root == "am" and len(args) == 3 and args[1] == "get-standby-bucket":
        _validate_package(args[2])
    elif root == "am" and len(args) == 3 and args[1] == "force-stop":
        _validate_package(args[2])
    elif (
        root == "am"
        and len(args) == 4
        and args[1] == "set-standby-bucket"
        and args[3] in STANDBY_BUCKETS
    ):
        _validate_package(args[2])
    elif root == "device_config" and len(args) >= 4 and args[1] in {"get", "put", "delete"}:
        subcmd, namespace, key = args[1], args[2], args[3]
        allowed_keys = ALLOWED_DEVICE_CONFIG_KEYS.get(namespace)
        if not allowed_keys or key not in allowed_keys:
            raise ValueError("DeviceConfig namespace or key is outside the allowlist.")
        if subcmd == "put" and len(args) != 5:
            raise ValueError("DeviceConfig put requires namespace, key, and value.")
        if subcmd in {"get", "delete"} and len(args) != 4:
            raise ValueError("DeviceConfig get/delete accepts only namespace and key.")
    else:
        raise ValueError("Action attempted a command outside the allowlist.")
    result = adb.shell(*args, timeout=timeout)
    if result.returncode != 0:
        detail = result.stderr.strip() or f"ADB exited with status {result.returncode}"
        raise RuntimeError(detail)
    return result


def _read_animation_scales(adb: Any, _package: str | None) -> dict[str, str | None]:
    values: dict[str, str | None] = {}
    for key in ANIMATION_KEYS:
        output = _checked_shell(adb, "settings", "get", "global", key).stdout.strip()
        if not output:
            raise RuntimeError(f"ADB returned no value for animation setting {key}.")
        values[key] = None if output.lower() == "null" else output
    return values


def _write_animation_scales(
    adb: Any, value: dict[str, str | None] | str, _package: str | None
) -> None:
    if isinstance(value, str):
        for key in ANIMATION_KEYS:
            _checked_shell(adb, "settings", "put", "global", key, value)
        return
    for key in ANIMATION_KEYS:
        previous = value.get(key)
        if previous is None:
            _checked_shell(adb, "settings", "delete", "global", key)
        else:
            _checked_shell(adb, "settings", "put", "global", key, str(previous))


def _verify_animation_scales(
    adb: Any, expected: dict[str, str | None] | str, _package: str | None
) -> bool:
    actual = _read_animation_scales(adb, None)
    if isinstance(expected, str):
        return all(value == expected for value in actual.values())
    return actual == expected


def _read_appop(adb: Any, package: str | None) -> str:
    if package is None:
        raise ValueError("An explicitly selected app package is required.")
    output = _checked_shell(adb, "cmd", "appops", "get", package, APP_OP).stdout
    match = re.search(rf"(?:^|\s){re.escape(APP_OP)}:\s*([A-Za-z_]+)", output)
    if not match:
        match = re.search(r"(?:^|\s)Default\s+mode:\s*([A-Za-z_]+)", output, re.IGNORECASE)
    if not match:
        if "No operations" in output:
            return "default"
        raise RuntimeError("ADB did not report an exact current app-op mode.")
    mode = match.group(1).lower()
    if mode not in APP_OP_MODES:
        raise RuntimeError(f"Unsupported current app-op mode: {mode}")
    return mode


def _write_appop(adb: Any, mode: str, package: str | None) -> None:
    if package is None or mode not in APP_OP_MODES:
        raise ValueError("Invalid app-op restore data.")
    _checked_shell(adb, "cmd", "appops", "set", package, APP_OP, mode)


def _verify_appop(adb: Any, expected: str, package: str | None) -> bool:
    return _read_appop(adb, package) == expected


def _read_appop_named(adb: Any, package: str, op: str) -> str | None:
    try:
        output = _checked_shell(adb, "cmd", "appops", "get", package, op).stdout
    except Exception:
        return None
    match = re.search(rf"(?:^|\s){re.escape(op)}:\s*([A-Za-z_]+)", output)
    if not match:
        match = re.search(r"(?:^|\s)Default\s+mode:\s*([A-Za-z_]+)", output, re.IGNORECASE)
    if not match:
        return "default" if "No operations" in output else None
    mode = match.group(1).lower()
    return mode if mode in APP_OP_MODES else None


def _read_standby_bucket(adb: Any, package: str) -> str | None:
    try:
        out = _checked_shell(adb, "am", "get-standby-bucket", package).stdout.strip()
    except Exception:
        return None
    return out if out.isdigit() else None


def _read_background_restriction(adb: Any, package: str | None) -> dict[str, str | None]:
    if package is None:
        raise ValueError("An explicitly selected app package is required.")
    return {
        "run_any": _read_appop(adb, package),
        "run_in": _read_appop_named(adb, package, "RUN_IN_BACKGROUND"),
        "bucket": _read_standby_bucket(adb, package),
    }


def _write_background_restriction(
    adb: Any, value: dict[str, str | None] | str, package: str | None
) -> None:
    if package is None:
        raise ValueError("An explicitly selected app package is required.")
    if isinstance(value, str):
        if value not in APP_OP_MODES:
            raise ValueError("Invalid app-op mode.")
        _checked_shell(adb, "cmd", "appops", "set", package, APP_OP, value)
        try:
            _checked_shell(adb, "cmd", "appops", "set", package, "RUN_IN_BACKGROUND", value)
        except Exception:
            pass
        if value == "ignore":
            try:
                _checked_shell(adb, "am", "set-standby-bucket", package, "restricted")
            except Exception:
                pass
        return
    run_any = value.get("run_any")
    if run_any not in APP_OP_MODES:
        raise ValueError("Invalid app-op restore data.")
    _checked_shell(adb, "cmd", "appops", "set", package, APP_OP, run_any)
    run_in = value.get("run_in")
    if run_in in APP_OP_MODES:
        try:
            _checked_shell(adb, "cmd", "appops", "set", package, "RUN_IN_BACKGROUND", run_in)
        except Exception:
            pass
    bucket_name = STANDBY_CODE_TO_NAME.get(str(value.get("bucket") or ""))
    if bucket_name in STANDBY_BUCKETS:
        try:
            _checked_shell(adb, "am", "set-standby-bucket", package, bucket_name)
        except Exception:
            pass


def _verify_background_restriction(
    adb: Any, expected: dict[str, str | None] | str, package: str | None
) -> bool:
    if isinstance(expected, str):
        return _read_appop(adb, package) == expected
    return _read_appop(adb, package) == expected.get("run_any")


def _read_single_setting(adb: Any, namespace: str, key: str) -> str | None:
    output = _checked_shell(adb, "settings", "get", namespace, key).stdout.strip()
    if not output:
        raise RuntimeError(f"ADB returned no value for {namespace}.{key}.")
    return None if output.lower() == "null" else output


def _write_single_setting(adb: Any, namespace: str, key: str, value: str | None) -> None:
    if value is None:
        _checked_shell(adb, "settings", "delete", namespace, key)
    else:
        _checked_shell(adb, "settings", "put", namespace, key, str(value))


def _read_blur(adb: Any, _package: str | None) -> str | None:
    return _read_single_setting(adb, "global", "disable_window_blurs")


def _write_blur(adb: Any, value: str | None, _package: str | None) -> None:
    _write_single_setting(adb, "global", "disable_window_blurs", value)


def _verify_blur(adb: Any, expected: str | None, _package: str | None) -> bool:
    return _read_blur(adb, None) == expected


def _read_wallpaper_anim(adb: Any, _package: str | None) -> str | None:
    return _read_single_setting(adb, "global", "wallpaper_animation_supported")


def _write_wallpaper_anim(adb: Any, value: str | None, _package: str | None) -> None:
    _write_single_setting(adb, "global", "wallpaper_animation_supported", value)


def _verify_wallpaper_anim(adb: Any, expected: str | None, _package: str | None) -> bool:
    return _read_wallpaper_anim(adb, None) == expected


def _read_cached_apps_freezer(adb: Any, _package: str | None) -> str | None:
    return _read_single_setting(adb, "global", "cached_apps_freezer")


def _write_cached_apps_freezer(adb: Any, value: str | None, _package: str | None) -> None:
    _write_single_setting(adb, "global", "cached_apps_freezer", value)


def _verify_cached_apps_freezer(adb: Any, expected: str | None, _package: str | None) -> bool:
    return _read_cached_apps_freezer(adb, None) == expected


def _read_match_content_fps(adb: Any) -> str | None:
    try:
        out = _checked_shell(
            adb, "cmd", "display", "get-match-content-frame-rate-pref"
        ).stdout.strip()
    except Exception:
        return None
    match = re.search(r"(\d+)\s*$", out)
    return match.group(1) if match else None


def _read_miui_refresh(adb: Any, _package: str | None) -> dict[str, str | None]:
    return {
        "miui_refresh_rate": _read_single_setting(adb, "secure", "miui_refresh_rate"),
        "min_refresh_rate": _read_single_setting(adb, "system", "min_refresh_rate"),
        "peak_refresh_rate": _read_single_setting(adb, "system", "peak_refresh_rate"),
        "user_refresh_rate": _read_single_setting(adb, "system", "user_refresh_rate"),
        "match_content_frame_rate": _read_match_content_fps(adb),
    }


def _write_miui_refresh(
    adb: Any, value: dict[str, str | None] | str | None, _package: str | None
) -> None:
    if not isinstance(value, dict):
        _write_single_setting(adb, "secure", "miui_refresh_rate", value)
        if isinstance(value, str):
            _write_single_setting(adb, "system", "min_refresh_rate", value)
            _write_single_setting(adb, "system", "peak_refresh_rate", value)
            _write_single_setting(adb, "system", "user_refresh_rate", value)
            if value.isdigit() and int(value) > 60:
                try:
                    _checked_shell(
                        adb, "cmd", "display", "set-match-content-frame-rate-pref", "0"
                    )
                except Exception:
                    pass
        return
    _write_single_setting(adb, "secure", "miui_refresh_rate", value.get("miui_refresh_rate"))
    for key in ("min_refresh_rate", "peak_refresh_rate", "user_refresh_rate"):
        _write_single_setting(adb, "system", key, value.get(key))
    match_pref = value.get("match_content_frame_rate")
    if match_pref in {"0", "1", "2"}:
        try:
            _checked_shell(
                adb, "cmd", "display", "set-match-content-frame-rate-pref", match_pref
            )
        except Exception:
            pass


def _verify_miui_refresh(
    adb: Any, expected: dict[str, str | None] | str | None, _package: str | None
) -> bool:
    actual = _read_miui_refresh(adb, None)
    if not isinstance(expected, dict):
        base_ok = (
            actual["miui_refresh_rate"] == expected
            and actual["min_refresh_rate"] == expected
            and actual["peak_refresh_rate"] == expected
            and actual["user_refresh_rate"] == expected
        )
        if not base_ok:
            return False
        if (
            isinstance(expected, str)
            and expected.isdigit()
            and int(expected) > 60
            and actual["match_content_frame_rate"] is not None
        ):
            return actual["match_content_frame_rate"] == "0"
        return True
    base_ok = (
        actual["miui_refresh_rate"] == expected.get("miui_refresh_rate")
        and actual["min_refresh_rate"] == expected.get("min_refresh_rate")
        and actual["peak_refresh_rate"] == expected.get("peak_refresh_rate")
        and actual["user_refresh_rate"] == expected.get("user_refresh_rate")
    )
    if not base_ok:
        return False
    expected_match = expected.get("match_content_frame_rate")
    if expected_match in {"0", "1", "2"} and actual["match_content_frame_rate"] is not None:
        return actual["match_content_frame_rate"] == expected_match
    return True


def _read_display_refresh(adb: Any, _package: str | None) -> dict[str, str | None]:
    return {
        "min_refresh_rate": _read_single_setting(adb, "system", "min_refresh_rate"),
        "peak_refresh_rate": _read_single_setting(adb, "system", "peak_refresh_rate"),
        "match_content_frame_rate": _read_match_content_fps(adb),
    }


def _write_display_refresh(
    adb: Any, value: dict[str, str | None] | str, _package: str | None
) -> None:
    if isinstance(value, str):
        _write_single_setting(adb, "system", "min_refresh_rate", value)
        _write_single_setting(adb, "system", "peak_refresh_rate", value)
        if value.isdigit() and int(value) > 60:
            try:
                _checked_shell(
                    adb, "cmd", "display", "set-match-content-frame-rate-pref", "0"
                )
            except Exception:
                pass
        return
    for key in ("min_refresh_rate", "peak_refresh_rate"):
        _write_single_setting(adb, "system", key, value.get(key))
    match_pref = value.get("match_content_frame_rate")
    if match_pref in {"0", "1", "2"}:
        try:
            _checked_shell(
                adb, "cmd", "display", "set-match-content-frame-rate-pref", match_pref
            )
        except Exception:
            pass


def _verify_display_refresh(
    adb: Any, expected: dict[str, str | None] | str, _package: str | None
) -> bool:
    actual = _read_display_refresh(adb, None)
    if isinstance(expected, str):
        base_ok = actual["min_refresh_rate"] == expected and actual["peak_refresh_rate"] == expected
        if not base_ok:
            return False
        if (
            expected.isdigit()
            and int(expected) > 60
            and actual["match_content_frame_rate"] is not None
        ):
            return actual["match_content_frame_rate"] == "0"
        return True
    base_ok = (
        actual["min_refresh_rate"] == expected.get("min_refresh_rate")
        and actual["peak_refresh_rate"] == expected.get("peak_refresh_rate")
    )
    if not base_ok:
        return False
    expected_match = expected.get("match_content_frame_rate")
    if expected_match in {"0", "1", "2"} and actual["match_content_frame_rate"] is not None:
        return actual["match_content_frame_rate"] == expected_match
    return True


def _read_speed_mode(adb: Any, _package: str | None) -> dict[str, str | None]:
    return {
        "speed_mode": _read_single_setting(adb, "system", "speed_mode"),
        "speed_mode_enable": _read_single_setting(adb, "secure", "speed_mode_enable"),
    }


def _write_speed_mode(
    adb: Any, value: dict[str, str | None] | str, _package: str | None
) -> None:
    if isinstance(value, str):
        _write_single_setting(adb, "system", "speed_mode", value)
        _write_single_setting(adb, "secure", "speed_mode_enable", value)
        return
    _write_single_setting(adb, "system", "speed_mode", value.get("speed_mode"))
    _write_single_setting(adb, "secure", "speed_mode_enable", value.get("speed_mode_enable"))


def _verify_speed_mode(
    adb: Any, expected: dict[str, str | None] | str, _package: str | None
) -> bool:
    actual = _read_speed_mode(adb, None)
    if isinstance(expected, str):
        return actual["speed_mode"] == expected and actual["speed_mode_enable"] == expected
    return actual == expected


def _read_dexopt_status(adb: Any, package: str | None) -> str:
    if package is None:
        raise ValueError("An explicitly selected app package is required.")
    result = adb.shell("dumpsys", "package", package, timeout=30)
    if result.returncode != 0:
        raise RuntimeError("Could not inspect package compilation state.")
    match = re.search(r"\[status=([^\]]+)\]", result.stdout)
    return match.group(1) if match else "unknown"


def _apply_art_compile(adb: Any, mode: str, package: str | None) -> None:
    if package is None:
        raise ValueError("An explicitly selected app package is required.")
    if mode == "reset":
        _checked_shell(
            adb, "cmd", "package", "compile", "--reset", package, timeout=ART_COMPILE_TIMEOUT
        )
        return
    if mode not in ALLOWED_COMPILE_MODES:
        raise ValueError("Compile mode must be 'speed-profile' or 'speed'.")
    _checked_shell(
        adb, "cmd", "package", "compile", "-m", mode, "-f", package, timeout=ART_COMPILE_TIMEOUT
    )
    try:
        _checked_shell(
            adb,
            "cmd",
            "package",
            "compile",
            "-m",
            mode,
            "--secondary-dex",
            "-f",
            package,
            timeout=ART_COMPILE_TIMEOUT,
        )
    except Exception:
        pass


def _restore_art_compile(adb: Any, previous: Any, package: str | None) -> None:
    if package is None:
        raise ValueError("An explicitly selected app package is required.")
    if previous in ALLOWED_COMPILE_MODES:
        _checked_shell(
            adb,
            "cmd",
            "package",
            "compile",
            "-m",
            str(previous),
            "-f",
            package,
            timeout=ART_COMPILE_TIMEOUT,
        )
        return
    _checked_shell(
        adb, "cmd", "package", "compile", "--reset", package, timeout=ART_COMPILE_TIMEOUT
    )


def _verify_art_compile(adb: Any, expected: Any, package: str | None) -> bool:
    status = _read_dexopt_status(adb, package)
    if expected == "speed":
        return status == "speed"
    if expected in ALLOWED_COMPILE_MODES:
        return status.startswith("speed")
    return True


def _read_device_config(adb: Any, namespace: str, key: str) -> str | None:
    output = _checked_shell(adb, "device_config", "get", namespace, key).stdout.strip()
    if not output:
        raise RuntimeError(f"ADB returned no value for device_config {namespace}/{key}.")
    return None if output.lower() == "null" else output


def _write_device_config(adb: Any, namespace: str, key: str, value: str | None) -> None:
    if value is None:
        _checked_shell(adb, "device_config", "delete", namespace, key)
    else:
        _checked_shell(adb, "device_config", "put", namespace, key, str(value))


def _read_memory_oom_config(adb: Any, _package: str | None) -> dict[str, str | None]:
    return {
        key: _read_device_config(adb, "activity_manager", key)
        for key in MEMORY_OOM_KEYS
    }


def _write_memory_oom_config(
    adb: Any, value: dict[str, str | None], _package: str | None
) -> None:
    for key, val in value.items():
        if key not in ALLOWED_DEVICE_CONFIG_KEYS["activity_manager"]:
            raise ValueError(f"Unsupported activity_manager key: {key}")
        _write_device_config(adb, "activity_manager", key, val)


def _verify_memory_oom_config(
    adb: Any, expected: dict[str, str | None], _package: str | None
) -> bool:
    actual = _read_memory_oom_config(adb, None)
    return all(actual.get(key) == val for key, val in expected.items())


def _read_system_tracing(adb: Any, _package: str | None) -> dict[str, str | None]:
    return {
        "activity_starts_logging_enabled": _read_single_setting(
            adb, "global", "activity_starts_logging_enabled"
        ),
        "binder_calls_stats": _read_single_setting(adb, "global", "binder_calls_stats"),
        "jank_monitor_enabled": _read_device_config(
            adb, "interaction_jank_monitor", "enabled"
        ),
        "looper_stats": "enabled",
    }


def _write_system_tracing(
    adb: Any, value: dict[str, str | None], _package: str | None
) -> None:
    _write_single_setting(
        adb, "global", "activity_starts_logging_enabled", value.get("activity_starts_logging_enabled")
    )
    _write_single_setting(adb, "global", "binder_calls_stats", value.get("binder_calls_stats"))
    _write_device_config(
        adb, "interaction_jank_monitor", "enabled", value.get("jank_monitor_enabled")
    )
    if value.get("looper_stats") == "disabled":
        _checked_shell(adb, "cmd", "looper_stats", "disable")
        _checked_shell(adb, "cmd", "looper_stats", "reset")
        try:
            _checked_shell(
                adb, "cmd", "power", "set-adaptive-power-saver-enabled", "false"
            )
        except Exception:
            pass
    else:
        _checked_shell(adb, "cmd", "looper_stats", "enable")
        try:
            _checked_shell(
                adb, "cmd", "power", "set-adaptive-power-saver-enabled", "true"
            )
        except Exception:
            pass


def _verify_system_tracing(
    adb: Any, expected: dict[str, str | None], _package: str | None
) -> bool:
    actual = _read_system_tracing(adb, None)
    return (
        actual["activity_starts_logging_enabled"] == expected.get("activity_starts_logging_enabled")
        and actual["binder_calls_stats"] == expected.get("binder_calls_stats")
        and actual["jank_monitor_enabled"] == expected.get("jank_monitor_enabled")
    )


def _read_background_scans(adb: Any, _package: str | None) -> dict[str, str | None]:
    return {
        key: _read_single_setting(adb, "global", key)
        for key in BACKGROUND_SCAN_KEYS
    }


def _write_background_scans(
    adb: Any, value: dict[str, str | None], _package: str | None
) -> None:
    for key in BACKGROUND_SCAN_KEYS:
        _write_single_setting(adb, "global", key, value.get(key))


def _verify_background_scans(
    adb: Any, expected: dict[str, str | None], _package: str | None
) -> bool:
    return _read_background_scans(adb, None) == expected


def _read_whitelist_set(adb: Any) -> set[str]:
    out = _checked_shell(adb, "cmd", "deviceidle", "whitelist").stdout
    whitelisted: set[str] = set()
    for line in out.splitlines():
        parts = [part.strip() for part in line.split(",")]
        for part in parts:
            if PACKAGE_ID_RE.fullmatch(part) is not None:
                whitelisted.add(part)
    return whitelisted


def _read_call_path_for(adb: Any, packages: tuple[str, ...]) -> dict[str, Any]:
    whitelisted = _read_whitelist_set(adb)
    buckets = {pkg: _read_standby_bucket(adb, pkg) for pkg in packages}
    return {
        "packages": list(packages),
        "already_whitelisted": sorted(pkg for pkg in packages if pkg in whitelisted),
        "buckets": buckets,
    }


def _read_call_path_protection(adb: Any, _package: str | None) -> dict[str, Any]:
    return _read_call_path_for(adb, ("com.google.android.dialer", "com.android.phone"))


def _write_call_path_protection(
    adb: Any, value: dict[str, Any], _package: str | None
) -> None:
    packages = [str(p) for p in value.get("packages", ())]
    if value.get("action") == "protect":
        for pkg in packages:
            _validate_package(pkg)
            _checked_shell(adb, "cmd", "deviceidle", "whitelist", f"+{pkg}")
            cur_bucket = _read_standby_bucket(adb, pkg)
            if cur_bucket is not None and cur_bucket.isdigit() and int(cur_bucket) > 10:
                try:
                    _checked_shell(adb, "am", "set-standby-bucket", pkg, "active")
                except Exception:
                    pass
        return
    already = set(value.get("already_whitelisted", ()))
    buckets = value.get("buckets") or {}
    for pkg in packages:
        _validate_package(pkg)
        if pkg not in already:
            _checked_shell(adb, "cmd", "deviceidle", "whitelist", f"-{pkg}")
        prior_bucket = STANDBY_CODE_TO_NAME.get(str(buckets.get(pkg) or ""))
        if prior_bucket in STANDBY_BUCKETS:
            try:
                _checked_shell(adb, "am", "set-standby-bucket", pkg, prior_bucket)
            except Exception:
                pass


def _verify_call_path_protection(
    adb: Any, expected: dict[str, Any], _package: str | None
) -> bool:
    whitelisted = _read_whitelist_set(adb)
    packages = [str(p) for p in expected.get("packages", ())]
    if expected.get("action") == "protect":
        return all(pkg in whitelisted for pkg in packages)
    already = set(expected.get("already_whitelisted", ()))
    return all((pkg in whitelisted) == (pkg in already) for pkg in packages)


def _read_rt_scheduler(adb: Any, _package: str | None) -> str | None:
    return _read_single_setting(adb, "system", "rt_pkg_white_list")


def _write_rt_scheduler(adb: Any, value: str | None, _package: str | None) -> None:
    _write_single_setting(adb, "system", "rt_pkg_white_list", value)


def _verify_rt_scheduler(adb: Any, expected: str | None, _package: str | None) -> bool:
    return _read_rt_scheduler(adb, None) == expected


def _read_hyperos_privacy(adb: Any, _package: str | None) -> dict[str, str | None]:
    state: dict[str, str | None] = {}
    for name, namespace, key in HYPEROS_PRIVACY_KEYS:
        val = _read_single_setting(adb, namespace, key)
        if val is not None:
            state[name] = val
    return state


def _write_hyperos_privacy(
    adb: Any, value: dict[str, str | None], _package: str | None
) -> None:
    key_map = {name: (ns, key) for name, ns, key in HYPEROS_PRIVACY_KEYS}
    for name, val in value.items():
        if name not in key_map:
            raise ValueError(f"Unsupported HyperOS privacy key: {name}")
        ns, key = key_map[name]
        _write_single_setting(adb, ns, key, val)


def _verify_hyperos_privacy(
    adb: Any, expected: dict[str, str | None], _package: str | None
) -> bool:
    actual = _read_hyperos_privacy(adb, None)
    return all(actual.get(k) == v for k, v in expected.items())


def _animation_precondition(context: DeviceContext) -> tuple[bool, str]:
    if context.capabilities.get("animation_scales") is not True:
        return False, "Animation scales have not been verified as supported."
    return True, "All three global animation scale keys are readable."


def _appop_precondition(context: DeviceContext) -> tuple[bool, str]:
    if context.capabilities.get("run_any_in_background") is not True:
        return False, "The per-app background app-op has not been verified as supported."
    return True, "The background app-op is available."


def _blur_precondition(context: DeviceContext) -> tuple[bool, str]:
    if context.capabilities.get("disable_window_blurs") is not True:
        return False, "Window blur setting is not readable on this device."
    return True, "Window blur setting is readable."


def _wallpaper_precondition(context: DeviceContext) -> tuple[bool, str]:
    if context.capabilities.get("wallpaper_animation") is not True:
        return False, "Wallpaper animation setting is not readable on this device."
    return True, "Wallpaper animation setting is readable."


def _miui_refresh_precondition(context: DeviceContext) -> tuple[bool, str]:
    if context.capabilities.get("miui_refresh_rate") is not True:
        return False, "HyperOS refresh rate setting (miui_refresh_rate) is not present."
    return True, "HyperOS refresh rate setting is readable."


def _display_refresh_precondition(context: DeviceContext) -> tuple[bool, str]:
    if context.capabilities.get("standard_refresh_rate") is not True:
        return False, "Multiple refresh rates were not detected on this display."
    return True, "Multiple display refresh rates are supported."


def _speed_mode_precondition(context: DeviceContext) -> tuple[bool, str]:
    if context.capabilities.get("hyperos_speed_mode") is not True:
        return False, "HyperOS speed_mode setting is not present on this device."
    return True, "HyperOS speed_mode setting is readable."


def _art_compile_precondition(context: DeviceContext) -> tuple[bool, str]:
    if context.capabilities.get("art_compile") is not True:
        return False, "Package compilation (cmd package compile) is unavailable."
    return True, "ART package compilation is available."


def _memory_oom_precondition(context: DeviceContext) -> tuple[bool, str]:
    if context.capabilities.get("memory_oom_tuning") is not True:
        return False, "ActivityManager DeviceConfig tuning is unavailable on this device."
    return True, "ActivityManager DeviceConfig flags are readable."


def _system_tracing_precondition(context: DeviceContext) -> tuple[bool, str]:
    if context.capabilities.get("system_tracing_off") is not True:
        return False, "System-server profiling/tracing controls are unavailable on this device."
    return True, "System-server profiling/tracing controls are readable."


def _background_scans_precondition(context: DeviceContext) -> tuple[bool, str]:
    if context.capabilities.get("background_scans_off") is not True:
        return False, "Always-on Wi-Fi/BLE scan settings are unavailable on this device."
    return True, "Always-on Wi-Fi/BLE scan settings are readable."


def _call_path_precondition(context: DeviceContext) -> tuple[bool, str]:
    if context.capabilities.get("call_path_protection") is not True:
        return False, "Doze battery whitelist or call-path apps were not detected."
    return True, "Call-path battery whitelist is available."


def _rt_scheduler_precondition(context: DeviceContext) -> tuple[bool, str]:
    if context.capabilities.get("hyperos_rt_scheduler") is not True:
        return False, "HyperOS rt_pkg_white_list is not present on this device."
    return True, "HyperOS real-time scheduler whitelist is readable."


def _privacy_trim_precondition(context: DeviceContext) -> tuple[bool, str]:
    if context.capabilities.get("hyperos_privacy_trim") is not True:
        return False, "HyperOS ad/log telemetry settings are not present on this device."
    return True, "HyperOS ad/log settings are readable."


def _cached_apps_freezer_precondition(context: DeviceContext) -> tuple[bool, str]:
    blocked_reason = context.capabilities.get("cached_apps_freezer_blocked_reason")
    if isinstance(blocked_reason, str) and blocked_reason:
        return False, blocked_reason
    if context.capabilities.get("cached_apps_freezer") is not True:
        return False, "Android cached_apps_freezer setting is unavailable on this device."
    return True, "Android cached_apps_freezer setting is readable."


def _read_ad_bloat_for(adb: Any, packages: tuple[str, ...]) -> dict[str, Any]:
    run_any: dict[str, str] = {}
    run_in: dict[str, str] = {}
    buckets: dict[str, str] = {}
    for pkg in packages:
        run_any[pkg] = _read_appop(adb, pkg)
        ri = _read_appop_named(adb, pkg, "RUN_IN_BACKGROUND")
        if ri is not None:
            run_in[pkg] = ri
        bucket = _read_standby_bucket(adb, pkg)
        if bucket is not None:
            buckets[pkg] = bucket
    return {
        "packages": list(packages),
        "run_any": run_any,
        "run_in": run_in,
        "buckets": buckets,
    }


def _read_ad_bloat_containment(adb: Any, _package: str | None) -> dict[str, Any]:
    return _read_ad_bloat_for(adb, ("com.miui.msa.global", "com.miui.analytics"))


def _write_ad_bloat_containment(
    adb: Any, value: dict[str, Any], _package: str | None
) -> None:
    packages = [str(p) for p in value.get("packages", ())]
    if value.get("action") == "contain":
        for pkg in packages:
            _validate_package(pkg)
            _checked_shell(adb, "cmd", "appops", "set", pkg, APP_OP, "ignore")
            try:
                _checked_shell(adb, "cmd", "appops", "set", pkg, "RUN_IN_BACKGROUND", "ignore")
            except Exception:
                pass
            cur_bucket = _read_standby_bucket(adb, pkg)
            if cur_bucket is not None and cur_bucket.isdigit() and int(cur_bucket) > 5:
                try:
                    _checked_shell(adb, "am", "set-standby-bucket", pkg, "restricted")
                except Exception:
                    pass
            try:
                _checked_shell(adb, "am", "force-stop", pkg)
            except Exception:
                pass
        return

    run_any = value.get("run_any") or {}
    run_in = value.get("run_in") or {}
    buckets = value.get("buckets") or {}
    for pkg in packages:
        _validate_package(pkg)
        prior_any = run_any.get(pkg)
        if prior_any in APP_OP_MODES:
            _checked_shell(adb, "cmd", "appops", "set", pkg, APP_OP, prior_any)
        prior_in = run_in.get(pkg)
        if prior_in in APP_OP_MODES:
            try:
                _checked_shell(adb, "cmd", "appops", "set", pkg, "RUN_IN_BACKGROUND", prior_in)
            except Exception:
                pass
        prior_bucket = STANDBY_CODE_TO_NAME.get(str(buckets.get(pkg) or ""))
        if prior_bucket in STANDBY_BUCKETS:
            try:
                _checked_shell(adb, "am", "set-standby-bucket", pkg, prior_bucket)
            except Exception:
                pass


def _verify_ad_bloat_containment(
    adb: Any, expected: dict[str, Any], _package: str | None
) -> bool:
    packages = [str(p) for p in expected.get("packages", ())]
    if not packages:
        return False
    if expected.get("action") == "contain":
        return all(_read_appop(adb, pkg) == "ignore" for pkg in packages)
    run_any = expected.get("run_any") or {}
    return all(
        _read_appop(adb, pkg) == run_any.get(pkg)
        for pkg in packages
        if run_any.get(pkg) in APP_OP_MODES
    )


def _ad_bloat_precondition(context: DeviceContext) -> tuple[bool, str]:
    pkgs = context.capabilities.get("ad_bloat_packages")
    if context.capabilities.get("ad_bloat_containment") is not True or not pkgs:
        return False, "No background ad/telemetry bloat daemons or appops control available."
    return True, "Ad/telemetry bloat containment is available."


ACTION_REGISTRY: dict[str, Action] = {
    "animation_scale": Action(
        action_id="animation_scale",
        title="Reduce animation scale",
        precondition=_animation_precondition,
        read_current=_read_animation_scales,
        apply=_write_animation_scales,
        restore=_write_animation_scales,
        verify=_verify_animation_scales,
        setting="window_animation_scale,transition_animation_scale,animator_duration_scale",
        operation="set",
        restore_kind="animation_scales",
        warning=(
            "This changes visual animation speed, not measured processing speed. "
            "0× removes motion and may feel abrupt."
        ),
    ),
    "disable_window_blurs": Action(
        action_id="disable_window_blurs",
        title="Disable window blurs",
        precondition=_blur_precondition,
        read_current=_read_blur,
        apply=_write_blur,
        restore=_write_blur,
        verify=_verify_blur,
        setting="disable_window_blurs",
        operation="set",
        restore_kind="single_setting",
        warning="Reduces GPU fill-rate load in drawers and overlays; UI backgrounds become solid.",
    ),
    "wallpaper_animation": Action(
        action_id="wallpaper_animation",
        title="Disable wallpaper zoom animation",
        precondition=_wallpaper_precondition,
        read_current=_read_wallpaper_anim,
        apply=_write_wallpaper_anim,
        restore=_write_wallpaper_anim,
        verify=_verify_wallpaper_anim,
        setting="wallpaper_animation_supported",
        operation="set",
        restore_kind="single_setting",
        warning="Stops home/unlock wallpaper zoom transitions to save GPU work.",
    ),
    "miui_refresh_rate": Action(
        action_id="miui_refresh_rate",
        title="Set HyperOS display refresh rate",
        precondition=_miui_refresh_precondition,
        read_current=_read_miui_refresh,
        apply=_write_miui_refresh,
        restore=_write_miui_refresh,
        verify=_verify_miui_refresh,
        setting="miui_refresh_rate",
        operation="set",
        restore_kind="single_setting",
        warning="Higher refresh rates (90/120/144 Hz) feel smoother but use slightly more battery.",
    ),
    "display_refresh_rate": Action(
        action_id="display_refresh_rate",
        title="Set Android display refresh rate",
        precondition=_display_refresh_precondition,
        read_current=_read_display_refresh,
        apply=_write_display_refresh,
        restore=_write_display_refresh,
        verify=_verify_display_refresh,
        setting="min_refresh_rate,peak_refresh_rate",
        operation="set",
        restore_kind="refresh_pair",
        warning="Higher refresh rates feel smoother during scrolling but use slightly more battery.",
    ),
    "hyperos_speed_mode": Action(
        action_id="hyperos_speed_mode",
        title="Enable HyperOS Speed Mode",
        precondition=_speed_mode_precondition,
        read_current=_read_speed_mode,
        apply=_write_speed_mode,
        restore=_write_speed_mode,
        verify=_verify_speed_mode,
        setting="speed_mode,speed_mode_enable",
        operation="set",
        restore_kind="speed_mode_pair",
        warning="Requests higher responsiveness scheduling from HyperOS; slightly higher power draw under load.",
    ),
    "background_restriction": Action(
        action_id="background_restriction",
        title="Restrict background execution for this app",
        precondition=_appop_precondition,
        read_current=_read_background_restriction,
        apply=_write_background_restriction,
        restore=_write_background_restriction,
        verify=_verify_background_restriction,
        setting="RUN_ANY_IN_BACKGROUND,RUN_IN_BACKGROUND,standby_bucket",
        operation="set",
        restore_kind="appop_mode",
        warning=(
            "Notifications, sync, uploads, calls, and background audio may be delayed "
            "or stopped for this app."
        ),
    ),
    "art_compile": Action(
        action_id="art_compile",
        title="Compile app ahead-of-time (ART speed-profile)",
        precondition=_art_compile_precondition,
        read_current=_read_dexopt_status,
        apply=_apply_art_compile,
        restore=_restore_art_compile,
        verify=_verify_art_compile,
        setting="art_compile",
        operation="compile",
        restore_kind="art_compile",
        warning=(
            "Compiles hot methods for faster cold launch. Uses a small amount of storage "
            "and briefly warms the CPU during compilation."
        ),
    ),
    "memory_oom_tuning": Action(
        action_id="memory_oom_tuning",
        title="Tune ActivityManager OOM ranker & proactive swap cleanup",
        precondition=_memory_oom_precondition,
        read_current=_read_memory_oom_config,
        apply=_write_memory_oom_config,
        restore=_write_memory_oom_config,
        verify=_verify_memory_oom_config,
        setting="activity_manager (OOM ranker, proactive kills, low-swap threshold)",
        operation="set",
        restore_kind="activity_manager_config",
        warning=(
            "Re-ranks cached apps, trims stale empty processes when swap gets tight, "
            "and balances multitasking on low-RAM phones. Resets automatically on reboot."
        ),
    ),
    "system_tracing_off": Action(
        action_id="system_tracing_off",
        title="Disable system-server profiling & jank telemetry overhead",
        precondition=_system_tracing_precondition,
        read_current=_read_system_tracing,
        apply=_write_system_tracing,
        restore=_write_system_tracing,
        verify=_verify_system_tracing,
        setting="activity_starts_logging_enabled,binder_calls_stats,interaction_jank_monitor,looper_stats",
        operation="set",
        restore_kind="system_tracing",
        warning=(
            "Stops background Looper/Binder/Jank profiling inside system_server to cut "
            "CPU overhead. Looper & DeviceConfig flags reset on reboot."
        ),
    ),
    "background_scans_off": Action(
        action_id="background_scans_off",
        title="Disable always-on background Wi-Fi & Bluetooth scanning",
        precondition=_background_scans_precondition,
        read_current=_read_background_scans,
        apply=_write_background_scans,
        restore=_write_background_scans,
        verify=_verify_background_scans,
        setting="wifi_scan_always_enabled,ble_scan_always_enabled",
        operation="set",
        restore_kind="background_scans",
        warning=(
            "Stops background Wi-Fi/BLE radio scans when Wi-Fi/Bluetooth are turned off; "
            "normal Wi-Fi and Bluetooth still work whenever switched on. Persists across reboot."
        ),
    ),
    "call_path_protection": Action(
        action_id="call_path_protection",
        title="Protect Dialer & Phone call path from Doze throttling",
        precondition=_call_path_precondition,
        read_current=_read_call_path_protection,
        apply=_write_call_path_protection,
        restore=_write_call_path_protection,
        verify=_verify_call_path_protection,
        setting="deviceidle whitelist + active standby bucket",
        operation="set",
        restore_kind="call_path_protection",
        warning=(
            "Keeps your phone/dialer apps exempted from Doze idle delays so incoming "
            "calls are not held back. Persists across reboot."
        ),
    ),
    "hyperos_rt_scheduler": Action(
        action_id="hyperos_rt_scheduler",
        title="Prioritize core UI & daily apps in HyperOS RT scheduler",
        precondition=_rt_scheduler_precondition,
        read_current=_read_rt_scheduler,
        apply=_write_rt_scheduler,
        restore=_write_rt_scheduler,
        verify=_verify_rt_scheduler,
        setting="rt_pkg_white_list",
        operation="set",
        restore_kind="single_setting_system",
        warning=(
            "Adds discovered launcher, SystemUI, dialer, settings, and keyboard to "
            "HyperOS's real-time scheduler whitelist. Persists across reboot."
        ),
    ),
    "hyperos_privacy_trim": Action(
        action_id="hyperos_privacy_trim",
        title="Disable HyperOS personalized ads & background log uploads",
        precondition=_privacy_trim_precondition,
        read_current=_read_hyperos_privacy,
        apply=_write_hyperos_privacy,
        restore=_write_hyperos_privacy,
        verify=_verify_hyperos_privacy,
        setting="personalized_ad_enabled,lock_screen_magazine_status,upload_log_pref,upload_debug_log_pref,OFFLINE_FIND_SCAN,bluetooth_support_xiao_ai_scan",
        operation="set",
        restore_kind="hyperos_privacy",
        warning=(
            "Turns off Xiaomi personalized ad tracking, lockscreen magazine flag, offline/XiaoAi scans, and "
            "debug/usage log upload switches. Persists across reboot."
        ),
    ),
    "cached_apps_freezer": Action(
        action_id="cached_apps_freezer",
        title="Enable Android Cached Apps Freezer (reduce background swap churn)",
        precondition=_cached_apps_freezer_precondition,
        read_current=_read_cached_apps_freezer,
        apply=_write_cached_apps_freezer,
        restore=_write_cached_apps_freezer,
        verify=_verify_cached_apps_freezer,
        setting="cached_apps_freezer",
        operation="set",
        restore_kind="single_setting",
        warning=(
            "Freezes cached background processes instead of leaving them ticking in zRAM swap, cutting "
            "background CPU/swap churn while keeping instant resume. Persists across reboot."
        ),
    ),
    "ad_bloat_containment": Action(
        action_id="ad_bloat_containment",
        title="Contain background ad, telemetry & carousel bloat (zero uninstalls)",
        precondition=_ad_bloat_precondition,
        read_current=_read_ad_bloat_containment,
        apply=_write_ad_bloat_containment,
        restore=_write_ad_bloat_containment,
        verify=_verify_ad_bloat_containment,
        setting="appops ignore + restricted bucket + force-stop (ad/carousel/analytics daemons)",
        operation="set",
        restore_kind="ad_bloat_containment",
        warning=(
            "Zero apps uninstalled or data erased. Stops ad/telemetry/carousel background daemons "
            "(msa, analytics, daemon, fashiongallery, facebook services) from eating RAM. Note: if a "
            "lockscreen ad image is already cached, also set a static wallpaper or disable Wallpaper Carousel in Settings."
        ),
    ),
}


def _validate_package(package: str | None) -> str:
    if package is None or PACKAGE_ID_RE.fullmatch(package) is None:
        raise ValueError("Invalid Android package id.")
    return package


def _check_action_package(
    action_id: str, package: str | None, context: DeviceContext
) -> str | None:
    if action_id not in {"background_restriction", "art_compile"}:
        if package is not None:
            raise ValueError("This action does not accept a package.")
        return None
    package = _validate_package(package)
    launchable = context.capabilities.get("launchable_packages", ())
    if action_id == "background_restriction" and package not in launchable:
        raise ValueError("Choose an app explicitly from the verified launchable-app list.")
    return package


def _restore_data(action: Action, old_value: Any) -> dict[str, Any]:
    if action.restore_kind == "animation_scales":
        if not isinstance(old_value, dict) or set(old_value) != set(ANIMATION_KEYS):
            raise ValueError("Animation journal entry is missing its exact original values.")
        return {"kind": "animation_scales", "keys": list(ANIMATION_KEYS)}
    if action.restore_kind == "appop_mode":
        valid_legacy = isinstance(old_value, str) and old_value in APP_OP_MODES
        valid_bundle = isinstance(old_value, dict) and old_value.get("run_any") in APP_OP_MODES
        if not (valid_legacy or valid_bundle):
            raise ValueError("App-op journal entry is missing its exact original mode.")
        return {"kind": "appop_mode", "operation": APP_OP}
    if action.restore_kind == "single_setting":
        return {"kind": "single_setting", "setting": action.setting}
    if action.restore_kind == "single_setting_system":
        return {"kind": "single_setting_system", "setting": action.setting}
    if action.restore_kind == "refresh_pair":
        if not isinstance(old_value, dict) or not {"min_refresh_rate", "peak_refresh_rate"} <= set(old_value):
            raise ValueError("Refresh-rate journal entry is missing its original values.")
        return {"kind": "refresh_pair"}
    if action.restore_kind == "speed_mode_pair":
        if not isinstance(old_value, dict) or set(old_value) != {"speed_mode", "speed_mode_enable"}:
            raise ValueError("Speed-mode journal entry is missing its original values.")
        return {"kind": "speed_mode_pair"}
    if action.restore_kind == "art_compile":
        return {"kind": "art_compile"}
    if action.restore_kind == "activity_manager_config":
        if (
            not isinstance(old_value, dict)
            or not old_value
            or not set(old_value) <= ALLOWED_DEVICE_CONFIG_KEYS["activity_manager"]
        ):
            raise ValueError("ActivityManager journal entry is missing valid prior keys.")
        return {"kind": "activity_manager_config"}
    if action.restore_kind == "system_tracing":
        if not isinstance(old_value, dict) or set(old_value) != SYSTEM_TRACING_KEYS:
            raise ValueError("System tracing journal entry is missing its original values.")
        return {"kind": "system_tracing"}
    if action.restore_kind == "background_scans":
        if not isinstance(old_value, dict) or set(old_value) != set(BACKGROUND_SCAN_KEYS):
            raise ValueError("Background scans journal entry is missing its original values.")
        return {"kind": "background_scans"}
    if action.restore_kind == "call_path_protection":
        if not isinstance(old_value, dict) or "packages" not in old_value:
            raise ValueError("Call-path journal entry is missing protected package list.")
        return {"kind": "call_path_protection"}
    if action.restore_kind == "hyperos_privacy":
        if not isinstance(old_value, dict) or not old_value:
            raise ValueError("HyperOS privacy journal entry is missing prior values.")
        return {"kind": "hyperos_privacy"}
    if action.restore_kind == "ad_bloat_containment":
        if not isinstance(old_value, dict) or not old_value.get("packages"):
            raise ValueError("Ad-bloat journal entry is missing contained package list.")
        return {"kind": "ad_bloat_containment"}
    raise ValueError("Unknown restore operation.")


def _validate_refresh_rate_value(value: str | None, context: DeviceContext) -> str:
    if value is None or not value.isdigit():
        raise ValueError("Refresh rate must be a positive integer Hz value (e.g. '90' or '120').")
    hz = int(value)
    if not 30 <= hz <= 240:
        raise ValueError("Refresh rate must be between 30 and 240 Hz.")
    supported = context.capabilities.get("supported_refresh_rates")
    if isinstance(supported, (tuple, list)) and supported and hz not in supported:
        allowed = ", ".join(str(r) for r in supported)
        raise ValueError(f"Refresh rate {hz} Hz is not supported by this display ({allowed} Hz).")
    return value


def _is_settings_permission_error(error: Exception) -> bool:
    if not isinstance(error, AdbCommandError) or error.result.returncode != 255:
        return False
    args = tuple(str(arg) for arg in error.result.args)
    stderr = error.result.stderr or ""
    return ("settings" in args) or any(
        token in stderr
        for token in ("WRITE_SECURE_SETTINGS", "SecurityException", "Permission denial")
    )


def _prepare_action_payload(
    action_id: str,
    adb: Any,
    context: DeviceContext,
    value: str | None,
    package: str | None,
) -> tuple[Action, str | None, Any, Any, ActionResult | None]:
    """Validate inputs, inspect current state, and compute the exact requested payload."""
    try:
        action = ACTION_REGISTRY[action_id]
    except KeyError as error:
        raise ValueError("Action is not in the reversible allowlist.") from error

    package = _check_action_package(action_id, package, context)
    allowed, reason = action.precondition(context)
    if not allowed:
        return action, package, None, None, ActionResult(action_id, False, False, message=reason)

    if action_id == "animation_scale":
        if value not in {"0.5", "0.0"}:
            raise ValueError("Animation scale must be exactly '0.5' or '0.0'.")
        requested: Any = value
    elif action_id == "disable_window_blurs":
        if value not in {None, "1", "0"}:
            raise ValueError("Window blur setting must be '1' or '0'.")
        requested = value or "1"
    elif action_id == "wallpaper_animation":
        if value not in {None, "0", "1"}:
            raise ValueError("Wallpaper animation setting must be '0' or '1'.")
        requested = value or "0"
    elif action_id in {"miui_refresh_rate", "display_refresh_rate"}:
        requested = _validate_refresh_rate_value(value, context)
    elif action_id == "hyperos_speed_mode":
        if value not in {None, "1", "0"}:
            raise ValueError("Speed mode must be '1' or '0'.")
        requested = value or "1"
    elif action_id == "background_restriction":
        if value is not None:
            raise ValueError("Background restriction does not accept a custom value.")
        requested = "ignore"
    elif action_id == "art_compile":
        mode = value or "speed-profile"
        if mode not in ALLOWED_COMPILE_MODES:
            raise ValueError("ART compile mode must be 'speed-profile' or 'speed'.")
        requested = mode
    elif action_id == "memory_oom_tuning":
        if value is not None:
            raise ValueError("Memory/OOM tuning does not accept a custom value.")
        ram_gib = context.capabilities.get("total_ram_gib")
        low_ram = isinstance(ram_gib, (int, float)) and ram_gib <= 4.5
        oom_payload: dict[str, str] = {
            "use_oom_re_ranking": "true",
            "proactive_kills_enabled": "true",
            "bg_current_drain_auto_restrict_abusive_apps_enabled": "true",
        }
        if low_ram:
            oom_payload["max_cached_processes"] = "24"
            oom_payload["low_swap_threshold_percent"] = "0.25"
        requested = oom_payload
    elif action_id == "system_tracing_off":
        if value is not None:
            raise ValueError("System tracing toggle does not accept a custom value.")
        requested = {
            "activity_starts_logging_enabled": "0",
            "binder_calls_stats": "enabled=false",
            "jank_monitor_enabled": "false",
            "looper_stats": "disabled",
        }
    elif action_id == "background_scans_off":
        if value is not None:
            raise ValueError("Background scans toggle does not accept a custom value.")
        requested = {
            "wifi_scan_always_enabled": "0",
            "ble_scan_always_enabled": "0",
        }
    elif action_id == "call_path_protection":
        if value is not None:
            raise ValueError("Call-path protection does not accept a custom value.")
        call_pkgs = tuple(
            p
            for p in (
                context.capabilities.get("call_path_packages")
                or ("com.google.android.dialer", "com.android.phone")
            )
            if PACKAGE_ID_RE.fullmatch(str(p)) is not None
        )
        requested = {"packages": list(call_pkgs), "action": "protect"}
    elif action_id == "hyperos_rt_scheduler":
        if value is not None:
            raise ValueError("HyperOS RT scheduler does not accept a custom value.")
        requested = None  # Computed after reading current rt_pkg_white_list.
    elif action_id == "hyperos_privacy_trim":
        if value is not None:
            raise ValueError("HyperOS privacy trim does not accept a custom value.")
        requested = None  # Computed from readable keys below.
    elif action_id == "cached_apps_freezer":
        if value not in {None, "enabled", "disabled", "default"}:
            raise ValueError("Cached apps freezer must be 'enabled', 'disabled', or 'default'.")
        requested = value or "enabled"
    elif action_id == "ad_bloat_containment":
        if value is not None:
            raise ValueError("Ad-bloat containment does not accept a custom value.")
        bloat_pkgs = tuple(
            p
            for p in (context.capabilities.get("ad_bloat_packages") or ())
            if PACKAGE_ID_RE.fullmatch(str(p)) is not None
        )
        if not bloat_pkgs:
            return (
                action,
                package,
                None,
                None,
                ActionResult(action_id, False, False, message="No ad/bloat packages discovered."),
            )
        requested = {"packages": list(bloat_pkgs), "action": "contain"}
    else:
        raise ValueError("Action is not in the reversible allowlist.")

    if action_id == "call_path_protection":
        old_value = _read_call_path_for(adb, tuple(requested["packages"]))
    elif action_id == "ad_bloat_containment":
        old_value = _read_ad_bloat_for(adb, tuple(requested["packages"]))
    else:
        old_value = action.read_current(adb, package)

    if action_id == "hyperos_rt_scheduler":
        existing_items = [
            item.strip() for item in (old_value or "").split(",") if item.strip()
        ]
        for core_pkg in context.capabilities.get("core_packages") or ():
            if (
                PACKAGE_ID_RE.fullmatch(str(core_pkg))
                and core_pkg not in HEAVY_RUNTIME_PACKAGES
                and core_pkg not in existing_items
            ):
                existing_items.append(core_pkg)
        requested = ",".join(existing_items)
    elif action_id == "hyperos_privacy_trim":
        if not old_value:
            return (
                action,
                package,
                old_value,
                None,
                ActionResult(
                    action.action_id,
                    False,
                    False,
                    message="No readable HyperOS ad/telemetry keys were found.",
                ),
            )
        requested = {k: "0" for k in old_value}

    return action, package, old_value, requested, None


def is_action_already_applied(
    action_id: str,
    adb: Any,
    context: DeviceContext,
    *,
    value: str | None = None,
    package: str | None = None,
) -> bool:
    """Return True if the exact target state for ``action_id`` is already active (read-only)."""
    try:
        action, clean_pkg, _old_value, requested, early = _prepare_action_payload(
            action_id, adb, context, value, package
        )
    except Exception:
        return False
    if early is not None:
        return False
    try:
        return bool(action.verify(adb, requested, clean_pkg))
    except Exception:
        return False


def apply_action(
    action_id: str,
    adb: Any,
    context: DeviceContext,
    journal: LocalJournal,
    *,
    value: str | None = None,
    package: str | None = None,
    confirm: ConfirmCallback,
) -> ActionResult:
    """Prepare, confirm, apply, verify, and if needed roll back one allowlisted action."""
    action, package, old_value, requested, early = _prepare_action_payload(
        action_id, adb, context, value, package
    )
    if early is not None:
        return early
    restore_operation = _restore_data(action, old_value)
    record = journal.create_pending(
        device_serial=context.device.serial,
        action_id=action.action_id,
        setting=action.setting,
        package=package,
        operation=action.operation,
        old_value=old_value,
        new_value=requested,
        restore_operation=restore_operation,
    )
    details = {
        "action_id": action.action_id,
        "title": action.title,
        "setting": action.setting,
        "package": package,
        "old_value": old_value,
        "new_value": requested,
        "warning": action.warning,
        "undo_id": record.record_id,
    }

    if not confirm(details):
        journal.mark_completed(record.record_id)
        return ActionResult(
            action.action_id,
            False,
            False,
            old_value=old_value,
            new_value=requested,
            message="No change was made; confirmation was declined.",
            undo_id=record.record_id,
        )

    try:
        action.apply(adb, requested, package)
        if not action.verify(adb, requested, package):
            raise RuntimeError("The setting read-back did not match the requested value.")
    except Exception as error:
        rollback_ok = False
        unchanged = False
        try:
            action.restore(adb, old_value, package)
            rollback_ok = action.verify(adb, old_value, package)
        except Exception:
            rollback_ok = False
        if not rollback_ok:
            try:
                unchanged = bool(action.verify(adb, old_value, package))
            except Exception:
                unchanged = False
        if rollback_ok or unchanged:
            journal.mark_completed(record.record_id)
        message = f"Change failed: {error}"
        if rollback_ok:
            message += " The original value was restored."
        elif unchanged and _is_settings_permission_error(error):
            message += (
                " Nothing was changed on the phone. On Xiaomi/Redmi/POCO phones, enable "
                "Settings -> Additional settings -> Developer options -> "
                "USB debugging (Security settings) to allow ADB settings changes."
            )
        elif unchanged:
            message += " Original state is intact; no pending undo left."
        else:
            message += " Restore is still pending; use recovery before another scan."
        return ActionResult(
            action.action_id,
            False,
            False,
            old_value=old_value,
            new_value=requested,
            message=message,
            undo_id=record.record_id,
        )

    return ActionResult(
        action.action_id,
        True,
        True,
        old_value=old_value,
        new_value=requested,
        message="Change applied and read back successfully.",
        undo_id=record.record_id,
    )


def restore_action(
    adb: Any, journal: LocalJournal, record: JournalRecord
) -> ActionResult:
    """Restore one journaled action to its exact recorded state."""
    action = ACTION_REGISTRY.get(record.action_id)
    if action is None or record.restore_operation.get("kind") != action.restore_kind:
        return ActionResult(
            record.action_id,
            False,
            False,
            old_value=record.old_value,
            new_value=record.new_value,
            message="No allowlisted restore operation matches this journal entry.",
            undo_id=record.record_id,
        )
    try:
        _restore_data(action, record.old_value)
        action.restore(adb, record.old_value, record.package)
        verified = action.verify(adb, record.old_value, record.package)
    except Exception as error:
        return ActionResult(
            record.action_id,
            False,
            False,
            old_value=record.old_value,
            new_value=record.new_value,
            message=f"Restore failed and remains pending: {error}",
            undo_id=record.record_id,
        )
    if not verified:
        return ActionResult(
            record.action_id,
            False,
            False,
            old_value=record.old_value,
            new_value=record.new_value,
            message="Restore read-back did not match; the journal remains pending.",
            undo_id=record.record_id,
        )
    journal.mark_completed(record.record_id)
    return ActionResult(
        record.action_id,
        True,
        True,
        old_value=record.new_value,
        new_value=record.old_value,
        message="Original value restored and verified.",
        undo_id=record.record_id,
    )


def recover_pending(
    adb: Any,
    journal: LocalJournal,
    *,
    device_key: str,
    confirm: Callable[[JournalRecord], bool],
) -> list[ActionResult]:
    """Offer interrupted mutations for restore; complete only verified restores.

    Startup/CLI code should call ``pending_mutations`` and present these records
    before beginning the normal scan flow, then call this function for confirmed
    entries.
    """
    results: list[ActionResult] = []
    for record in pending_mutations(journal, device_key):
        if not confirm(record):
            results.append(
                ActionResult(
                    record.action_id,
                    False,
                    False,
                    old_value=record.old_value,
                    new_value=record.new_value,
                    message="Restore was deferred; this mutation remains pending.",
                    undo_id=record.record_id,
                )
            )
            continue
        result = restore_action(adb, journal, record)
        results.append(result)
    return results


def _context_for_selected_adb(adb: Any, **capabilities: Any) -> DeviceContext:
    """Build the small action context from the serial-pinned ADB client."""
    serial = getattr(adb, "serial", None) or getattr(adb, "device_serial", None)
    if not isinstance(serial, str) or not serial:
        raise ValueError(
            "The ADB client must expose its selected serial as 'serial' or 'device_serial'."
        )
    return DeviceContext(
        device=Device(serial=serial, state="device"),
        capabilities=capabilities,
    )


def apply_animation_scale(
    adb: Any,
    journal: LocalJournal,
    value: str,
    confirm: ConfirmCallback,
) -> ActionResult:
    """CLI-facing API for setting animation scales to 0.5× or 0×."""
    try:
        context = _context_for_selected_adb(adb, animation_scales=True)
        # A successful read proves the keys are available before they are offered.
        _read_animation_scales(adb, None)
    except Exception as error:
        return ActionResult(
            "animation_scale",
            False,
            False,
            message=f"Animation scale action is unavailable: {error}",
        )
    return apply_action(
        "animation_scale",
        adb,
        context,
        journal,
        value=value,
        confirm=confirm,
    )


def restrict_background(
    adb: Any,
    journal: LocalJournal,
    package_id: str,
    confirm: ConfirmCallback,
) -> ActionResult:
    """CLI-facing, explicit per-package RUN_ANY_IN_BACKGROUND restriction."""
    package = _validate_package(package_id)
    try:
        context = _context_for_selected_adb(
            adb,
            run_any_in_background=True,
            launchable_packages=(package,),
        )
        # Probe the exact app-op before the user is offered a mutation.
        _read_appop(adb, package)
    except Exception as error:
        return ActionResult(
            "background_restriction",
            False,
            False,
            message=f"Background restriction is unavailable: {error}",
        )
    return apply_action(
        "background_restriction",
        adb,
        context,
        journal,
        package=package,
        confirm=confirm,
    )
