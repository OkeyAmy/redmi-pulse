import subprocess
import unittest
from unittest.mock import patch

from redmipulse.adb import (
    AdbClient,
    AdbCommandError,
    AdbMissingError,
    AdbTimeoutError,
    find_adb,
    run_process,
    validate_package_id,
)
from redmipulse.models import CommandResult


class Recorder:
    def __init__(self, result=None):
        self.calls = []
        self.result = result

    def __call__(self, args, timeout=15):
        self.calls.append((tuple(args), timeout))
        return self.result or CommandResult(tuple(args), 0, "ok", "", 1)


class AdbClientTests(unittest.TestCase):
    def test_selected_serial_is_used_for_every_device_command(self):
        runner = Recorder()
        client = AdbClient("adb", serial="SERIAL-1", runner=runner)

        client.shell("getprop", "ro.product.model")
        client.shell("dumpsys", "battery")

        self.assertEqual(
            [call[0] for call in runner.calls],
            [
                ("adb", "-s", "SERIAL-1", "shell", "getprop", "ro.product.model"),
                ("adb", "-s", "SERIAL-1", "shell", "dumpsys", "battery"),
            ],
        )

    def test_host_command_uses_an_argument_array_without_a_shell(self):
        runner = Recorder()
        client = AdbClient("adb", serial="SERIAL-1", runner=runner)

        client.host("devices", "-l")

        self.assertEqual(runner.calls[0][0], ("adb", "devices", "-l"))

    def test_shell_timeout_is_forwarded_to_runner(self):
        runner = Recorder()
        client = AdbClient("adb", runner=runner)

        client.shell("getprop", "ro.build.version.release", timeout=7)

        # blindfold: contract — an explicit timeout is passed through unchanged.
        self.assertEqual(runner.calls[0][1], 7)

    def test_process_invocation_disables_host_shell_and_captures_text(self):
        completed = subprocess.CompletedProcess(
            args=["adb", "version"], returncode=0, stdout="Android Debug Bridge", stderr=""
        )
        with patch("redmipulse.adb.subprocess.run", return_value=completed) as process:
            result = run_process(("adb", "version"), timeout=9)

        self.assertIsInstance(result, CommandResult)
        # blindfold: contract — captured stdout is returned without alteration.
        self.assertEqual(result.stdout, "Android Debug Bridge")
        self.assertEqual(result.returncode, 0)
        self.assertEqual(process.call_args.kwargs["shell"], False)
        self.assertEqual(process.call_args.kwargs["capture_output"], True)
        self.assertEqual(process.call_args.kwargs["text"], True)
        # blindfold: contract — run_process forwards its caller's timeout value.
        self.assertEqual(process.call_args.kwargs["timeout"], 9)

    def test_process_uses_the_contract_default_timeout(self):
        completed = subprocess.CompletedProcess(
            args=["adb", "devices"], returncode=0, stdout="", stderr=""
        )
        with patch("redmipulse.adb.subprocess.run", return_value=completed) as process:
            run_process(("adb", "devices"))

        # blindfold: contract — the default ADB process timeout is 15 seconds.
        self.assertEqual(process.call_args.kwargs["timeout"], 15)

    def test_process_errors_are_mapped_to_typed_adb_errors(self):
        with patch("redmipulse.adb.subprocess.run", side_effect=FileNotFoundError):
            with self.assertRaises(AdbMissingError):
                run_process(("adb", "version"))

        with patch(
            "redmipulse.adb.subprocess.run",
            side_effect=subprocess.TimeoutExpired(("adb", "devices"), 15),
        ):
            with self.assertRaises(AdbTimeoutError):
                run_process(("adb", "devices"))

        failed = subprocess.CompletedProcess(
            args=["adb", "devices"], returncode=1, stdout="", stderr="server unavailable"
        )
        with patch("redmipulse.adb.subprocess.run", return_value=failed):
            with self.assertRaises(AdbCommandError):
                run_process(("adb", "devices"))

    def test_invalid_package_id_is_rejected_before_runner_call(self):
        runner = Recorder()
        client = AdbClient("adb", serial="SERIAL-1", runner=runner)

        with self.assertRaises(ValueError):
            validate_package_id("com.example.app;reboot")
        with self.assertRaises(ValueError):
            client.shell("am", "force-stop", "com.example.app;reboot")

        self.assertEqual(runner.calls, [])

    def test_forbidden_shell_operations_never_reach_the_process_runner(self):
        runner = Recorder()
        client = AdbClient("adb", serial="SERIAL-1", runner=runner)

        for operation in (
            ("pm", "uninstall", "com.example.app"),
            ("pm", "clear", "com.example.app"),
            ("reboot",),
            ("setprop", "persist.example", "1"),
            ("rm", "-rf", "/data/local/tmp/example"),
            ("wipe", "data"),
            ("format", "data"),
        ):
            with self.subTest(operation=operation):
                with self.assertRaises(ValueError):
                    client.shell(*operation)

        self.assertEqual(runner.calls, [])

    def test_package_id_contract_accepts_dotted_android_identifier(self):
        # blindfold: spec — package IDs permit dotted Android identifiers with underscores and digits.
        self.assertEqual(validate_package_id("com.example.my_app2"), "com.example.my_app2")

    def test_find_adb_returns_path_from_platform_path_lookup(self):
        with patch(
            "redmipulse.adb.shutil.which", return_value="/tools/platform-tools/adb"
        ) as which:
            # blindfold: contract — find_adb returns the executable path found on PATH.
            self.assertEqual(find_adb(), "/tools/platform-tools/adb")
        which.assert_called_once_with("adb")

    def test_find_adb_returns_none_when_adb_is_not_on_path(self):
        with patch("redmipulse.adb.shutil.which", return_value=None) as which:
            # blindfold: contract — unavailable executable lookup returns None.
            self.assertEqual(find_adb(), None)
        which.assert_called_once_with("adb")


if __name__ == "__main__":
    unittest.main()
