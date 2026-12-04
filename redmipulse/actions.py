"""Allowlisted reversible settings changes with read-back and rollback."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Callable

from redmipulse.journal import JournalRecord, LocalJournal, pending_mutations
from redmipulse.models import ActionResult, Device, DeviceContext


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


def _checked_shell(adb: Any, *args: str) -> Any:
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
    else:
        raise ValueError("Action attempted a command outside the allowlist.")
    result = adb.shell(*args)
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


def _read_miui_refresh(adb: Any, _package: str | None) -> str | None:
    return _read_single_setting(adb, "secure", "miui_refresh_rate")


def _write_miui_refresh(adb: Any, value: str | None, _package: str | None) -> None:
    _write_single_setting(adb, "secure", "miui_refresh_rate", value)


def _verify_miui_refresh(adb: Any, expected: str | None, _package: str | None) -> bool:
    return _read_miui_refresh(adb, None) == expected


def _read_display_refresh(adb: Any, _package: str | None) -> dict[str, str | None]:
    return {
        "min_refresh_rate": _read_single_setting(adb, "system", "min_refresh_rate"),
        "peak_refresh_rate": _read_single_setting(adb, "system", "peak_refresh_rate"),
    }


def _write_display_refresh(
    adb: Any, value: dict[str, str | None] | str, _package: str | None
) -> None:
    if isinstance(value, str):
        _write_single_setting(adb, "system", "min_refresh_rate", value)
        _write_single_setting(adb, "system", "peak_refresh_rate", value)
        return
    for key in ("min_refresh_rate", "peak_refresh_rate"):
        _write_single_setting(adb, "system", key, value.get(key))


def _verify_display_refresh(
    adb: Any, expected: dict[str, str | None] | str, _package: str | None
) -> bool:
    actual = _read_display_refresh(adb, None)
    if isinstance(expected, str):
        return actual["min_refresh_rate"] == expected and actual["peak_refresh_rate"] == expected
    return actual == expected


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
    result = adb.shell("dumpsys", "package", package)
    if result.returncode != 0:
        raise RuntimeError("Could not inspect package compilation state.")
    match = re.search(r"\[status=([^\]]+)\]", result.stdout)
    return match.group(1) if match else "unknown"


def _apply_art_compile(adb: Any, mode: str, package: str | None) -> None:
    if package is None:
        raise ValueError("An explicitly selected app package is required.")
    if mode == "reset":
        _checked_shell(adb, "cmd", "package", "compile", "--reset", package)
        return
    if mode not in ALLOWED_COMPILE_MODES:
        raise ValueError("Compile mode must be 'speed-profile' or 'speed'.")
    _checked_shell(adb, "cmd", "package", "compile", "-m", mode, "-f", package)


def _restore_art_compile(adb: Any, _previous: Any, package: str | None) -> None:
    if package is None:
        raise ValueError("An explicitly selected app package is required.")
    _checked_shell(adb, "cmd", "package", "compile", "--reset", package)


def _verify_art_compile(adb: Any, expected: Any, package: str | None) -> bool:
    status = _read_dexopt_status(adb, package)
    if expected in ALLOWED_COMPILE_MODES:
        return status.startswith("speed")
    return True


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
        read_current=_read_appop,
        apply=_write_appop,
        restore=_write_appop,
        verify=_verify_appop,
        setting=APP_OP,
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
        if old_value not in APP_OP_MODES:
            raise ValueError("App-op journal entry is missing its exact original mode.")
        return {"kind": "appop_mode", "operation": APP_OP}
    if action.restore_kind == "single_setting":
        return {"kind": "single_setting", "setting": action.setting}
    if action.restore_kind == "refresh_pair":
        if not isinstance(old_value, dict) or set(old_value) != {"min_refresh_rate", "peak_refresh_rate"}:
            raise ValueError("Refresh-rate journal entry is missing its original values.")
        return {"kind": "refresh_pair"}
    if action.restore_kind == "speed_mode_pair":
        if not isinstance(old_value, dict) or set(old_value) != {"speed_mode", "speed_mode_enable"}:
            raise ValueError("Speed-mode journal entry is missing its original values.")
        return {"kind": "speed_mode_pair"}
    if action.restore_kind == "art_compile":
        return {"kind": "art_compile"}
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
    try:
        action = ACTION_REGISTRY[action_id]
    except KeyError as error:
        raise ValueError("Action is not in the reversible allowlist.") from error

    package = _check_action_package(action_id, package, context)
    allowed, reason = action.precondition(context)
    if not allowed:
        return ActionResult(action_id, False, False, message=reason)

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
    else:
        raise ValueError("Action is not in the reversible allowlist.")

    old_value = action.read_current(adb, package)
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
        try:
            action.restore(adb, old_value, package)
            rollback_ok = action.verify(adb, old_value, package)
        except Exception:
            rollback_ok = False
        if rollback_ok:
            journal.mark_completed(record.record_id)
        message = f"Change failed: {error}"
        if rollback_ok:
            message += " The original value was restored."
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
