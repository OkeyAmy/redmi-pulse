"""Beginner-friendly interactive CLI."""

from __future__ import annotations

import argparse
import shutil
from dataclasses import dataclass
from pathlib import Path
from collections.abc import Callable, Sequence
from typing import Any

from .models import Device, Observation
from .report import render_scan_report, save_local_report
from .ui import choose_index, confirm, render_device_list, render_header, use_color

OutputFn = Callable[[str], None]
InputFn = Callable[[str], str]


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


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="Redmi Pulse",
        description="A simple, local phone check-up for Redmi/Xiaomi devices.",
        epilog=(
            "No apps uninstalled. No data erased. No surprise reboot. "
            "The first scan is read-only; I ask before changing anything."
        ),
    )
    parser.add_argument("--plain", action="store_true", help="disable terminal colors")
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("scan", help="check the selected phone (read-only)")
    commands.add_parser("benchmark", help="benchmark apps you choose")
    commands.add_parser("fix", help="review supported reversible fixes")
    commands.add_parser("undo", help="restore a previous Redmi Pulse change")
    commands.add_parser("report", help="show the latest local report")
    return parser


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
    try:
        path = services.save_report(report, "scan")
        output_fn(f"Saved a private report on this computer: {path}")
    except OSError as exc:
        output_fn(f"I couldn't save the report locally: {exc}")
    return device, client, observations


def _menu(
    services: Services,
    device: Device,
    client: Any,
    input_fn: InputFn,
    output_fn: OutputFn,
) -> int:
    """Offer workflows without applying anything automatically."""
    while True:
        output_fn("")
        output_fn("What would you like to do?")
        output_fn("  1  Benchmark apps I choose")
        output_fn("  2  Review safe fixes")
        output_fn("  3  Undo a previous change")
        output_fn("  q  Finish")
        try:
            choice = input_fn("Choose 1, 2, 3, or q: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            output_fn("Finished. No unconfirmed changes were made.")
            return 0
        if choice in {"q", "quit", "exit"}:
            output_fn("Finished. No unconfirmed changes were made.")
            return 0
        if choice == "1":
            if services.benchmark is None:
                output_fn("Benchmark support is not available in this build yet.")
            else:
                services.benchmark(client, device, input_fn, output_fn)
        elif choice == "2":
            if services.actions is None:
                output_fn("No verified fixes are available for this phone yet.")
            else:
                services.actions(client, device, input_fn, output_fn)
        elif choice == "3":
            if services.undo is None:
                output_fn("There are no recorded changes to undo.")
            else:
                services.undo(client, device, input_fn, output_fn)
        else:
            output_fn("Please choose 1, 2, 3, or q.")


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
        if services is None:
            services = _default_services()
        if services.show_report is None:
            output_fn("No local report viewer is available in this build.")
            return 0
        return services.show_report()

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
            return _menu(services, device, client, input_fn, output_fn)

        selected = _select_device(services, input_fn, output_fn, color)
        if selected is None:
            return 2
        device, client = selected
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
