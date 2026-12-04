"""CLI flow tests based on the approved numbered-device and consent contract."""

import unittest
from pathlib import Path

from redmipulse.cli import Services, main
from redmipulse.models import CommandResult, Device, Observation


class FakeClient:
    def __init__(self, serial):
        self.serial = serial
        self.commands = []


class CliFlowTests(unittest.TestCase):
    def setUp(self):
        self.output = []
        self.connected = []
        self.scanned = []
        self.device_list = [
            Device("ABCDEF1234567890", "device", model="Redmi A3 Pro", transport="usb"),
            Device("SECOND123456789", "unauthorized", model="Redmi Note 13", transport="usb"),
        ]
        self.services = Services(
            find_adb=lambda: "adb",
            list_devices=lambda _adb_path: self.device_list,
            connect=lambda _adb_path, device: self._connect(device),
            scan=lambda client, device: self._scan(client, device),
            render_scan=lambda device, observations: "REPORT " + device.model,
            save_report=lambda _text, _kind: Path("/tmp/redmi-pulse-test.md"),
        )

    def _connect(self, device):
        client = FakeClient(device.serial)
        self.connected.append(device.serial)
        return client

    def _scan(self, client, device):
        self.scanned.append((client.serial, device.serial))
        return [Observation("ram", "Memory", "observed", "1.0 GiB", "fixture")]

    def test_scan_requires_numbered_device_choice_and_uses_selected_serial(self):
        result = main(
            ["scan"],
            services=self.services,
            input_fn=lambda _prompt: "1",
            output_fn=self.output.append,
        )
        self.assertEqual(result, 0)
        self.assertEqual(self.connected, ["ABCDEF1234567890"])
        self.assertEqual(self.scanned, [("ABCDEF1234567890", "ABCDEF1234567890")])
        self.assertTrue(any("1  Redmi A3 Pro" in line for line in self.output))
        self.assertFalse(any("ABCDEF1234567890" in line for line in self.output))

    def test_unauthorized_selection_does_not_open_shell_or_scan(self):
        result = main(
            ["scan"],
            services=self.services,
            input_fn=lambda _prompt: "2",
            output_fn=self.output.append,
        )
        self.assertEqual(result, 2)
        self.assertEqual(self.connected, [])
        self.assertEqual(self.scanned, [])
        self.assertTrue(any("Allow USB debugging" in line for line in self.output))

    def test_cancel_does_not_connect_or_scan(self):
        result = main(
            ["scan"],
            services=self.services,
            input_fn=lambda _prompt: "q",
            output_fn=self.output.append,
        )
        self.assertEqual(result, 0)
        self.assertEqual(self.connected, [])
        self.assertEqual(self.scanned, [])

    def test_no_adb_is_actionable_and_does_not_scan(self):
        services = Services(
            find_adb=lambda: None,
            list_devices=lambda _path: self.device_list,
            connect=lambda _path, device: self._connect(device),
            scan=lambda client, device: self._scan(client, device),
            render_scan=lambda device, observations: "",
            save_report=lambda text, kind: Path("/tmp/report.md"),
        )
        result = main(["scan"], services=services, output_fn=self.output.append)
        self.assertEqual(result, 2)
        self.assertEqual(self.scanned, [])
        self.assertTrue(any("Android Platform Tools" in line for line in self.output))

    def test_report_command_never_probes_adb(self):
        calls = []
        services = Services(
            find_adb=lambda: calls.append("find_adb") or None,
            list_devices=lambda _path: calls.append("list_devices") or [],
            connect=lambda _path, device: self._connect(device),
            scan=lambda client, device: self._scan(client, device),
            render_scan=lambda device, observations: "",
            save_report=lambda text, kind: Path("/tmp/report.md"),
        )
        result = main(
            ["report"],
            services=services,
            output_fn=self.output.append,
        )
        self.assertEqual(result, 0)
        self.assertEqual(calls, [])

    def test_default_services_wires_benchmark_actions_and_undo(self):
        from redmipulse.cli import _default_services

        default = _default_services()
        self.assertIsNotNone(default.benchmark)
        self.assertIsNotNone(default.actions)
        self.assertIsNotNone(default.undo)
        self.assertIsNotNone(default.boost)


if __name__ == "__main__":
    unittest.main()
