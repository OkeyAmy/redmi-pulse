"""Shared immutable data models for the Redmi Pulse CLI.

These are deliberately small value objects. Device output parsers, scanners,
benchmarks, and actions exchange these rather than unstructured dictionaries.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class Device:
    """One row returned by ``adb devices -l``."""

    serial: str
    state: str
    model: str | None = None
    android_release: str | None = None
    build: str | None = None
    transport: str = "unknown"

    @property
    def ready(self) -> bool:
        """Only fully authorized ADB devices may receive shell commands."""
        return self.state == "device"

    @property
    def masked_serial(self) -> str:
        """Return a short serial suffix suitable for terminal/report display."""
        if len(self.serial) <= 5:
            return "…" + self.serial[-2:]
        return "…" + self.serial[-5:]


@dataclass(frozen=True)
class CommandResult:
    """Result of one host-side ADB process invocation."""

    args: tuple[str, ...]
    returncode: int
    stdout: str
    stderr: str
    duration_ms: int


@dataclass(frozen=True)
class Observation:
    """A plain-language scan result with explicit confidence and provenance."""

    key: str
    title: str
    status: str
    value: str
    explanation: str
    evidence: tuple[str, ...] = ()
    recommendation: str | None = None


@dataclass(frozen=True)
class BenchmarkSample:
    """One launch or interactive-frame observation."""

    app_id: str
    mode: str
    value_ms: float | None
    valid: bool
    note: str = ""
    thermal_status: int | None = None
    battery_level: int | None = None
    charging: bool | None = None


@dataclass(frozen=True)
class ActionResult:
    """Outcome of an explicitly confirmed setting action."""

    action_id: str
    applied: bool
    verified: bool
    old_value: Any = None
    new_value: Any = None
    message: str = ""
    undo_id: str | None = None


@dataclass(frozen=True)
class DeviceContext:
    """Collected device facts passed to capability checks and action preconditions."""

    device: Device
    observations: tuple[Observation, ...] = ()
    capabilities: dict[str, Any] = field(default_factory=dict)
