"""Read-only device probes and parsers for common Android diagnostics."""

from __future__ import annotations

import re
from typing import Any
from .adb import AdbClient, AdbError
from .models import Device, Observation

_MEMINFO_NAMES = {
    "MemTotal": "mem_total_mib",
    "MemAvailable": "mem_available_mib",
    "SwapTotal": "swap_total_mib",
    "SwapFree": "swap_free_mib",
}


def parse_meminfo(text: str) -> dict[str, float | None]:
    """Parse selected /proc/meminfo values, converting kB to MiB."""
    raw: dict[str, float | None] = {key: None for key in _MEMINFO_NAMES.values()}
    for line in text.splitlines():
        match = re.match(r"^\s*(MemTotal|MemAvailable|SwapTotal|SwapFree):\s*(\d+)\s+kB\b", line)
        if match:
            raw[_MEMINFO_NAMES[match.group(1)]] = int(match.group(2)) / 1024
    return raw


def parse_thermal(text: str) -> dict[str, Any]:
    """Preserve Android's framework thermal status, cached sensors, and live HAL readings."""
    status_match = re.search(
        r"^\s*(?:Current\s+)?Thermal\s+Status\s*:\s*(-?\d+)\s*$",
        text,
        flags=re.IGNORECASE | re.MULTILINE,
    )
    temperatures: dict[str, float] = {}
    cached_temperatures: dict[str, float] = {}
    hal_temperatures: dict[str, float] = {}
    hal_statuses: list[int] = []
    section = "default"

    for line in text.splitlines():
        lowered = line.strip().lower()
        if lowered.startswith("cached temperatures:"):
            section = "cached"
            continue
        if lowered.startswith("current temperatures from hal:"):
            section = "hal"
            continue
        if lowered.startswith("current cooling devices") or lowered.startswith("temperature static thresholds"):
            section = "other"
            continue

        sensor_match = re.search(
            r"Sensor\s+Name\s*:\s*([^,\n]+).*?\bValue\s*:\s*(-?\d+(?:\.\d+)?)",
            line,
            flags=re.IGNORECASE,
        )
        if sensor_match:
            name = sensor_match.group(1).strip()
            value = float(sensor_match.group(2))
            temperatures[name] = value
            if section == "hal":
                hal_temperatures[name] = value
            elif section == "cached":
                cached_temperatures[name] = value

        for block in re.findall(r"(?:ThermalSensor|Temperature)\{([^}]+)\}", line):
            name_match = re.search(r"\bmName\s*=\s*['\"]?([^,'\"}\s]+)", block)
            value_match = re.search(r"\bmValue\s*=\s*(-?\d+(?:\.\d+)?)", block)
            status_item = re.search(r"\bmStatus\s*=\s*(-?\d+)", block)
            if name_match and value_match:
                name = name_match.group(1)
                value = float(value_match.group(1))
                temperatures[name] = value
                if section == "hal":
                    hal_temperatures[name] = value
                    if status_item:
                        hal_statuses.append(int(status_item.group(1)))
                elif section == "cached":
                    cached_temperatures[name] = value

    return {
        "status": int(status_match.group(1)) if status_match else None,
        "temperatures_c": temperatures,
        "cached_temperatures_c": cached_temperatures,
        "hal_temperatures_c": hal_temperatures,
        "hal_max_status": max(hal_statuses) if hal_statuses else None,
    }


def parse_battery(text: str) -> dict[str, bool | int | float | None]:
    """Parse the stable fields exposed by ``dumpsys battery``."""
    fields: dict[str, str] = {}
    for line in text.splitlines():
        if ":" in line:
            key, value = line.split(":", 1)
            fields[key.strip().lower()] = value.strip()

    def boolean(key: str) -> bool | None:
        value = fields.get(key)
        if value is None:
            return None
        lowered = value.lower()
        if lowered == "true":
            return True
        if lowered == "false":
            return False
        return None

    def integer(key: str) -> int | None:
        try:
            return int(fields[key])
        except (KeyError, ValueError):
            return None

    raw_temperature = integer("temperature")
    return {
        "ac_powered": boolean("ac powered"),
        "usb_powered": boolean("usb powered"),
        "wireless_powered": boolean("wireless powered"),
        "status_code": integer("status"),
        "level_pct": integer("level"),
        "temperature_c": raw_temperature / 10 if raw_temperature is not None else None,
    }


def _unknown(key: str, title: str, reason: str) -> Observation:
    return Observation(
        key=key,
        title=title,
        status="unknown",
        value="Unknown",
        explanation=reason,
    )


def _probe(adb: AdbClient, *args: str, timeout: int = 15) -> tuple[str | None, str | None]:
    try:
        result = adb.shell(*args, timeout=timeout)
    except AdbError as exc:
        return None, str(exc)
    return result.stdout, None


def _read_identity(adb: AdbClient, prop: str, key: str, title: str) -> Observation:
    output, error = _probe(adb, "getprop", prop)
    value = output.strip() if output is not None else ""
    if not value:
        reason = f"Could not read {prop}" + (f": {error}" if error else ".")
        return _unknown(key, title, reason)
    return Observation(
        key=key,
        title=title,
        status="observed",
        value=value,
        explanation="Read from the device build properties.",
        evidence=(prop,),
    )


def _memory_observations(adb: AdbClient) -> list[Observation]:
    # dumpsys meminfo is tried first as requested; /proc/meminfo supplies exact counters
    # on devices where the dumpsys summary omits them or is permission restricted.
    output, error = _probe(adb, "dumpsys", "meminfo", timeout=10)
    parsed = parse_meminfo(output or "")
    if not output or any(value is None for value in parsed.values()):
        proc_output, proc_error = _probe(adb, "cat", "/proc/meminfo", timeout=10)
        proc_values = parse_meminfo(proc_output or "")
        parsed = {
            key: value if value is not None else parsed[key]
            for key, value in proc_values.items()
        }
        error = proc_error or error

    results: list[Observation] = []
    labels = (
        ("mem_total_mib", "memory.total", "Total memory"),
        ("mem_available_mib", "memory.available", "Available memory"),
        ("swap_total_mib", "memory.swap_total", "Swap capacity"),
        ("swap_free_mib", "memory.swap_free", "Available swap"),
    )
    for field, key, title in labels:
        value = parsed[field]
        if value is None:
            reason = "This memory field was not exposed by the device."
            if error:
                reason += f" Probe detail: {error}"
            results.append(_unknown(key, title, reason))
        else:
            results.append(
                Observation(
                    key=key,
                    title=title,
                    status="observed",
                    value=f"{value:.1f} MiB",
                    explanation="Read from the device memory counters; this is not a speed score.",
                    evidence=("MemTotal/MemAvailable/SwapTotal/SwapFree",),
                )
            )
    return results


def _thermal_observation(adb: AdbClient) -> Observation:
    output, error = _probe(adb, "dumpsys", "thermalservice", timeout=10)
    parsed = parse_thermal(output or "")
    status = parsed["status"]
    hal_temps = parsed["hal_temperatures_c"]
    temperatures = hal_temps or parsed["temperatures_c"]
    hal_max_status = parsed["hal_max_status"]
    if status is None and not temperatures:
        reason = "Thermal status and sensor readings were not available."
        if error:
            reason += f" Probe detail: {error}"
        return _unknown("thermal", "Thermal state", reason)
    fragments: list[str] = []
    if status is not None:
        fragments.append(f"framework status {status}")
    if hal_max_status is not None:
        fragments.append(f"live HAL status {hal_max_status}")
    if temperatures:
        fragments.extend(
            f"{name}: {temperature:g} °C" for name, temperature in sorted(temperatures.items())
        )
    stale_mismatch = (
        status is not None
        and hal_max_status is not None
        and status >= 2
        and hal_max_status <= 1
    )
    obs_status = "likely" if stale_mismatch else "observed"
    explanation = (
        "Framework thermal status is elevated above live HAL sensor status (stale cached sensor), "
        "which can trigger thermal throttling and block background ART app compilation."
        if stale_mismatch
        else "Framework status and available named sensor values are shown as reported."
    )
    return Observation(
        key="thermal",
        title="Thermal state",
        status=obs_status,
        value="; ".join(fragments),
        explanation=explanation,
        evidence=("dumpsys thermalservice",),
    )


def _battery_observation(adb: AdbClient) -> Observation:
    output, error = _probe(adb, "dumpsys", "battery", timeout=10)
    parsed = parse_battery(output or "")
    available = {key: value for key, value in parsed.items() if value is not None}
    if not available:
        reason = "Battery level, charging state, and temperature were not available."
        if error:
            reason += f" Probe detail: {error}"
        return _unknown("battery", "Battery and charging", reason)

    values = []
    for key, label in (
        ("level_pct", "level"),
        ("ac_powered", "AC"),
        ("usb_powered", "USB"),
        ("wireless_powered", "wireless"),
        ("status_code", "status code"),
        ("temperature_c", "temperature °C"),
    ):
        value = parsed[key]
        if value is not None:
            values.append(f"{label}: {value}")
    return Observation(
        key="battery",
        title="Battery and charging",
        status="observed",
        value="; ".join(values),
        explanation="Battery fields are presented only when the device reports them.",
        evidence=("dumpsys battery",),
    )


def _storage_observation(adb: AdbClient) -> Observation:
    output, error = _probe(adb, "df", "/data", timeout=10)
    if output:
        for line in output.splitlines()[1:]:
            columns = line.split()
            mount = columns[-1] if columns else ""
            if len(columns) >= 5 and (mount == "/data" or mount.startswith("/data/")):
                used = next((column for column in columns if column.endswith("%")), None)
                if used:
                    return Observation(
                        key="storage.data",
                        title="Data storage usage",
                        status="observed",
                        value=f"{used} used",
                        explanation="Filesystem usage is capacity context, not a filesystem health check.",
                        evidence=("df /data",),
                    )
    reason = "The /data filesystem usage could not be read."
    if error:
        reason += f" Probe detail: {error}"
    return _unknown("storage.data", "Data storage usage", reason)


def _parse_rate(text: str | None) -> float | None:
    if text is None:
        return None
    match = re.search(r"-?\d+(?:\.\d+)?", text.strip())
    if not match:
        return None
    value = float(match.group(0))
    return value if value > 0 else None


def _active_refresh_rate(text: str | None) -> float | None:
    if text is None:
        return None
    match = re.search(
        r"renderFrameRate\s*(?:[=:]\s*|\s+)(-?\d+(?:\.\d+)?)",
        text,
        flags=re.IGNORECASE,
    )
    if not match:
        return None
    value = float(match.group(1))
    return value if value > 0 else None


def parse_supported_refresh_rates(text: str | None) -> tuple[int, ...]:
    """Extract sorted unique positive integer refresh rates from ``dumpsys display``."""
    if not text:
        return ()
    rates: set[int] = set()
    bracket_match = re.search(r"supportedRefreshRates\s*\[([^\]]+)\]", text)
    if bracket_match:
        for num in re.findall(r"\d+(?:\.\d+)?", bracket_match.group(1)):
            rounded = round(float(num))
            if 30 <= rounded <= 240:
                rates.add(rounded)
    for num in re.findall(r"\bfps\s*=\s*(\d+(?:\.\d+)?)", text):
        rounded = round(float(num))
        if 30 <= rounded <= 240:
            rates.add(rounded)
    return tuple(sorted(rates))


def _extract_active_display_votes(text: str | None) -> str:
    """Return only the current DisplayModeDirector votes block, not historical vote logs."""
    if not text:
        return ""
    lines = text.splitlines()
    start_idx: int | None = None
    for idx, line in enumerate(lines):
        if line.strip() == "mVotesByDisplay:":
            start_idx = idx
    if start_idx is None:
        for idx, line in enumerate(lines):
            if line.strip() == "mVotes:":
                start_idx = idx
    if start_idx is None:
        return ""

    base_indent = len(lines[start_idx]) - len(lines[start_idx].lstrip())
    collected = [lines[start_idx]]
    for line in lines[start_idx + 1 :]:
        if line.strip() and (len(line) - len(line.lstrip())) <= base_indent:
            break
        collected.append(line)
    return "\n".join(collected)


def _display_observation(adb: AdbClient) -> Observation:
    minimum, min_error = _probe(adb, "settings", "get", "system", "min_refresh_rate")
    peak, peak_error = _probe(adb, "settings", "get", "system", "peak_refresh_rate")
    miui_rate_raw, _ = _probe(adb, "settings", "get", "secure", "miui_refresh_rate")
    display, display_error = _probe(adb, "dumpsys", "display", timeout=10)
    requested_min = _parse_rate(minimum)
    requested_peak = _parse_rate(peak)
    miui_rate = _parse_rate(miui_rate_raw)
    active = _active_refresh_rate(display)
    supported = parse_supported_refresh_rates(display)
    if active is None:
        reason = "The active display refresh rate was not available."
        detail = display_error or min_error or peak_error
        if detail:
            reason += f" Probe detail: {detail}"
        return _unknown("display.refresh_rate", "Display refresh rate", reason)

    requests = [rate for rate in (requested_min, requested_peak) if rate is not None]
    mismatch = bool(requests and max(requests) > active)
    under_max = bool(supported and max(supported) > round(active))
    active_votes = _extract_active_display_votes(display)
    thermal_cap_vote = "PRIORITY_THERMAL_LIMIT_REFRESH_RATE" in active_votes
    app_60_vote = "PRIORITY_APP_REQUEST_RENDER_FRAME_RATE_RANGE" in active_votes
    requested_text = ", ".join(f"{rate:g} Hz" for rate in requests) or "not reported"
    miui_part = f"; miui_refresh_rate: {miui_rate:g} Hz" if miui_rate is not None else ""
    supported_part = (
        f"; supported: {'/'.join(str(r) for r in supported)} Hz" if supported else ""
    )
    vote_notes: list[str] = []
    if thermal_cap_vote:
        vote_notes.append("thermal limit vote active")
    if app_60_vote:
        vote_notes.append("app frame-rate vote active")
    vote_part = f" ({', '.join(vote_notes)})" if vote_notes else ""
    status = "likely" if (mismatch or under_max) else "observed"
    if mismatch and thermal_cap_vote:
        explanation = (
            "The stored refresh-rate request is higher than the active rate because a "
            "thermal limit vote capped the display; idle VRR also steps down to 60 Hz when static."
        )
    elif mismatch:
        explanation = (
            "The stored refresh-rate request is higher than the active rate; idle VRR "
            "(when static), content frame-rate matching, or vendor policy may be stepping down."
        )
    elif under_max:
        explanation = (
            f"This display supports up to {max(supported)} Hz, while the active rate is {active:g} Hz."
        )
    else:
        explanation = "Active refresh rate, supported modes, and stored requests are shown separately."
    return Observation(
        key="display.refresh_rate",
        title="Display refresh rate",
        status=status,
        value=f"requested: {requested_text}{miui_part}{supported_part}; active: {active:g} Hz{vote_part}",
        explanation=explanation,
        evidence=("settings get system min_refresh_rate", "settings get system peak_refresh_rate", "dumpsys display"),
    )


def _animation_observation(adb: AdbClient) -> Observation:
    keys = (
        "window_animation_scale",
        "transition_animation_scale",
        "animator_duration_scale",
    )
    values: list[str] = []
    for key in keys:
        out, _ = _probe(adb, "settings", "get", "global", key)
        cleaned = out.strip() if out is not None else ""
        if not cleaned:
            return _unknown("ui.animation_scales", "Window and transition animations", "Animation scale settings were not readable.")
        values.append(cleaned)
    return Observation(
        key="ui.animation_scales",
        title="Window and transition animations",
        status="observed",
        value=", ".join(values),
        explanation="Global window, transition, and animator duration scales.",
        evidence=("settings get global window_animation_scale",),
    )


def _blurs_observation(adb: AdbClient) -> Observation:
    out, _ = _probe(adb, "settings", "get", "global", "disable_window_blurs")
    cleaned = out.strip() if out is not None else ""
    if not cleaned:
        return _unknown("ui.window_blurs", "Window blur setting", "Window blur setting was not readable.")
    label = "disabled (1)" if cleaned == "1" else ("enabled (0)" if cleaned == "0" else cleaned)
    return Observation(
        key="ui.window_blurs",
        title="Window blur setting",
        status="observed",
        value=label,
        explanation="Disabling window blurs reduces GPU fill-rate load on entry-level GPUs.",
        evidence=("settings get global disable_window_blurs",),
    )


def _dexopt_observation(adb: AdbClient) -> Observation:
    out, error = _probe(adb, "dumpsys", "package", "dexopt", timeout=25)
    if not out:
        reason = "ART package compilation status could not be read."
        if error:
            reason += f" Probe detail: {error}"
        return _unknown("runtime.dexopt", "ART app compilation", reason)
    statuses = re.findall(r"\[status=([^\]]+)\]", out)
    if not statuses:
        return _unknown("runtime.dexopt", "ART app compilation", "No ART compilation records were reported.")
    verify_count = sum(1 for item in statuses if item in {"verify", "run-from-apk", "unknown"})
    compiled_count = sum(1 for item in statuses if item.startswith("speed"))
    uncompiled_heavy = verify_count > 50 and verify_count > compiled_count
    return Observation(
        key="runtime.dexopt",
        title="ART app compilation",
        status="likely" if uncompiled_heavy else "observed",
        value=f"{compiled_count} speed-compiled; {verify_count} uncompiled/verify-only",
        explanation=(
            "Many installed packages are running uncompiled (verify-only), which slows cold app launches."
            if uncompiled_heavy
            else "Summary of ahead-of-time compiled vs verify-only code entries."
        ),
        evidence=("dumpsys package dexopt",),
        recommendation="Compile hot apps with speed-profile in the fixes menu." if uncompiled_heavy else None,
    )


def collect_scan(adb: AdbClient, device: Device) -> list[Observation]:
    """Collect a bounded, read-only snapshot for an authorized selected device."""
    if not device.ready:
        raise ValueError("Only an authorized ADB device can be scanned")
    if adb.serial != device.serial:
        raise ValueError("ADB client serial does not match the selected device")

    observations = [
        _read_identity(adb, "ro.product.model", "identity.model", "Device model"),
        _read_identity(
            adb, "ro.build.version.release", "identity.android_release", "Android version"
        ),
        _read_identity(adb, "ro.build.fingerprint", "identity.build", "Build fingerprint"),
    ]
    observations.extend(_memory_observations(adb))
    observations.extend(
        (
            _thermal_observation(adb),
            _battery_observation(adb),
            _storage_observation(adb),
            _display_observation(adb),
            _animation_observation(adb),
            _blurs_observation(adb),
            _dexopt_observation(adb),
        )
    )
    return observations


def _extract_mib(observation: Observation | None) -> float | None:
    if observation is None or observation.status == "unknown":
        return None
    match = re.search(r"(\d+(?:\.\d+)?)\s*MiB", observation.value)
    return float(match.group(1)) if match else None


def summarize_diagnosis(observations: list[Observation]) -> list[str]:
    """Turn scan observations into plain-English takeaways for the user."""
    by_key = {item.key: item for item in observations}
    findings: list[str] = []

    total_mib = _extract_mib(by_key.get("memory.total"))
    avail_mib = _extract_mib(by_key.get("memory.available"))
    swap_total_mib = _extract_mib(by_key.get("memory.swap_total"))
    swap_free_mib = _extract_mib(by_key.get("memory.swap_free"))
    if total_mib is not None and total_mib <= 4600:
        findings.append(
            f"Compact RAM ({total_mib / 1024:.1f} GiB total): keeping heavy background apps restricted prevents swap thrashing."
        )
    if avail_mib is not None and avail_mib < 900:
        findings.append(
            f"Tight free memory ({avail_mib:.0f} MiB available): closing or restricting unused background apps will help responsiveness."
        )
    if swap_total_mib and swap_free_mib is not None:
        swap_used_pct = (swap_total_mib - swap_free_mib) * 100.0 / swap_total_mib
        if swap_used_pct >= 50:
            findings.append(
                f"Heavy swap pressure ({swap_used_pct:.0f}% of zRAM swap in use): apps pulled back from swap feel sluggish."
            )

    thermal = by_key.get("thermal")
    if thermal is not None and thermal.status == "likely":
        findings.append(
            "Stale thermal status reported by framework while live sensors are cooler — this can throttle UI and block background app optimization."
        )

    anim = by_key.get("ui.animation_scales")
    if anim is not None and anim.status == "observed":
        nums = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", anim.value)]
        if nums and max(nums) >= 1.0:
            findings.append(
                "System animations are at 1.0× or higher — lowering to 0.5× or 0× makes every screen feel instantly snappier."
            )

    blurs = by_key.get("ui.window_blurs")
    if blurs is not None and "enabled" in blurs.value.lower():
        findings.append(
            "Window blurs are enabled — disabling blur saves GPU fill-rate on midrange and entry-level chips."
        )

    display = by_key.get("display.refresh_rate")
    if display is not None and display.status == "likely":
        findings.append(f"Display refresh rate can be tuned ({display.value}).")

    dexopt = by_key.get("runtime.dexopt")
    if dexopt is not None and dexopt.status == "likely":
        findings.append(
            f"Many apps are uncompiled ({dexopt.value}) — compiling core & daily apps speeds up cold launches."
        )

    if not findings:
        findings.append("No obvious software bottlenecks detected in the quick scan — you can still benchmark or fine-tune individual apps.")
    return findings
