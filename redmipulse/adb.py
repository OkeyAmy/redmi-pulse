"""Safe, argument-array based access to the Android Debug Bridge executable."""

from __future__ import annotations

import re
import shutil
import subprocess
import time
from collections.abc import Callable, Sequence

from .models import CommandResult, Device


class AdbError(RuntimeError):
    """Base class for expected ADB execution failures."""


class AdbMissingError(AdbError):
    """Raised when the ADB executable cannot be found."""


class AdbTimeoutError(AdbError):
    """Raised when an ADB invocation exceeds its time limit."""


class AdbCommandError(AdbError):
    """Raised when ADB exits unsuccessfully."""

    def __init__(self, result: CommandResult):
        self.result = result
        # Do not echo stderr or the serial: either may contain private device data.
        safe_args = list(result.args)
        if "-s" in safe_args:
            serial_index = safe_args.index("-s") + 1
            if serial_index < len(safe_args):
                safe_args[serial_index] = "<selected-device>"
        super().__init__(
            f"ADB command failed with exit status {result.returncode}: "
            f"{' '.join(safe_args)}"
        )


_PACKAGE_ID = re.compile(r"^[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)+$")
_FORBIDDEN_SHELL_STARTS = {
    ("pm", "uninstall"),
    ("pm", "clear"),
}
_FORBIDDEN_SHELL_COMMANDS = {
    "fastboot",
    "format",
    "reboot",
    "rm",
    "setprop",
    "wipe",
}


def _decode_output(value: str | bytes | None) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value


def run_process(args: Sequence[str], timeout: int = 15) -> CommandResult:
    """Run one host process without invoking a shell and return its captured result."""
    if isinstance(args, (str, bytes)):
        raise TypeError("args must be a sequence of individual strings")
    command = tuple(str(arg) for arg in args)
    if not command:
        raise ValueError("args must contain an executable")

    started = time.monotonic()
    try:
        completed = subprocess.run(
            command,
            shell=False,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError as exc:
        raise AdbMissingError("ADB executable was not found") from exc
    except subprocess.TimeoutExpired as exc:
        raise AdbTimeoutError(f"ADB command exceeded {timeout} seconds") from exc

    result = CommandResult(
        args=command,
        returncode=completed.returncode,
        stdout=_decode_output(completed.stdout),
        stderr=_decode_output(completed.stderr),
        duration_ms=max(0, round((time.monotonic() - started) * 1000)),
    )
    if result.returncode:
        raise AdbCommandError(result)
    return result


def find_adb() -> str | None:
    """Return the ADB executable discoverable on PATH, or ``None``."""
    return shutil.which("adb")


def validate_package_id(package_id: str) -> str:
    """Validate an Android application ID before it is used in shell arguments."""
    if not isinstance(package_id, str) or not _PACKAGE_ID.fullmatch(package_id):
        raise ValueError("Invalid Android package ID")
    return package_id


def _validate_known_package_argument(args: tuple[str, ...]) -> None:
    """Validate package positions for supported package-targeting shell commands."""
    package_index: int | None = None
    if len(args) >= 3 and args[:2] == ("am", "force-stop"):
        package_index = 2
    elif len(args) >= 3 and args[:2] == ("dumpsys", "gfxinfo"):
        package_index = 2
    elif len(args) >= 3 and args[:2] == ("pm", "path"):
        package_index = 2
    elif len(args) >= 3 and args[:2] == ("dumpsys", "package") and args[2] != "dexopt":
        package_index = 2
    elif len(args) >= 4 and args[:3] == ("cmd", "appops", "get"):
        package_index = 3
    elif len(args) >= 5 and args[:3] == ("cmd", "appops", "set"):
        package_index = 3
    elif len(args) >= 4 and args[:3] == ("cmd", "package", "compile"):
        package_index = len(args) - 1
    if package_index is not None:
        validate_package_id(args[package_index])


def _reject_forbidden_shell_command(args: tuple[str, ...]) -> None:
    if not args:
        raise ValueError("An Android shell command is required")
    if args[0] in _FORBIDDEN_SHELL_COMMANDS:
        raise ValueError("This command is not permitted by Redmi Pulse")
    if args[:2] in _FORBIDDEN_SHELL_STARTS:
        raise ValueError("This command is not permitted by Redmi Pulse")


class AdbClient:
    """ADB command builder; selected-device calls remain pinned to one serial."""

    def __init__(
        self,
        adb_path: str,
        serial: str | None = None,
        runner: Callable[..., CommandResult] = run_process,
    ):
        self.adb_path = str(adb_path)
        self.serial = serial
        self.runner = runner

    def _run(self, args: tuple[str, ...], timeout: int) -> CommandResult:
        result = self.runner(args, timeout=timeout)
        if result.returncode:
            raise AdbCommandError(result)
        return result

    def host(self, *args: str, timeout: int = 15) -> CommandResult:
        """Run an ADB host command as an argument array."""
        command = (self.adb_path, *args)
        if any(not isinstance(arg, str) for arg in command):
            raise TypeError("ADB arguments must be strings")
        # Device commands must use shell(), where command safety checks apply.
        if "shell" in args:
            raise ValueError("Use AdbClient.shell() for device shell commands")
        if any(arg in {"fastboot", "reboot", "wipe", "format", "setprop", "rm"} for arg in args):
            raise ValueError("This command is not permitted by Redmi Pulse")
        return self._run(command, timeout)

    def shell(self, *args: str, timeout: int = 15) -> CommandResult:
        """Run a bounded Android shell command with the selected serial pinned."""
        if any(not isinstance(arg, str) for arg in args):
            raise TypeError("ADB arguments must be strings")
        _reject_forbidden_shell_command(args)
        _validate_known_package_argument(args)
        selection = ("-s", self.serial) if self.serial is not None else ()
        return self._run(
            (self.adb_path, *selection, "shell", *args),
            timeout,
        )


def connect_device(
    adb_path: str,
    device: Device,
    runner: Callable[..., CommandResult] | None = None,
) -> AdbClient:
    """Create a client pinned to an authorized device."""
    if not device.ready:
        raise ValueError("Only an authorized ADB device can be connected")
    if runner is None:
        return AdbClient(adb_path, serial=device.serial)
    return AdbClient(adb_path, serial=device.serial, runner=runner)
