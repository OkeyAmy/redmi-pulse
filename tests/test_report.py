"""Report tests; expected values are grounded in the approved design contract."""

import tempfile
import unittest
from pathlib import Path

from redmipulse.models import BenchmarkSample, Device, Observation
from redmipulse.report import (
    redact,
    render_benchmark_report,
    render_scan_report,
    save_local_report,
)


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.device = Device(
            serial="R58M123456ABCDEF",
            state="device",
            model="Redmi A3 Pro",
            android_release="16",
            build="OS3.0.test",
            transport="usb",
        )

    def test_scan_report_separates_observed_and_unknown(self):
        observations = [
            Observation(
                key="memory.available",
                title="Available memory",
                status="observed",
                value="1.2 GiB",
                explanation="Read from /proc/meminfo.",
            ),
            Observation(
                key="swap.total",
                title="Swap size",
                status="unknown",
                value="Unknown",
                explanation="The device denied access to the relevant interface.",
            ),
        ]
        report = render_scan_report(self.device, observations)
        # blindfold: the approved design requires distinct observed/unknown sections.
        self.assertIn("## What we saw", report)
        self.assertIn("## What we could not check", report)
        self.assertIn("1.2 GiB", report)
        self.assertIn("does not mean zero", report)

    def test_scan_report_does_not_print_full_serial(self):
        report = render_scan_report(self.device, [])
        self.assertNotIn(self.device.serial, report)
        self.assertIn(self.device.masked_serial, report)

    def test_scan_report_uses_identity_observations_when_device_fields_missing(self):
        bare_device = Device(serial="R58M123456ABCDEF", state="device", model="2409BRN2CG")
        observations = [
            Observation("identity.android_release", "Android version", "observed", "16", "prop"),
            Observation("identity.build", "Build fingerprint", "observed", "OS3.0.307", "prop"),
        ]
        report = render_scan_report(bare_device, observations)
        self.assertIn("- **Android:** 16", report)
        self.assertIn("- **Build:** OS3.0.307", report)

    def test_redact_masks_long_hex_identifier(self):
        identifier = "36394e16bf664ed99f772cb35f0d1570"
        result = redact("device id " + identifier)
        self.assertNotIn(identifier, result)
        self.assertIn("…" + identifier[-5:], result)

    def test_benchmark_report_preserves_invalid_sample(self):
        samples = [
            BenchmarkSample("com.example.app", "cold_launch", 1200.0, True, "n=3"),
            BenchmarkSample("com.example.other", "cold_launch", None, False, "thermal status 3"),
        ]
        report = render_benchmark_report(
            self.device,
            samples,
            {"thermal_status": 3, "battery_level": 12, "charging": True},
        )
        # blindfold: one thousand two hundred milliseconds is rendered as 1200 ms.
        self.assertIn("| 1200 |", report)
        self.assertIn("thermal status 3", report)
        self.assertIn("| no |", report)
        self.assertIn("not proof of a speed-up", report)

    def test_save_report_stays_under_requested_local_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = save_local_report("# local report\n", root=Path(tmp))
            self.assertEqual(path.parent, Path(tmp) / "reports")
            self.assertTrue(path.read_text(encoding="utf-8").startswith("# local report"))


if __name__ == "__main__":
    unittest.main()
