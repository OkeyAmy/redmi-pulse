"""Beginner-friendly interactive CLI."""

from __future__ import annotations

import argparse
import shutil
from dataclasses import dataclass
from pathlib import Path
from collections.abc import Callable, Sequence
from typing import Any

from .models import Device, Observation
from .report import load_latest_report, render_scan_report, save_local_report
from .scan import summarize_diagnosis
from .ui import (
    choose_index,
    confirm,
    render_device_list,
    render_diagnosis_card,
    render_header,
    render_section,
    use_color,
)

OutputFn = Callable[[str], None]
InputFn = Callable[[str], str]
_SESSION_BENCHMARKS: dict[tuple[str, str, str], float] = {}


class UserCancelled(Exception):
    """The owner explicitly cancelled a prompt; this is not an error."""


@dataclass
class Services:
    """Injectable application services; tests use fakes and never need ADB."""

    find_adb: Callable[[], str | None]
    list_devices: Callable[[str], list[Device]]
    connect: Callable[[str, Device], Any]
    scan: Callable[[Any, Device], list[Observation]]
    render_scan: Callable[[Device, list[Observation]], str] = render_scan_report
    save_report: Callable[[str, str], Path] = save_local_report
    benchmark: Callable[..., int] | None = None
    actions: Callable[..., int] | None = None
    undo: Callable[..., int] | None = None
    show_report: Callable[[], int] | None = None
    boost: Callable[..., int] | None = None


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="Redmi Pulse",
        description="A simple, local phone check-up for Redmi/Xiaomi and Android devices.",
        epilog=(
            "No apps uninstalled. No data erased. No surprise reboot. "
            "The first scan is read-only; I ask before changing anything."
        ),
    )
    parser.add_argument("--plain", action="store_true", help="disable terminal colors")
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("scan", help="check the selected phone (read-only)")
    commands.add_parser("boost", help="guided reversible speed boost for this phone")
    commands.add_parser("benchmark", help="benchmark apps you choose")
    commands.add_parser("fix", help="review supported reversible fixes")
    commands.add_parser("undo", help="restore a previous Redmi Pulse change")
    commands.add_parser("report", help="show the latest local report")
    return parser


def _run_benchmark_workflow(
    client: Any,
    device: Device,
    input_fn: InputFn,
    output_fn: OutputFn,
) -> int:
    from .benchmark import (
        choose_launchable_apps,
        collect_interactive_frames,
        measure_swap_rate,
        run_launch_benchmark,
    )
    from .report import render_benchmark_report

    output_fn("")
    output_fn("Choose a benchmark test:")
    output_fn("  1  Cold launch for an app (3 runs — force-stops app between runs)")
    output_fn("  2  Warm return for an app (3 runs — switches Home and back)")
    output_fn("  3  Interactive scroll frames for an app (you scroll for 10 seconds)")
    output_fn("  4  Live zRAM swap thrashing rate (15 seconds, GiB/h — system-wide)")
    output_fn("  q  Cancel")
    mode_choice = input_fn("Choose 1, 2, 3, 4, or q: ").strip().lower()
    if mode_choice in {"q", "quit", "exit", ""}:
        output_fn("Cancelled. Nothing was changed.")
        return 0

    if mode_choice == "4":
        output_fn("Measuring system-wide zRAM swap traffic for 15 seconds…")
        swap_res = measure_swap_rate(client, seconds=15)
        if not swap_res["available"]:
            output_fn(f"Swap benchmark unavailable: {swap_res['reason']}")
            return 0
        swap_in = swap_res["swap_in_gib_h"]
        swap_out = swap_res["swap_out_gib_h"]
        output_fn(
            f"Swap traffic ({swap_res['dt_seconds']}s window): "
            f"swap-in {swap_in:.3f} GiB/h | swap-out {swap_out:.3f} GiB/h"
        )
        key = (device.serial, "__system__", "swap_out_gib_h")
        prev = _SESSION_BENCHMARKS.get(key)
        if prev is not None and prev > 0 and isinstance(swap_out, float):
            delta = swap_out - prev
            pct = (delta / prev) * 100.0
            output_fn(
                f"Session comparison (swap-out): {prev:.3f} GiB/h -> {swap_out:.3f} GiB/h "
                f"({delta:+.3f} GiB/h, {pct:+.1f}%)"
            )
        elif isinstance(swap_out, float):
            _SESSION_BENCHMARKS[key] = swap_out
        return 0

    package = choose_launchable_apps(client, input_fn=input_fn, output_fn=output_fn)
    if package is None:
        return 0

    samples = []
    context_meta: dict[str, Any] = {}
    if mode_choice == "1":
        report_obj = run_launch_benchmark(
            client,
            package,
            mode="cold_launch",
            samples=3,
            confirm_fn=lambda msg: confirm(msg, input_fn=input_fn, output_fn=output_fn),
            output_fn=output_fn,
        )
        samples = list(report_obj.samples)
        context_meta = {
            "thermal_status": report_obj.environment_before.thermal_status,
            "battery_level": report_obj.environment_before.battery_level,
            "charging": report_obj.environment_before.charging,
        }
        if report_obj.median_ms is not None:
            output_fn(
                f"Cold launch ({report_obj.status}): median {report_obj.median_ms:.0f} ms "
                f"(min {report_obj.min_ms:.0f} ms, max {report_obj.max_ms:.0f} ms)"
            )
            key = (device.serial, package, "cold_launch")
            prev = _SESSION_BENCHMARKS.get(key)
            if prev is not None and prev > 0:
                delta = report_obj.median_ms - prev
                pct = (delta / prev) * 100.0
                output_fn(
                    f"Session comparison: {prev:.0f} ms -> {report_obj.median_ms:.0f} ms "
                    f"({delta:+.0f} ms, {pct:+.1f}%)"
                )
            else:
                _SESSION_BENCHMARKS[key] = report_obj.median_ms
        elif report_obj.note:
            output_fn(f"Benchmark {report_obj.status}: {report_obj.note}")
    elif mode_choice == "2":
        report_obj = run_launch_benchmark(
            client,
            package,
            mode="warm_return",
            samples=3,
            output_fn=output_fn,
        )
        samples = list(report_obj.samples)
        context_meta = {
            "thermal_status": report_obj.environment_before.thermal_status,
            "battery_level": report_obj.environment_before.battery_level,
            "charging": report_obj.environment_before.charging,
        }
        if report_obj.median_ms is not None:
            output_fn(
                f"Warm return ({report_obj.status}): median {report_obj.median_ms:.0f} ms "
                f"(min {report_obj.min_ms:.0f} ms, max {report_obj.max_ms:.0f} ms)"
            )
            key = (device.serial, package, "warm_return")
            prev = _SESSION_BENCHMARKS.get(key)
            if prev is not None and prev > 0:
                delta = report_obj.median_ms - prev
                pct = (delta / prev) * 100.0
                output_fn(
                    f"Session comparison: {prev:.0f} ms -> {report_obj.median_ms:.0f} ms "
                    f"({delta:+.0f} ms, {pct:+.1f}%)"
                )
            else:
                _SESSION_BENCHMARKS[key] = report_obj.median_ms
        elif report_obj.note:
            output_fn(f"Benchmark {report_obj.status}: {report_obj.note}")
    elif mode_choice == "3":
        sample = collect_interactive_frames(
            client, package, input_fn=input_fn, output_fn=output_fn
        )
        samples = [sample]
        context_meta = {
            "thermal_status": sample.thermal_status,
            "battery_level": sample.battery_level,
            "charging": sample.charging,
        }
        output_fn(f"Interactive frames: {sample.note}")
    else:
        output_fn("Invalid benchmark option.")
        return 0

    if samples:
        rendered = render_benchmark_report(device, samples, context_meta)
        output_fn(rendered)
        try:
            saved = save_local_report(rendered, "benchmark")
            output_fn(f"Saved benchmark report: {saved}")
        except OSError as exc:
            output_fn(f"Could not save benchmark report: {exc}")
    return 0


def _confirm_action(details: dict[str, Any], input_fn: InputFn, output_fn: OutputFn) -> bool:
    output_fn("")
    output_fn(f"Proposed change: {details['title']}")
    if details.get("package"):
        output_fn(f"  App:           {details['package']}")
    output_fn(f"  Setting:       {details['setting']}")
    output_fn(f"  Current value: {details['old_value']}")
    output_fn(f"  New value:     {details['new_value']}")
    output_fn(f"  Warning:       {details['warning']}")
    return confirm("Apply this reversible change?", input_fn=input_fn, output_fn=output_fn)


def _build_dynamic_fix_menu(context: Any) -> list[tuple[str, str, str | None, bool]]:
    from .actions import ACTION_REGISTRY

    specs: list[tuple[str, str, str | None, bool]] = [
        ("animation_scale", "Reduce animation scales to 0.5× (snappy & smooth)", "0.5", False),
        ("animation_scale", "Set animation scales to 0.0× (instant transitions)", "0.0", False),
        ("disable_window_blurs", "Disable window blurs (save GPU fill-rate)", "1", False),
        ("wallpaper_animation", "Disable wallpaper zoom animation", "0", False),
    ]
    supported_rates = context.capabilities.get("supported_refresh_rates") or ()
    high_rates = [hz for hz in supported_rates if hz > 60]
    refresh_action_id = (
        "miui_refresh_rate"
        if context.capabilities.get("miui_refresh_rate") is True
        else "display_refresh_rate"
    )
    for hz in high_rates:
        label_prefix = "HyperOS" if refresh_action_id == "miui_refresh_rate" else "Android"
        specs.append(
            (refresh_action_id, f"Set {label_prefix} display refresh rate to {hz} Hz", str(hz), False)
        )
    if context.capabilities.get("hyperos_speed_mode") is True:
        specs.append(
            ("hyperos_speed_mode", "Enable HyperOS Speed Mode", "1", False)
        )
    specs.append(
        ("memory_oom_tuning", "Tune ActivityManager OOM ranker & low-swap cleanup", None, False)
    )
    specs.append(
        ("cached_apps_freezer", "Enable Android Cached Apps Freezer (stop background swap churn)", "enabled", False)
    )
    specs.append(
        ("system_tracing_off", "Disable system-server profiling & jank telemetry overhead", None, False)
    )
    specs.append(
        ("background_scans_off", "Disable always-on Wi-Fi & Bluetooth background scans", None, False)
    )
    specs.append(
        ("call_path_protection", "Protect Dialer & Phone call path from Doze throttling", None, False)
    )
    if context.capabilities.get("hyperos_rt_scheduler") is True:
        specs.append(
            ("hyperos_rt_scheduler", "Prioritize core UI apps in HyperOS RT scheduler", None, False)
        )
    if context.capabilities.get("hyperos_privacy_trim") is True:
        specs.append(
            ("hyperos_privacy_trim", "Disable HyperOS personalized ads & log uploads", None, False)
        )
    if context.capabilities.get("ad_bloat_containment") is True:
        specs.append(
            (
                "ad_bloat_containment",
                "Contain background ad, telemetry & lockscreen carousel bloat (reclaims RAM, zero uninstalls)",
                None,
                False,
            )
        )
    specs.append(
        ("art_compile", "Compile a chosen app ahead-of-time (ART speed-profile)", "speed-profile", True)
    )
    specs.append(
        ("art_compile", "Compile a chosen app fully native (ART speed)", "speed", True)
    )
    specs.append(
        ("background_restriction", "Restrict background execution for a chosen app", None, True)
    )
    available: list[tuple[str, str, str | None, bool]] = []
    for action_id, label, value, needs_pkg in specs:
        action = ACTION_REGISTRY.get(action_id)
        if action is None:
            continue
        ok, _reason = action.precondition(context)
        if ok:
            available.append((action_id, label, value, needs_pkg))
    return available


def _run_actions_workflow(
    client: Any,
    device: Device,
    input_fn: InputFn,
    output_fn: OutputFn,
) -> int:
    from .actions import apply_action
    from .benchmark import choose_launchable_apps
    from .device import build_device_context
    from .journal import LocalJournal

    output_fn("Checking supported fixes on this phone…")
    context = build_device_context(client, device)
    journal = LocalJournal()
    available = _build_dynamic_fix_menu(context)

    if not available:
        output_fn("No supported reversible fixes were detected on this phone.")
        return 0

    output_fn(render_section("Supported reversible fixes"))
    for idx, (_aid, label, _val, _pkg) in enumerate(available, start=1):
        output_fn(f"  {idx}  {label}")
    output_fn("  q  Back")

    choice = choose_index(len(available), input_fn=input_fn, output_fn=output_fn)
    if choice is None:
        return 0

    action_id, _label, value, needs_pkg = available[choice]
    package: str | None = None
    if needs_pkg:
        package = choose_launchable_apps(client, input_fn=input_fn, output_fn=output_fn)
        if package is None:
            return 0

    result = apply_action(
        action_id,
        client,
        context,
        journal,
        value=value,
        package=package,
        confirm=lambda details: _confirm_action(details, input_fn, output_fn),
    )
    output_fn(result.message)
    if result.applied and result.verified and result.undo_id:
        output_fn(f"Undo ID recorded in local journal: {result.undo_id}")
    return 0


def _run_core_compile_workflow(
    client: Any,
    device: Device,
    input_fn: InputFn,
    output_fn: OutputFn,
) -> int:
    from .actions import HEAVY_RUNTIME_PACKAGES, apply_action
    from .device import build_device_context
    from .journal import LocalJournal

    output_fn("Discovering this phone's core UI, launcher, dialer, SMS, and keyboard apps…")
    context = build_device_context(client, device)
    core_pkgs = context.capabilities.get("core_packages") or ()
    if not core_pkgs:
        output_fn("Could not discover core packages to compile on this device.")
        return 0
    if context.capabilities.get("art_compile") is not True:
        output_fn("ART package compilation is unavailable on this device.")
        return 0

    output_fn("Core apps detected on this phone:")
    for pkg in core_pkgs:
        output_fn(f"  • {pkg}")
    output_fn("Choose ART compilation mode for these core apps:")
    output_fn("  1  speed-profile (balanced — compiles frequently used code)")
    output_fn("  2  speed (maximum — full ahead-of-time native machine code; heavy runtimes stay speed-profile)")
    output_fn("  q  Cancel")
    mode_choice = input_fn("Choose 1, 2, or q: ").strip().lower()
    if mode_choice == "1":
        compile_mode = "speed-profile"
    elif mode_choice == "2":
        compile_mode = "speed"
    else:
        output_fn("Cancelled. Nothing was changed.")
        return 0
    if not confirm(
        f"Compile these {len(core_pkgs)} core apps with ART {compile_mode}? (reversible; no data touched)",
        input_fn=input_fn,
        output_fn=output_fn,
    ):
        output_fn("Cancelled. Nothing was changed.")
        return 0

    journal = LocalJournal()
    compiled_count = 0
    for pkg in core_pkgs:
        effective_mode = (
            "speed-profile"
            if compile_mode == "speed" and pkg in HEAVY_RUNTIME_PACKAGES
            else compile_mode
        )
        note = (
            "speed-profile — large shared runtime capped from speed to avoid timeout/bloat"
            if effective_mode != compile_mode
            else effective_mode
        )
        output_fn(f"  Compiling {pkg} ({note})…")
        res = apply_action(
            "art_compile",
            client,
            context,
            journal,
            value=effective_mode,
            package=pkg,
            confirm=lambda _d: True,
        )
        output_fn(f"    {res.message}")
        if res.applied and res.verified:
            compiled_count += 1
    return compiled_count


def _run_guided_boost_workflow(
    client: Any,
    device: Device,
    input_fn: InputFn,
    output_fn: OutputFn,
) -> int:
    from .actions import (
        ACTION_REGISTRY,
        SETTINGS_WRITE_ACTIONS,
        apply_action,
        is_action_already_applied,
    )
    from .device import build_device_context
    from .journal import LocalJournal

    output_fn(render_section("Guided Speed Boost"))
    output_fn("Probing your hardware, refresh rates, RAM, and current settings…")
    context = build_device_context(client, device)
    journal = LocalJournal()

    ram_gib = context.capabilities.get("total_ram_gib")
    if isinstance(ram_gib, float):
        tier = "compact (<=4.5 GiB)" if ram_gib <= 4.5 else ("midrange" if ram_gib <= 7.5 else "high-RAM (8+ GiB)")
        output_fn(f"Detected RAM: {ram_gib:.1f} GiB ({tier})")

    for reason_key in ("cached_apps_freezer_blocked_reason", "hyperos_rt_scheduler_blocked_reason"):
        blocked_msg = context.capabilities.get(reason_key)
        if isinstance(blocked_msg, str) and blocked_msg:
            output_fn(f"Firmware note: skipped override-locked tweak ({blocked_msg})")

    steps: list[tuple[str, str | None]] = [
        ("animation_scale", "0.5"),
        ("disable_window_blurs", "1"),
        ("wallpaper_animation", "0"),
    ]
    supported_rates = context.capabilities.get("supported_refresh_rates") or ()
    if supported_rates and max(supported_rates) > 60:
        max_hz = str(max(supported_rates))
        if context.capabilities.get("miui_refresh_rate") is True:
            steps.append(("miui_refresh_rate", max_hz))
        elif context.capabilities.get("standard_refresh_rate") is True:
            steps.append(("display_refresh_rate", max_hz))
    if context.capabilities.get("hyperos_speed_mode") is True:
        steps.append(("hyperos_speed_mode", "1"))
    if context.capabilities.get("memory_oom_tuning") is True:
        steps.append(("memory_oom_tuning", None))
    if context.capabilities.get("cached_apps_freezer") is True:
        steps.append(("cached_apps_freezer", "enabled"))
    if context.capabilities.get("system_tracing_off") is True:
        steps.append(("system_tracing_off", None))
    if context.capabilities.get("background_scans_off") is True:
        steps.append(("background_scans_off", None))
    if context.capabilities.get("call_path_protection") is True:
        steps.append(("call_path_protection", None))
    if context.capabilities.get("hyperos_rt_scheduler") is True:
        steps.append(("hyperos_rt_scheduler", None))
    if context.capabilities.get("hyperos_privacy_trim") is True:
        steps.append(("hyperos_privacy_trim", None))
    if context.capabilities.get("ad_bloat_containment") is True:
        steps.append(("ad_bloat_containment", None))

    applied_count = 0
    settings_writes_blocked = False
    for action_id, value in steps:
        if settings_writes_blocked and action_id in SETTINGS_WRITE_ACTIONS:
            output_fn(
                f"Skipped {action_id}: settings writes require USB debugging (Security settings)."
            )
            continue
        if is_action_already_applied(action_id, client, context, value=value):
            title = ACTION_REGISTRY[action_id].title
            output_fn(f"Already active: {title} (no change needed).")
            continue
        try:
            res = apply_action(
                action_id,
                client,
                context,
                journal,
                value=value,
                confirm=lambda details: _confirm_action(details, input_fn, output_fn),
            )
            output_fn(res.message)
            if res.applied and res.verified:
                applied_count += 1
            elif (
                action_id in SETTINGS_WRITE_ACTIONS
                and not res.applied
                and "USB debugging (Security settings)" in res.message
            ):
                settings_writes_blocked = True
                output_fn(
                    "Note: This Xiaomi/Redmi/POCO phone blocked ADB `settings put` "
                    "(enable Developer options -> USB debugging (Security settings) and re-run "
                    "for display/animation/scan tweaks). Continuing with fixes that work without it…"
                )
        except Exception as exc:
            output_fn(f"Skipped {action_id}: {exc}")

    compiled_count = 0
    if context.capabilities.get("art_compile") is True and context.capabilities.get("core_packages"):
        if confirm(
            "Also compile core UI/launcher/dialer/keyboard/GMS apps for faster launches?",
            input_fn=input_fn,
            output_fn=output_fn,
        ):
            compiled_count = _run_core_compile_workflow(client, device, input_fn, output_fn)

    output_fn(
        f"\nGuided Speed Boost finished ({applied_count} setting change(s) applied & verified; "
        f"{compiled_count} core app(s) compiled)."
    )
    output_fn(
        "Tip: Switch to instant 0.0× animations anytime in option 2; if a lockscreen ad "
        "wallpaper was already cached, set a static wallpaper or turn off Settings -> Lock screen -> Wallpaper Carousel."
    )
    return 0


def _run_undo_workflow(
    client: Any,
    device: Device,
    input_fn: InputFn,
    output_fn: OutputFn,
) -> int:
    from .actions import restore_action
    from .journal import LocalJournal, device_key_for, pending_mutations

    journal = LocalJournal()
    records = pending_mutations(journal, device_key_for(device.serial))
    if not records:
        output_fn("No active Redmi Pulse changes to undo for this phone.")
        return 0

    output_fn(render_section("Recorded changes you can undo"))
    for idx, record in enumerate(records, start=1):
        pkg_part = f" ({record.package})" if record.package else ""
        output_fn(
            f"  {idx}  {record.action_id}{pkg_part}: "
            f"{record.new_value} -> restore {record.old_value}"
        )
    if len(records) > 1:
        output_fn(f"  {len(records) + 1}  Restore ALL {len(records)} recorded changes")
    choice = choose_index(
        len(records) + (1 if len(records) > 1 else 0),
        input_fn=input_fn,
        output_fn=output_fn,
    )
    if choice is None:
        return 0

    if len(records) > 1 and choice == len(records):
        if not confirm(
            f"Restore all {len(records)} recorded changes?",
            input_fn=input_fn,
            output_fn=output_fn,
        ):
            output_fn("Cancelled; no change was restored.")
            return 0
        for rec in reversed(records):
            res = restore_action(client, journal, rec)
            output_fn(f"  {rec.action_id}: {res.message}")
        return 0

    target = records[choice]
    if not confirm(
        f"Restore {target.action_id} back to {target.old_value}?",
        input_fn=input_fn,
        output_fn=output_fn,
    ):
        output_fn("Cancelled; no change was restored.")
        return 0

    result = restore_action(client, journal, target)
    output_fn(result.message)
    return 0


def _default_services() -> Services:
    """Build real ADB services lazily so `--help` never invokes ADB."""
    from .adb import AdbClient, find_adb
    from .parse import parse_devices
    from .scan import collect_scan

    def list_devices(adb_path: str) -> list[Device]:
        result = AdbClient(adb_path).host("devices", "-l")
        if result.returncode != 0:
            raise RuntimeError(result.stderr.strip() or "ADB could not list devices.")
        return parse_devices(result.stdout)

    def connect(adb_path: str, device: Device) -> AdbClient:
        return AdbClient(adb_path, serial=device.serial)

    return Services(
        find_adb=find_adb,
        list_devices=list_devices,
        connect=connect,
        scan=collect_scan,
        benchmark=_run_benchmark_workflow,
        actions=_run_actions_workflow,
        undo=_run_undo_workflow,
        boost=_run_guided_boost_workflow,
    )


def _select_device(
    services: Services,
    input_fn: InputFn,
    output_fn: OutputFn,
    color: bool,
) -> tuple[Device, Any] | None:
    """Find ADB, show every device, and only connect to a ready selected device."""
    adb_path = services.find_adb()
    if not adb_path:
        output_fn("I couldn't find ADB (Android Platform Tools) on this computer.")
        output_fn("Install Platform Tools, reopen this terminal, and try again.")
        return None

    try:
        devices = services.list_devices(adb_path)
    except Exception as exc:
        output_fn(f"I couldn't ask ADB for the phone list: {exc}")
        output_fn("Check that ADB is installed and that another ADB server is not stuck.")
        output_fn("I did not stop or replace another ADB process.")
        return None

    if not devices:
        output_fn("No phones are listed yet.")
        output_fn("Try a USB data cable, unlock the phone, enable USB debugging, then rescan.")
        return None

    output_fn(render_device_list(devices, color=color))
    selected_index = choose_index(len(devices), input_fn=input_fn, output_fn=output_fn)
    if selected_index is None:
        output_fn("Cancelled. Nothing was changed.")
        raise UserCancelled

    device = devices[selected_index]
    if not device.ready:
        if device.state == "unauthorized":
            output_fn("Unlock this phone and tap “Allow USB debugging,” then run Redmi Pulse again.")
        elif device.state == "offline":
            output_fn("This phone is offline to ADB. Reconnect its cable and choose Rescan.")
        else:
            output_fn(f"This phone is not ready for ADB (state: {device.state}).")
        output_fn("I did not send any shell commands to it.")
        return None

    try:
        client = services.connect(adb_path, device)
    except Exception as exc:
        output_fn(f"I couldn't connect to the selected phone: {exc}")
        output_fn("Nothing was changed.")
        return None
    return device, client


def _scan_selected(
    services: Services,
    input_fn: InputFn,
    output_fn: OutputFn,
    color: bool,
) -> tuple[Device, Any, list[Observation]] | None:
    selected = _select_device(services, input_fn, output_fn, color)
    if selected is None:
        return None
    device, client = selected
    output_fn("Checking the phone. This first check is read-only…")
    try:
        observations = services.scan(client, device)
    except Exception as exc:
        output_fn(f"The scan could not finish: {exc}")
        output_fn("No settings were changed.")
        return None
    report = services.render_scan(device, observations)
    output_fn(report)
    findings = summarize_diagnosis(observations)
    output_fn(render_diagnosis_card(findings, color=color))
    try:
        path = services.save_report(report, "scan")
        output_fn(f"Saved a private report on this computer: {path}")
    except OSError as exc:
        output_fn(f"I couldn't save the report locally: {exc}")
    return device, client, observations


def _active_undo_count(device: Device) -> int:
    from .journal import LocalJournal, device_key_for, pending_mutations

    try:
        return len(pending_mutations(LocalJournal(), device_key_for(device.serial)))
    except Exception:
        return 0


def _menu(
    services: Services,
    device: Device,
    client: Any,
    input_fn: InputFn,
    output_fn: OutputFn,
    color: bool = False,
) -> int:
    """Offer workflows without applying anything automatically."""
    while True:
        active_undos = _active_undo_count(device) if services.undo is _run_undo_workflow else 0
        undo_label = f"Undo a previous change ({active_undos} active)" if active_undos else "Undo a previous change"
        output_fn(render_section("What would you like to do?", color=color))
        output_fn("  1  Guided Speed Boost (recommended — walks through each fix)")
        output_fn("  2  Choose an individual safe fix")
        output_fn("  3  Compile core phone apps (ART speed-profile)")
        output_fn("  4  Benchmark an app (with before/after comparison)")
        output_fn(f"  5  {undo_label}")
        output_fn("  6  Re-scan phone")
        output_fn("  q  Finish")
        try:
            choice = input_fn("Choose 1-6 or q: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            output_fn("Finished. No unconfirmed changes were made.")
            return 0
        if choice in {"q", "quit", "exit"}:
            output_fn("Finished. No unconfirmed changes were made.")
            return 0
        if choice == "1":
            if services.boost is None:
                output_fn("Guided Speed Boost is not available in this build.")
            else:
                services.boost(client, device, input_fn, output_fn)
        elif choice == "2":
            if services.actions is None:
                output_fn("No verified fixes are available for this phone yet.")
            else:
                services.actions(client, device, input_fn, output_fn)
        elif choice == "3":
            if services.actions is _run_actions_workflow:
                _run_core_compile_workflow(client, device, input_fn, output_fn)
            else:
                output_fn("Core app compilation is unavailable in this build.")
        elif choice == "4":
            if services.benchmark is None:
                output_fn("Benchmark support is not available in this build yet.")
            else:
                services.benchmark(client, device, input_fn, output_fn)
        elif choice == "5":
            if services.undo is None:
                output_fn("There are no recorded changes to undo.")
            else:
                services.undo(client, device, input_fn, output_fn)
        elif choice == "6":
            try:
                observations = services.scan(client, device)
                output_fn(services.render_scan(device, observations))
                output_fn(render_diagnosis_card(summarize_diagnosis(observations), color=color))
            except Exception as exc:
                output_fn(f"Re-scan failed: {exc}")
        else:
            output_fn("Please choose 1-6 or q.")


def main(
    argv: Sequence[str] | None = None,
    *,
    services: Services | None = None,
    input_fn: InputFn = input,
    output_fn: OutputFn = print,
) -> int:
    """Run Redmi Pulse. Help is host-only and never contacts a phone."""
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "report":
        if services is not None and services.show_report is not None:
            return services.show_report()
        latest = load_latest_report()
        if latest is None:
            output_fn("No Redmi Pulse report has been saved on this computer yet.")
            return 0
        path, text = latest
        output_fn(text)
        output_fn(f"Local report: {path}")
        return 0

    try:
        services = services or _default_services()
    except Exception as exc:
        output_fn(f"Redmi Pulse could not start its ADB support: {exc}")
        return 2
    color = use_color(environ={"NO_COLOR": "1"}) if args.plain else use_color()
    output_fn(render_header(color=color))

    try:
        if args.command in (None, "scan"):
            result = _scan_selected(services, input_fn, output_fn, color)
            if result is None:
                return 2
            if args.command == "scan":
                return 0
            device, client, _observations = result
            return _menu(services, device, client, input_fn, output_fn, color=color)

        selected = _select_device(services, input_fn, output_fn, color)
        if selected is None:
            return 2
        device, client = selected
        if args.command == "boost":
            if services.boost is None:
                output_fn("Guided Speed Boost is not available in this build.")
                return 0
            return services.boost(client, device, input_fn, output_fn)
        if args.command == "benchmark":
            if services.benchmark is None:
                output_fn("Benchmark support is not available in this build yet.")
                return 2
            return services.benchmark(client, device, input_fn, output_fn)
        if args.command == "fix":
            if services.actions is None:
                output_fn("No verified fixes are available for this phone yet.")
                return 0
            return services.actions(client, device, input_fn, output_fn)
        if args.command == "undo":
            if services.undo is None:
                output_fn("There are no recorded changes to undo.")
                return 0
            return services.undo(client, device, input_fn, output_fn)
    except UserCancelled:
        return 0
    parser.error("Unknown command.")
    return 2
