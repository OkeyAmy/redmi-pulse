"""Opt-in live-device contract tests (run only when REDMI_PULSE_LIVE_SERIAL is set)."""

import os
import tempfile
import unittest
from pathlib import Path

from redmipulse.actions import apply_action, restore_action
from redmipulse.adb import AdbClient
from redmipulse.benchmark import measure_swap_rate
from redmipulse.device import build_device_context
from redmipulse.journal import LocalJournal
from redmipulse.models import Device
from redmipulse.scan import collect_scan


_LIVE_SERIAL = os.environ.get("REDMI_PULSE_LIVE_SERIAL", "").strip()


@unittest.skipUnless(
    _LIVE_SERIAL,
    "Set REDMI_PULSE_LIVE_SERIAL=<adb_serial> to run live device contract tests",
)
class LiveDeviceContractTests(unittest.TestCase):
    def setUp(self):
        self.device = Device(serial=_LIVE_SERIAL, state="device")
        self.adb = AdbClient("adb", serial=_LIVE_SERIAL)

    def test_live_read_only_scan_and_context_probes_succeed(self):
        observations = collect_scan(self.adb, self.device)
        by_key = {obs.key: obs for obs in observations}
        for required_key in ("identity.model", "memory.total", "display.refresh_rate", "runtime.dexopt"):
            self.assertIn(required_key, by_key)
            self.assertNotEqual(by_key[required_key].status, "unknown")

        ctx = build_device_context(self.adb, self.device)
        self.assertTrue(ctx.capabilities.get("supported_refresh_rates"))
        self.assertTrue(ctx.capabilities.get("core_packages"))
        self.assertTrue(ctx.capabilities.get("call_path_packages"))
        powmillet = self.adb.shell("getprop", "persist.sys.powmillet.enable").stdout.strip().lower()
        if powmillet == "true":
            self.assertFalse(ctx.capabilities.get("cached_apps_freezer"))
            self.assertTrue(ctx.capabilities.get("cached_apps_freezer_blocked_reason"))
        turbosched = self.adb.shell("getprop", "persist.sys.turbosched.enable").stdout.strip().lower()
        if turbosched in {"false", "0"}:
            self.assertFalse(ctx.capabilities.get("hyperos_rt_scheduler"))
            self.assertTrue(ctx.capabilities.get("hyperos_rt_scheduler_blocked_reason"))

    def test_live_swap_rate_measurement_returns_real_counters(self):
        result = measure_swap_rate(self.adb, seconds=3)
        self.assertTrue(result["available"], result.get("reason"))
        self.assertGreaterEqual(result["dt_seconds"], 2.5)
        self.assertGreaterEqual(result["swap_in_gib_h"], 0.0)
        self.assertGreaterEqual(result["swap_out_gib_h"], 0.0)

    def test_live_apply_and_restore_round_trip_with_isolated_journal(self):
        ctx = build_device_context(self.adb, self.device)
        if ctx.capabilities.get("disable_window_blurs") is not True:
            self.skipTest("disable_window_blurs capability not available on this target")

        prior = self.adb.shell("settings", "get", "global", "disable_window_blurs").stdout.strip()
        target = "0" if prior == "1" else "1"
        with tempfile.TemporaryDirectory() as tmpdir:
            journal = LocalJournal(Path(tmpdir))
            applied = apply_action(
                "disable_window_blurs",
                self.adb,
                ctx,
                journal,
                value=target,
                confirm=lambda _d: True,
            )
            self.assertTrue(applied.applied and applied.verified, applied.message)
            self.assertEqual(
                self.adb.shell("settings", "get", "global", "disable_window_blurs").stdout.strip(),
                target,
            )
            restored = restore_action(self.adb, journal, journal.pending()[0])
            self.assertTrue(restored.verified, restored.message)
            self.assertEqual(
                self.adb.shell("settings", "get", "global", "disable_window_blurs").stdout.strip(),
                prior,
            )
            self.assertEqual(journal.pending(), [])


if __name__ == "__main__":
    unittest.main()
