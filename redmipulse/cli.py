"""Command-line entry point for Redmi Pulse."""

from __future__ import annotations

import argparse
from collections.abc import Sequence


SAFETY_PROMISE = (
    "No apps uninstalled. No data erased. No surprise reboot. "
    "The first scan is read-only; each change requires your approval."
)


def build_parser() -> argparse.ArgumentParser:
    """Create the top-level parser without probing ADB or a connected phone."""
    parser = argparse.ArgumentParser(
        prog="Redmi Pulse",
        description="A simple, local phone check-up for Redmi/Xiaomi devices.",
        epilog=SAFETY_PROMISE,
    )
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("scan", help="check the selected phone (read-only)")
    commands.add_parser("benchmark", help="benchmark apps you choose")
    commands.add_parser("undo", help="restore a previous Redmi Pulse change")
    commands.add_parser("report", help="show the latest local report")
    parser.add_argument(
        "--plain",
        action="store_true",
        help="use simple text without terminal colors",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the CLI. Device operations are added after ADB modules are available."""
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help()
        return 0
    parser.error(
        "device commands are not available until the ADB connection layer is loaded"
    )
    return 2
