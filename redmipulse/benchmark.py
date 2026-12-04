"""Owner-driven app launch and graphics responsiveness benchmarks.

All device interaction is routed through an injected object implementing
``shell(*args, timeout=15)``. This module never starts an ADB process itself.
"""

from __future__ import annotations

import re
import statistics
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Callable

from .models import BenchmarkSample, CommandResult


_PACKAGE_ID = re.compile(r"^[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)+$")
_COMPONENT = re.compile(
    r"(?P<package>[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)+)/"
    r"(?P<activity>\.?(?:[A-Za-z0-9_$]+\.)*[A-Za-z0-9_$]+)"
)
_TOTAL_TIME = re.compile(r"^\s*TotalTime:\s*(\d+)\s*$", re.MULTILINE)


@dataclass(frozen=True)
class ComponentResolution:
    """Whether a package has a safe, explicit launcher component."""

    status: str
    component: str | None
    reason: str = ""


@dataclass(frozen=True)
class EnvironmentMetadata:
    """Small environmental snapshot surrounding one benchmark series."""

    captured_at: str
    thermal_status: int | None
    battery_level: int | None
    charging: bool | None
    display_state: str | None
    build: str | None


@dataclass(frozen=True)
class BenchmarkReport:
    """Launch samples and summary; invalid samples remain in ``samples``."""

    app_id: str
    mode: str
    samples: tuple[BenchmarkSample, ...]
    valid: bool
    status: str
    environment_before: EnvironmentMetadata
    environment_after: EnvironmentMetadata
    median_ms: float | None
    min_ms: float | None
    max_ms: float | None
    note: str = ""

    @property
    def n(self) -> int:
        """Number of attempted samples, including failures."""
        return len(self.samples)

    @property
    def valid_n(self) -> int:
        """Number of valid individual timing samples."""
        return sum(sample.valid and sample.value_ms is not None for sample in self.samples)


@dataclass(frozen=True)
class FrameStats:
    """Parsed gfxinfo metrics, with unavailable values represented by ``None``."""

    available: bool
    frames: int | None
    janky_frames: int | None
    janky_pct: float | None
    percentiles_ms: dict[int, float]
    status: str
    reason: str = ""
    environment_before: EnvironmentMetadata | None = None
    environment_after: EnvironmentMetadata | None = None

    @property
    def p90_ms(self) -> float | None:
        return self.percentiles_ms.get(90)


def _is_package_id(package: str) -> bool:
    return bool(_PACKAGE_ID.fullmatch(package))


def _shell(adb, *args: str, timeout: int) -> CommandResult:
    """Run one injected ADB call and convert transport errors to failed results."""
    try:
        return adb.shell(*args, timeout=timeout)
    except Exception as error:
        return CommandResult(tuple(args), -1, "", str(error), 0)


def resolve_component(adb, package: str) -> ComponentResolution:
    """Resolve a selected package to its launcher activity.

    Invalid package strings are rejected before reaching ADB. A package with no
    launcher activity is explicitly reported as unsupported.
    """
    if not _is_package_id(package):
        return ComponentResolution(
            "unsupported", None, "Package name is not a valid Android package ID."
        )

    result = _shell(
        adb,
        "cmd",
        "package",
        "resolve-activity",
        "--brief",
        "--user",
        "0",
        "-a",
        "android.intent.action.MAIN",
        "-c",
        "android.intent.category.LAUNCHER",
        package,
        timeout=15,
    )
    match = _COMPONENT.search(result.stdout)
    if result.returncode == 0 and match and match.group("package") == package:
        activity = match.group("activity")
        if activity.startswith("."):
            activity = package + activity
        elif "." not in activity:
            activity = package + "." + activity
        return ComponentResolution("supported", f"{package}/{activity}")

    return ComponentResolution(
        "unsupported",
        None,
        "No launch activity is available for this app.",
    )


def resolve_launch_component(adb, package_id: str) -> str | None:
    """Return a selected package's launcher component, or ``None`` if unsupported."""
    resolution = resolve_component(adb, package_id)
    if resolution.status == "supported":
        return resolution.component
    return None


def choose_launchable_apps(
    adb,
    input_fn: Callable[[str], str] = input,
    output_fn: Callable[[str], None] = print,
) -> str | None:
    """Show installed launcher packages and return the owner's numbered choice."""
    result = _shell(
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
    if result.returncode != 0:
        output_fn("Could not list launchable apps.")
        return None

    packages: list[str] = []
    for match in _COMPONENT.finditer(result.stdout):
        package = match.group("package")
        if package not in packages:
            packages.append(package)
    if not packages:
        output_fn("No launchable apps were found.")
        return None

    visible = list(packages)
    for index, package in enumerate(visible, start=1):
        output_fn(f"{index}. App {index} — {package}")
    while True:
        choice = input_fn("Choose an app by number (or type a keyword to filter, q to cancel): ").strip()
        lowered = choice.lower()
        if lowered in {"q", "quit", "exit"}:
            return None
        if choice.isdigit() and 1 <= int(choice) <= len(visible):
            return visible[int(choice) - 1]
        if lowered == "all":
            visible = list(packages)
            for index, package in enumerate(visible, start=1):
                output_fn(f"{index}. App {index} — {package}")
            continue
        if choice and not choice.isdigit():
            filtered = [pkg for pkg in packages if lowered in pkg.lower()]
            if filtered:
                visible = filtered
                for index, package in enumerate(visible, start=1):
                    output_fn(f"{index}. App {index} — {package}")
                continue
        output_fn("Enter one of the displayed numbers.")


def _parse_thermal_status(text: str) -> int | None:
    patterns = (
        r"(?:current\s+)?thermal\s+(?:service\s+)?status\s*[:=]\s*(\d+)",
        r"mStatus\s*=\s*(\d+)",
    )
    for pattern in patterns:
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            return int(match.group(1))
    return None


def _parse_battery(text: str) -> tuple[int | None, bool | None]:
    level_match = re.search(r"^\s*level:\s*(\d+)\s*$", text, re.IGNORECASE | re.MULTILINE)
    status_match = re.search(r"^\s*status:\s*(\d+)\s*$", text, re.IGNORECASE | re.MULTILINE)
    powered_values = re.findall(
        r"^\s*(?:AC|USB|Wireless) powered:\s*(true|false)\s*$",
        text,
        re.IGNORECASE | re.MULTILINE,
    )
    level = int(level_match.group(1)) if level_match else None
    if powered_values:
        charging = any(value.lower() == "true" for value in powered_values)
    elif status_match:
        # Android BatteryManager.BATTERY_STATUS_CHARGING is 2.
        charging = int(status_match.group(1)) == 2
    else:
        charging = None
    return level, charging


def _parse_display_state(text: str) -> str | None:
    match = re.search(r"(?:mScreenState|state)\s*[=:]\s*(ON|OFF)", text, re.IGNORECASE)
    if match:
        return match.group(1).upper()
    return None


def collect_environment(adb) -> EnvironmentMetadata:
    """Collect best-effort thermal, battery, charging, display, and build context."""
    thermal = _shell(adb, "dumpsys", "thermalservice", timeout=15)
    battery = _shell(adb, "dumpsys", "battery", timeout=15)
    display = _shell(adb, "dumpsys", "display", timeout=15)
    build = _shell(adb, "getprop", "ro.build.fingerprint", timeout=15)
    battery_level, charging = _parse_battery(battery.stdout)
    return EnvironmentMetadata(
        captured_at=datetime.now(timezone.utc).isoformat(),
        thermal_status=_parse_thermal_status(thermal.stdout),
        battery_level=battery_level,
        charging=charging,
        display_state=_parse_display_state(display.stdout),
        build=build.stdout.strip() or None,
    )


def _timing_sample(
    package: str, mode: str, result: CommandResult, extra_note: str = ""
) -> BenchmarkSample:
    if result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip() or "ADB command failed."
        return BenchmarkSample(package, mode, None, False, _join_notes(extra_note, detail))

    match = _TOTAL_TIME.search(result.stdout)
    if match is None:
        return BenchmarkSample(
            package,
            mode,
            None,
            False,
            _join_notes(extra_note, "Missing TotalTime; sample is invalid."),
        )
    elapsed_ms = int(match.group(1))
    if elapsed_ms == 0:
        return BenchmarkSample(
            package,
            mode,
            None,
            False,
            _join_notes(extra_note, "TotalTime was 0 ms; sample is not a valid measurement."),
        )
    return BenchmarkSample(package, mode, float(elapsed_ms), True, extra_note)


def _join_notes(*notes: str) -> str:
    return "; ".join(note for note in notes if note)


def _empty_report(
    package: str,
    mode: str,
    status: str,
    note: str,
    environment: EnvironmentMetadata | None = None,
) -> BenchmarkReport:
    environment = environment or EnvironmentMetadata(
        datetime.now(timezone.utc).isoformat(), None, None, None, None, None
    )
    return BenchmarkReport(
        package, mode, (), False, status, environment, environment,
        None, None, None, note
    )


def run_launch_benchmark(
    adb,
    package: str,
    mode: str = "cold_launch",
    samples: int = 3,
    confirm_fn: Callable[[str], bool | str] | None = None,
    output_fn: Callable[[str], None] = print,
) -> BenchmarkReport:
    """Run at least three selected-app cold-launch or warm-return samples."""
    if mode not in {"cold_launch", "warm_return"}:
        raise ValueError("mode must be 'cold_launch' or 'warm_return'")
    if samples < 3:
        raise ValueError("At least three samples are required.")
    if not _is_package_id(package):
        return _empty_report(package, mode, "unsupported", "Invalid package ID.")

    if mode == "cold_launch":
        warning = (
            "Cold launch will force-stop this selected app before each launch; "
            "unsaved in-app state may be lost. Continue?"
        )
        output_fn(warning)
        if confirm_fn is None:
            answer = input("Continue cold launch? [y/N] ")
            confirmed = answer.strip().lower() in {"y", "yes"}
        else:
            answer = confirm_fn(warning)
            confirmed = answer is True or (
                isinstance(answer, str) and answer.strip().lower() in {"y", "yes"}
            )
        if not confirmed:
            return _empty_report(package, mode, "cancelled", "Owner declined cold launch.")

    resolution = resolve_component(adb, package)
    if resolution.status != "supported" or resolution.component is None:
        return _empty_report(package, mode, "unsupported", resolution.reason)

    environment_before = collect_environment(adb)
    recorded: list[BenchmarkSample] = []

    if mode == "warm_return":
        initial = _shell(adb, "am", "start", "-n", resolution.component, timeout=30)
        initial_ok = initial.returncode == 0
        initial_note = (
            "" if initial_ok else
            (initial.stderr.strip() or initial.stdout.strip() or "Could not open app before warm samples.")
        )
        for _ in range(samples):
            if not initial_ok:
                recorded.append(BenchmarkSample(package, mode, None, False, initial_note))
                continue
            home = _shell(adb, "input", "keyevent", "KEYCODE_HOME", timeout=15)
            if home.returncode != 0:
                detail = home.stderr.strip() or home.stdout.strip() or "Could not return to Home."
                recorded.append(BenchmarkSample(package, mode, None, False, detail))
                continue
            started = _shell(
                adb,
                "am", "start", "-W", "-n", resolution.component, timeout=30
            )
            recorded.append(_timing_sample(package, mode, started))
    else:
        for _ in range(samples):
            stopped = _shell(adb, "am", "force-stop", package, timeout=15)
            if stopped.returncode != 0:
                detail = stopped.stderr.strip() or stopped.stdout.strip() or "Could not force-stop selected app."
                recorded.append(BenchmarkSample(package, mode, None, False, detail))
                continue
            started = _shell(
                adb,
                "am", "start", "-W", "-n", resolution.component, timeout=30
            )
            recorded.append(_timing_sample(package, mode, started))

    environment_after = collect_environment(adb)
    recorded = [
        replace(
            sample,
            thermal_status=environment_before.thermal_status,
            battery_level=environment_before.battery_level,
            charging=environment_before.charging,
        )
        for sample in recorded
    ]
    contaminated = any(
        status is not None and status >= 2
        for status in (
            environment_before.thermal_status,
            environment_after.thermal_status,
        )
    )
    timed_values = [
        sample.value_ms
        for sample in recorded
        if sample.valid and sample.value_ms is not None
    ]
    if contaminated:
        recorded = [
            replace(
                sample,
                valid=False,
                note=_join_notes(
                    sample.note,
                    "Thermal status was 2 or higher; sample is inconclusive.",
                ),
            )
            for sample in recorded
        ]
        status = "inconclusive"
        note = "Thermal status was 2 or higher; timing samples are retained but inconclusive."
    elif timed_values:
        status = "complete"
        note = ""
    else:
        status = "inconclusive"
        note = "No valid launch timing samples were recorded."

    return BenchmarkReport(
        app_id=package,
        mode=mode,
        samples=tuple(recorded),
        valid=bool(timed_values) and not contaminated,
        status=status,
        environment_before=environment_before,
        environment_after=environment_after,
        median_ms=statistics.median(timed_values) if timed_values else None,
        min_ms=min(timed_values) if timed_values else None,
        max_ms=max(timed_values) if timed_values else None,
        note=note,
    )


def run_cold_launch_samples(
    adb,
    package_id: str,
    samples: int = 3,
    confirm_fn: Callable[[str], bool | str] | None = None,
    output_fn: Callable[[str], None] = print,
) -> list[BenchmarkSample]:
    """Return all selected-app cold samples, including invalid attempts.

    The default path prompts for consent before any ``am force-stop`` command.
    """
    report = run_launch_benchmark(
        adb,
        package_id,
        mode="cold_launch",
        samples=samples,
        confirm_fn=confirm_fn,
        output_fn=output_fn,
    )
    return list(report.samples)


def run_warm_return_samples(
    adb,
    package_id: str,
    samples: int = 3,
) -> list[BenchmarkSample]:
    """Return all selected-app warm-return samples, including failures."""
    report = run_launch_benchmark(
        adb, package_id, mode="warm_return", samples=samples
    )
    return list(report.samples)


def _parse_gfxinfo_stats(text: str) -> FrameStats:
    """Parse ``dumpsys gfxinfo`` summary output without inventing missing metrics."""
    frames_match = re.search(
        r"^\s*Total frames rendered:\s*(\d+)\s*$", text, re.IGNORECASE | re.MULTILINE
    )
    if not frames_match:
        return FrameStats(
            False, None, None, None, {}, "unavailable",
            "Total frames rendered was missing or malformed.",
        )

    frames = int(frames_match.group(1))
    janky_match = re.search(
        r"^\s*Janky frames:\s*(\d+)(?:\s*\(\s*([\d.]+)\s*%\s*\))?\s*$",
        text,
        re.IGNORECASE | re.MULTILINE,
    )
    janky_frames = int(janky_match.group(1)) if janky_match else None
    if frames == 0:
        janky_pct = None
        status = "insufficient interaction"
        reason = "No frames were recorded; interact with the app and retry."
    else:
        janky_pct = (
            float(janky_match.group(2))
            if janky_match and janky_match.group(2) is not None
            else (
                janky_frames * 100.0 / frames
                if janky_frames is not None
                else None
            )
        )
        status = "measured" if frames >= 30 else "insufficient interaction"
        reason = "" if frames >= 30 else "Fewer than 30 frames were recorded."

    percentiles: dict[int, float] = {}
    for match in re.finditer(
        r"^\s*(50|90|95|99)th percentile:\s*([\d.]+)\s*ms\s*$",
        text,
        re.IGNORECASE | re.MULTILINE,
    ):
        percentiles[int(match.group(1))] = float(match.group(2))
    return FrameStats(
        available=True,
        frames=frames,
        janky_frames=janky_frames,
        janky_pct=janky_pct,
        percentiles_ms=percentiles,
        status=status,
        reason=reason,
    )


def parse_gfxinfo(output: str) -> dict:
    """Parse gfxinfo output into a stable, JSON-friendly metrics dictionary."""
    stats = _parse_gfxinfo_stats(output)
    return {
        "available": stats.available,
        "frames": stats.frames,
        "janky_frames": stats.janky_frames,
        "janky_pct": stats.janky_pct,
        "percentiles_ms": dict(stats.percentiles_ms),
        "p90_ms": stats.p90_ms,
        "status": stats.status,
        "reason": stats.reason,
    }


def measure_interactive_frames(
    adb,
    package: str,
    input_fn: Callable[[str], str] = input,
    output_fn: Callable[[str], None] = print,
    seconds: int = 10,
) -> FrameStats:
    """Ask the owner to interact normally and read gfxinfo; never synthesize touches."""
    if not _is_package_id(package):
        return FrameStats(False, None, None, None, {}, "unavailable", "Invalid package ID.")
    resolution = resolve_component(adb, package)
    if resolution.status != "supported" or resolution.component is None:
        return FrameStats(
            False, None, None, None, {}, "unavailable", resolution.reason
        )

    while True:
        opened = _shell(adb, "am", "start", "-n", resolution.component, timeout=30)
        if opened.returncode != 0:
            detail = opened.stderr.strip() or opened.stdout.strip() or "Could not open selected app."
            return FrameStats(False, None, None, None, {}, "unavailable", detail)
        environment_before = collect_environment(adb)
        reset = _shell(adb, "dumpsys", "gfxinfo", package, "reset", timeout=15)
        if reset.returncode != 0:
            detail = reset.stderr.strip() or reset.stdout.strip() or "gfxinfo reset was unavailable."
            return FrameStats(False, None, None, None, {}, "unavailable", detail)

        prompt = (
            f"Scroll normally for {seconds} seconds in the selected app, then press Enter. "
            "Redmi Pulse will not tap or scroll for you."
        )
        output_fn(prompt)
        input_fn(prompt)
        raw = _shell(adb, "dumpsys", "gfxinfo", package, timeout=15)
        environment_after = collect_environment(adb)
        if raw.returncode != 0:
            detail = raw.stderr.strip() or raw.stdout.strip() or "Could not read gfxinfo."
            return FrameStats(
                False, None, None, None, {}, "unavailable", detail,
                environment_before, environment_after,
            )
        stats = _parse_gfxinfo_stats(raw.stdout)
        stats = FrameStats(
            stats.available,
            stats.frames,
            stats.janky_frames,
            stats.janky_pct,
            stats.percentiles_ms,
            stats.status,
            stats.reason,
            environment_before,
            environment_after,
        )
        contaminated = any(
            status is not None and status >= 2
            for status in (
                environment_before.thermal_status,
                environment_after.thermal_status,
            )
        )
        if contaminated:
            stats = FrameStats(
                stats.available,
                stats.frames,
                stats.janky_frames,
                stats.janky_pct,
                stats.percentiles_ms,
                "inconclusive",
                "Thermal status was 2 or higher; raw frame statistics are retained.",
                environment_before,
                environment_after,
            )
        if stats.frames is None or stats.frames >= 30:
            return stats
        answer = input_fn(
            "Fewer than 30 frames were recorded. Navigate to a scrollable screen, "
            "then retry? [y/N] "
        )
        if not isinstance(answer, str) or answer.strip().lower() not in {"y", "yes"}:
            return stats


def collect_interactive_frames(
    adb,
    package_id: str,
    input_fn: Callable[[str], str],
    output_fn: Callable[[str], None],
    seconds: int = 10,
) -> BenchmarkSample:
    """Measure owner-performed scrolling and return a shared benchmark sample."""
    stats = measure_interactive_frames(
        adb,
        package_id,
        input_fn=input_fn,
        output_fn=output_fn,
        seconds=seconds,
    )
    valid = (
        stats.available
        and stats.status == "measured"
        and stats.frames is not None
        and stats.frames >= 30
        and stats.p90_ms is not None
    )
    notes = []
    if stats.frames is not None:
        notes.append(f"{stats.frames} frames")
    if stats.janky_frames is not None:
        notes.append(f"{stats.janky_frames} janky frames")
    if stats.janky_pct is not None:
        notes.append(f"{stats.janky_pct:.2f}% janky")
    if stats.p90_ms is not None:
        notes.append(f"p90 {stats.p90_ms:.2f} ms")
    if stats.reason:
        notes.append(stats.reason)
    if not valid and not notes:
        notes.append("Interactive frame measurement unavailable.")
    return BenchmarkSample(
        app_id=package_id,
        mode="interactive_frames",
        value_ms=stats.p90_ms,
        valid=valid,
        note="; ".join(notes),
        thermal_status=(
            stats.environment_before.thermal_status
            if stats.environment_before is not None
            else None
        ),
        battery_level=(
            stats.environment_before.battery_level
            if stats.environment_before is not None
            else None
        ),
        charging=(
            stats.environment_before.charging
            if stats.environment_before is not None
            else None
        ),
    )


def _parse_vmstat_uptime(text: str) -> tuple[int | None, int | None, float | None]:
    pin = re.search(r"^\s*pswpin\s+(\d+)\s*$", text, re.MULTILINE)
    pout = re.search(r"^\s*pswpout\s+(\d+)\s*$", text, re.MULTILINE)
    up = re.search(r"^\s*(\d+(?:\.\d+)?)\s+\d+(?:\.\d+)?\s*$", text, re.MULTILINE)
    return (
        int(pin.group(1)) if pin else None,
        int(pout.group(1)) if pout else None,
        float(up.group(1)) if up else None,
    )


def measure_swap_rate(adb, seconds: int = 15) -> dict[str, float | bool | str | None]:
    """Measure live zRAM swap-in and swap-out rates (GiB/h) via /proc/vmstat."""
    if not isinstance(seconds, int) or not 1 <= seconds <= 120:
        raise ValueError("seconds must be an integer between 1 and 120.")
    cmd = (
        f"grep -E '^pswp(in|out)' /proc/vmstat; cat /proc/uptime; "
        f"sleep {seconds}; echo SEP; "
        f"grep -E '^pswp(in|out)' /proc/vmstat; cat /proc/uptime"
    )
    res = _shell(adb, cmd, timeout=seconds + 15)
    if res.returncode != 0 or "SEP" not in res.stdout:
        return {
            "available": False,
            "swap_in_gib_h": None,
            "swap_out_gib_h": None,
            "dt_seconds": None,
            "reason": res.stderr.strip() or "Could not read /proc/vmstat swap counters.",
        }
    before_blk, after_blk = res.stdout.split("SEP", 1)
    i1, o1, u1 = _parse_vmstat_uptime(before_blk)
    i2, o2, u2 = _parse_vmstat_uptime(after_blk)
    if None in (i1, o1, u1, i2, o2, u2):
        return {
            "available": False,
            "swap_in_gib_h": None,
            "swap_out_gib_h": None,
            "dt_seconds": None,
            "reason": "Missing pswpin/pswpout or /proc/uptime counters.",
        }
    dt = u2 - u1
    if dt <= 0.5:
        return {
            "available": False,
            "swap_in_gib_h": None,
            "swap_out_gib_h": None,
            "dt_seconds": dt,
            "reason": "Elapsed uptime window was too short.",
        }
    page_bytes = 4096.0
    gib = float(2**30)
    hours = dt / 3600.0
    swap_in = round(((i2 - i1) * page_bytes / gib) / hours, 3)
    swap_out = round(((o2 - o1) * page_bytes / gib) / hours, 3)
    return {
        "available": True,
        "swap_in_gib_h": swap_in,
        "swap_out_gib_h": swap_out,
        "dt_seconds": round(dt, 2),
        "reason": "",
    }
