"""Atomic, privacy-conscious journal for reversible device mutations.

The journal is intentionally local. Device identity is represented by a one-way
key and a masked serial; the full serial is never written to disk or used in a
filename.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from redmipulse.models import Device, DeviceContext


class JournalError(RuntimeError):
    """Raised when the local journal cannot safely be read or written."""


@dataclass(frozen=True)
class JournalRecord:
    record_id: str
    device_key: str
    masked_serial: str
    action_id: str
    setting: str
    package: str | None
    operation: str
    old_value: Any
    new_value: Any
    timestamp: str
    restore_operation: Mapping[str, Any]
    status: str

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "JournalRecord":
        return cls(
            record_id=str(value["record_id"]),
            device_key=str(value["device_key"]),
            masked_serial=str(value["masked_serial"]),
            action_id=str(value["action_id"]),
            setting=str(value["setting"]),
            package=value.get("package"),
            operation=str(value["operation"]),
            old_value=value.get("old_value"),
            new_value=value.get("new_value"),
            timestamp=str(value["timestamp"]),
            restore_operation=dict(value["restore_operation"]),
            status=str(value["status"]),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "record_id": self.record_id,
            "device_key": self.device_key,
            "masked_serial": self.masked_serial,
            "action_id": self.action_id,
            "setting": self.setting,
            "package": self.package,
            "operation": self.operation,
            "old_value": self.old_value,
            "new_value": self.new_value,
            "timestamp": self.timestamp,
            "restore_operation": dict(self.restore_operation),
            "status": self.status,
        }


def mask_serial(serial: str) -> str:
    """Return only the short suffix used to recognize a device locally."""
    if not serial:
        return "…"
    return "…" + (serial[-5:] if len(serial) > 5 else serial[-2:])


def device_key_for(serial: str) -> str:
    """Return a stable, non-reversible identifier without persisting the serial."""
    return hashlib.sha256(serial.encode("utf-8")).hexdigest()[:20]


class LocalJournal:
    """Persist pending and completed actions as one atomically replaced JSON file.

    ``directory`` is injectable for tests. Production defaults to
    ``Path.home() / ".redmi-pulse"``.
    """

    def __init__(self, directory: str | Path | None = None):
        self.directory = Path(directory) if directory is not None else Path.home() / ".redmi-pulse"
        self.path = self.directory / "journal.json"

    def records(self) -> list[JournalRecord]:
        data = self._read()
        return [JournalRecord.from_dict(item) for item in data["records"]]

    def pending(self, device_key: str | None = None) -> list[JournalRecord]:
        """List unfinished mutations; callers should do this before starting a scan."""
        return [
            record
            for record in self.records()
            if record.status == "pending"
            and (device_key is None or record.device_key == device_key)
        ]

    def create_pending(
        self,
        *,
        device_serial: str,
        action_id: str,
        setting: str,
        package: str | None,
        operation: str,
        old_value: Any,
        new_value: Any,
        restore_operation: Mapping[str, Any],
        timestamp: str | None = None,
    ) -> JournalRecord:
        """Durably write the exact rollback data before a device mutation."""
        record = JournalRecord(
            record_id=os.urandom(16).hex(),
            device_key=device_key_for(device_serial),
            masked_serial=mask_serial(device_serial),
            action_id=action_id,
            setting=setting,
            package=package,
            operation=operation,
            old_value=old_value,
            new_value=new_value,
            timestamp=timestamp or datetime.now(timezone.utc).isoformat(),
            restore_operation=dict(restore_operation),
            status="pending",
        )
        data = self._read()
        data["records"].append(record.to_dict())
        self._write(data)
        return record

    def mark_completed(self, record_id: str) -> None:
        data = self._read()
        for item in data["records"]:
            if item.get("record_id") == record_id:
                item["status"] = "completed"
                self._write(data)
                return
        raise JournalError(f"Unknown journal record: {record_id}")

    def _read(self) -> dict[str, Any]:
        try:
            with self.path.open("r", encoding="utf-8") as journal_file:
                data = json.load(journal_file)
        except FileNotFoundError:
            return {"version": 1, "records": []}
        except (OSError, json.JSONDecodeError) as error:
            raise JournalError(f"Cannot read local action journal: {error}") from error

        if (
            not isinstance(data, dict)
            or data.get("version") != 1
            or not isinstance(data.get("records"), list)
        ):
            raise JournalError("Local action journal has an unsupported structure.")
        return data

    def _write(self, data: dict[str, Any]) -> None:
        try:
            self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            if os.name == "posix":
                self.directory.chmod(0o700)
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=self.directory,
                prefix=".journal-",
                suffix=".tmp",
                delete=False,
            ) as temporary_file:
                temporary_path = Path(temporary_file.name)
                json.dump(data, temporary_file, ensure_ascii=False, indent=2)
                temporary_file.write("\n")
                temporary_file.flush()
                os.fsync(temporary_file.fileno())
            if os.name == "posix":
                temporary_path.chmod(0o600)
            os.replace(temporary_path, self.path)
            if os.name == "posix":
                self.path.chmod(0o600)
        except (OSError, TypeError, ValueError) as error:
            try:
                temporary_path.unlink(missing_ok=True)
            except (OSError, UnboundLocalError):
                pass
            raise JournalError(f"Cannot safely write local action journal: {error}") from error


class ActionJournal(LocalJournal):
    """CLI-facing journal API with the concise names used by the command layer."""

    def __init__(self, root: str | Path | None = None):
        super().__init__(directory=root)

    def begin(
        self,
        device: Device | DeviceContext | str,
        action_id: str,
        key: str,
        old_value: Any,
        new_value: Any,
        restore_kind: str | Mapping[str, Any],
        *,
        package: str | None = None,
    ) -> JournalRecord:
        """Append a pending record before a write, without storing a full serial."""
        if isinstance(device, DeviceContext):
            serial = device.device.serial
        elif isinstance(device, Device):
            serial = device.serial
        else:
            serial = str(device)

        if isinstance(restore_kind, Mapping):
            restore_operation = dict(restore_kind)
        else:
            restore_operation = {"kind": restore_kind}
            if restore_kind == "animation_scales":
                restore_operation["keys"] = [
                    "window_animation_scale",
                    "transition_animation_scale",
                    "animator_duration_scale",
                ]
            elif restore_kind == "appop_mode":
                restore_operation["operation"] = key
        return self.create_pending(
            device_serial=serial,
            action_id=action_id,
            setting=key,
            package=package,
            operation="set",
            old_value=old_value,
            new_value=new_value,
            restore_operation=restore_operation,
        )

    def complete(self, record_id: str) -> None:
        self.mark_completed(record_id)


def pending_mutations(
    journal: LocalJournal, device_key: str | None = None
) -> list[JournalRecord]:
    """Recovery entry point for startup code; call before normal scan/fix menus."""
    return journal.pending(device_key)
