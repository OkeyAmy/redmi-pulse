"""Plain-language local report rendering with privacy filtering."""

from __future__ import annotations

import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .models import BenchmarkSample, Device, Observation

SERIAL_RE = re.compile(r"(?<![A-Za-z0-9])[A-Fa-f0-9]{12,}(?![A-Za-z0-9])")


def redact(text: str) -> str:
    """Mask long hardware identifiers before they enter a shareable report."""
    return SERIAL_RE.sub(lambda match: "…" + match.group(0)[-5:], text)


def _observed_value(observations: list[Observation], key: str) -> str | None:
    for item in observations:
        if item.key == key and item.status == "observed" and item.value:
            return item.value
    return None


def render_scan_report(device: Device, observations: list[Observation]) -> str:
    """Render observations as a concise Markdown report."""
    title = device.model or _observed_value(observations, "identity.model") or "Android phone"
    android_release = (
        device.android_release
        or _observed_value(observations, "identity.android_release")
        or "Unknown"
    )
    build = device.build or _observed_value(observations, "identity.build") or "Unknown"
    lines = [
        "# Redmi Pulse phone check-up",
        "",
        f"- **Device:** {redact(title)}",
        f"- **Android:** {redact(android_release)}",
        f"- **Build:** {redact(build)}",
        f"- **Device ID:** {device.masked_serial}",
        f"- **Collected (UTC):** {datetime.now(timezone.utc).isoformat(timespec='seconds')}",
        "",
        "> This report is local to this computer. Unknown means the phone did not expose a",
        "> reliable value; it does not mean zero.",
        "",
    ]
    headings = {
        "observed": "## What we saw",
        "likely": "## What may be happening",
        "unknown": "## What we could not check",
    }
    for status in ("observed", "likely", "unknown"):
        selected = [item for item in observations if item.status == status]
        if not selected:
            continue
        lines.extend([headings[status], ""])
        for item in selected:
            lines.append(f"- **{redact(item.title)}:** {redact(item.value)}")
            lines.append(f"  {redact(item.explanation)}")
            if item.recommendation:
                lines.append(f"  Recommendation: {redact(item.recommendation)}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def render_benchmark_report(
    device: Device,
    samples: list[BenchmarkSample],
    context: dict[str, Any] | None = None,
) -> str:
    """Render raw samples and validity notes without manufacturing a verdict."""
    context = context or {}
    lines = [
        "# Redmi Pulse benchmark",
        "",
        f"- **Device:** {redact(device.model or 'Android phone')}",
        f"- **Device ID:** {device.masked_serial}",
        f"- **Thermal status:** {context.get('thermal_status', 'Unknown')}",
        f"- **Battery / charging:** {context.get('battery_level', 'Unknown')}% / "
        f"{context.get('charging', 'Unknown')}",
        "",
        "| App | Test | Result (ms) | Valid | Note |",
        "|---|---|---:|:---:|---|",
    ]
    for sample in samples:
        value = "—" if sample.value_ms is None else f"{sample.value_ms:.0f}"
        lines.append(
            f"| {redact(sample.app_id)} | {redact(sample.mode)} | {value} | "
            f"{'yes' if sample.valid else 'no'} | {redact(sample.note)} |"
        )
    lines.extend(
        [
            "",
            "A single result is not proof of a speed-up. Compare repeated samples under",
            "similar thermal, battery, display, and background conditions.",
        ]
    )
    return "\n".join(lines) + "\n"


def local_data_dir(home: Path | None = None) -> Path:
    """Return the local, per-user Redmi Pulse data directory."""
    base = Path.home() if home is None else home
    return base / ".redmi-pulse"


def save_local_report(content: str, kind: str = "scan", root: Path | None = None) -> Path:
    """Atomically save a report under the user's local data directory."""
    base = local_data_dir() if root is None else root
    report_dir = base / "reports"
    report_dir.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
        try:
            report_dir.chmod(0o700)
        except OSError:
            pass
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    destination = report_dir / f"{kind}-{stamp}.md"
    fd, temp_name = tempfile.mkstemp(prefix=".redmi-pulse-", dir=report_dir, text=True)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_name, destination)
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)
    return destination


def load_latest_report(root: Path | None = None) -> tuple[Path, str] | None:
    """Return the newest local Markdown report without connecting to a phone."""
    base = local_data_dir() if root is None else root
    report_dir = base / "reports"
    candidates = sorted(report_dir.glob("*.md"), key=lambda path: path.stat().st_mtime)
    if not candidates:
        return None
    latest = candidates[-1]
    return latest, latest.read_text(encoding="utf-8")


def save_private_json(payload: dict[str, Any], name: str, root: Path | None = None) -> Path:
    """Atomically save internal state locally; this is never an upload path."""
    base = local_data_dir() if root is None else root
    base.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
        try:
            base.chmod(0o700)
        except OSError:
            pass
    destination = base / name
    fd, temp_name = tempfile.mkstemp(prefix=".redmi-pulse-", dir=base, text=True)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(payload, stream, indent=2, ensure_ascii=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_name, destination)
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)
    return destination
