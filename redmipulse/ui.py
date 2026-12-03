"""Plain-language terminal presentation and input helpers."""

from __future__ import annotations

import os
import sys
from collections.abc import Callable, Sequence
from typing import TextIO

from .models import Device

InputFn = Callable[[str], str]
OutputFn = Callable[[str], None]


def use_color(stream: TextIO | None = None, environ: dict[str, str] | None = None) -> bool:
    """Return whether ANSI colors are appropriate for this terminal."""
    env = os.environ if environ is None else environ
    target = sys.stdout if stream is None else stream
    return bool(getattr(target, "isatty", lambda: False)()) and "NO_COLOR" not in env


def colorize(text: str, code: str, enabled: bool) -> str:
    """Wrap a string in ANSI color only when the caller enables it."""
    if not enabled:
        return text
    return f"\033[{code}m{text}\033[0m"


def render_header(color: bool = False) -> str:
    """Render the approved compact phone-checkup header."""
    title = colorize("REDMI PULSE", "36;1", color)
    subtitle = colorize("A simple phone check-up", "90", color)
    return "\n".join(
        (
            f"╭────────────────────────────────────────────╮",
            f"│ {title:<42} │",
            f"│ {subtitle:<42} │",
            "╰────────────────────────────────────────────╯",
            "A community tool — not an official Xiaomi app.",
            "I only look first. I ask before changing anything.",
            "No apps uninstalled. No data erased. No surprise reboot.",
        )
    )


def render_device_list(devices: Sequence[Device], color: bool = False) -> str:
    """Render every device without exposing its full serial number."""
    lines = ["Which phone do you want to check?"]
    for index, device in enumerate(devices, start=1):
        state = {
            "device": "connected",
            "unauthorized": "needs permission",
            "offline": "offline",
        }.get(device.state, device.state)
        name = device.model or "Android phone"
        transport = device.transport.upper()
        lines.append(
            f"  {index}  {name} — {state} ({transport}, {device.masked_serial})"
        )
    return "\n".join(lines)


def choose_index(
    count: int,
    input_fn: InputFn = input,
    output_fn: OutputFn = print,
) -> int | None:
    """Ask for a numbered choice; return a zero-based index or None on cancel."""
    if count <= 0:
        return None
    while True:
        try:
            answer = input_fn(f"Type a number from 1 to {count} (or q to quit): ").strip()
        except (EOFError, KeyboardInterrupt):
            output_fn("Cancelled; no device was changed.")
            return None
        if answer.lower() in {"q", "quit", "exit"}:
            return None
        if answer.isdigit() and 1 <= int(answer) <= count:
            return int(answer) - 1
        output_fn(f"Please enter a number from 1 to {count}, or q to quit.")


def confirm(prompt: str, input_fn: InputFn = input, output_fn: OutputFn = print) -> bool:
    """Require an explicit yes; all other responses decline."""
    try:
        answer = input_fn(f"{prompt} [y/N]: ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        output_fn("Cancelled; no change was made.")
        return False
    return answer in {"y", "yes"}
