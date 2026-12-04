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


def render_section(title: str, color: bool = False) -> str:
    """Render a compact section header."""
    line = "─" * max(len(title) + 4, 36)
    heading = colorize(title, "1;36", color)
    return f"\n{heading}\n{colorize(line, '90', color)}"


def render_badge(status: str, color: bool = False) -> str:
    """Render a short status badge."""
    mapping = {
        "observed": ("[OK]", "32"),
        "likely": ("[TIP]", "33"),
        "unknown": ("[?]", "90"),
    }
    label, code = mapping.get(status, (f"[{status}]", "0"))
    return colorize(label, code, color)


def render_diagnosis_card(findings: Sequence[str], color: bool = False) -> str:
    """Render plain-English takeaways right after a phone scan."""
    header = colorize("What may be slowing this phone down:", "1;33", color)
    lines = [header]
    for item in findings:
        bullet = colorize("•", "33", color)
        lines.append(f"  {bullet} {item}")
    return "\n".join(lines)


def choose_from_list(
    items: Sequence[Any],
    label_fn: Callable[[Any], str] = str,
    *,
    prompt: str = "Type a number, search keyword, or q to cancel: ",
    allow_filter: bool = True,
    input_fn: InputFn = input,
    output_fn: OutputFn = print,
) -> Any | None:
    """Display a numbered list with optional live keyword filtering."""
    if not items:
        return None
    visible = list(items)
    while True:
        for index, item in enumerate(visible, start=1):
            output_fn(f"  {index}  {label_fn(item)}")
        try:
            answer = input_fn(prompt).strip()
        except (EOFError, KeyboardInterrupt):
            output_fn("Cancelled.")
            return None
        lowered = answer.lower()
        if lowered in {"q", "quit", "exit", ""}:
            return None
        if answer.isdigit() and 1 <= int(answer) <= len(visible):
            return visible[int(answer) - 1]
        if allow_filter:
            if lowered == "all":
                visible = list(items)
                continue
            filtered = [item for item in items if lowered in label_fn(item).lower()]
            if filtered:
                visible = filtered
                output_fn(f"Filtered to {len(visible)} match(es) (type 'all' to show all):")
                continue
            output_fn(f"No matches for '{answer}'. Enter a number or 'all'.")
            continue
        output_fn(f"Please enter a number from 1 to {len(visible)}, or q to cancel.")
