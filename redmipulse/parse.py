"""Parsers for ADB's host-side output."""

from __future__ import annotations

import re

from .models import Device

_TCP_SERIAL = re.compile(r"^.+:\d+$")


def parse_devices(text: str) -> list[Device]:
    """Parse ``adb devices -l`` output without emitting or masking identifiers."""
    devices: list[Device] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.lower().startswith("list of devices attached"):
            continue
        fields = stripped.split()
        if len(fields) < 2:
            continue

        serial, state = fields[:2]
        # ADB state is a single token in the supported devices output.
        attributes: dict[str, str] = {}
        usb = False
        for field in fields[2:]:
            if field.startswith("usb:"):
                usb = True
            elif ":" in field:
                key, value = field.split(":", 1)
                if key in {"model", "product", "device", "transport_id"}:
                    attributes[key] = value

        if usb:
            transport = "usb"
        elif _TCP_SERIAL.fullmatch(serial):
            transport = "tcpip"
        else:
            transport = "unknown"

        devices.append(
            Device(
                serial=serial,
                state=state,
                model=attributes.get("model"),
                transport=transport,
            )
        )
    return devices
