import unittest

from redmipulse.benchmark import (
    collect_interactive_frames,
    measure_interactive_frames,
    parse_gfxinfo,
)
from redmipulse.models import CommandResult


GFXINFO = """Total frames rendered: 570
Janky frames: 3 (0.53%)
50th percentile: 6ms
90th percentile: 8ms
95th percentile: 9ms
"""


class FakeAdb:
    def __init__(self, gfxinfo=GFXINFO, thermal="Thermal status: 1"):
        self.gfxinfo = gfxinfo
        self.thermal = thermal
        self.calls = []

    def shell(self, *args, timeout=15):
        args = tuple(args)
        self.calls.append((args, timeout))
        if args[:2] == ("cmd", "package"):
            return CommandResult((), 0, "com.example.app/com.example.MainActivity", "", 1)
        if args[:2] == ("dumpsys", "thermalservice"):
            return CommandResult((), 0, self.thermal, "", 1)
        if args[:2] == ("dumpsys", "gfxinfo") and args[-1:] != ("reset",):
            return CommandResult((), 0, self.gfxinfo, "", 1)
        return CommandResult((), 0, "", "", 1)


class FrameStatsTests(unittest.TestCase):
    def test_parser_reads_frame_count_jank_and_percentiles(self):
        result = parse_gfxinfo(GFXINFO)

        self.assertTrue(result["available"])
        self.assertEqual(result["frames"], 570)  # blindfold: golden — supplied gfxinfo fixture reports 570 frames
        self.assertEqual(result["janky_frames"], 3)  # blindfold: golden — supplied gfxinfo fixture reports 3 janky frames
        self.assertEqual(result["janky_pct"], 0.53)  # blindfold: golden — supplied gfxinfo fixture reports 0.53 percent
        self.assertEqual(result["percentiles_ms"], {50: 6, 90: 8, 95: 9})  # blindfold: golden — all values are copied from supplied fixture
        self.assertEqual(result["p90_ms"], 8)  # blindfold: golden — supplied fixture reports p90 as 8ms

    def test_missing_total_frames_is_unavailable_not_zero(self):
        result = parse_gfxinfo("Janky frames: 0 (0.00%)\n90th percentile: 0ms")

        self.assertFalse(result["available"])
        self.assertIsNone(result["frames"])
        self.assertIsNone(result["janky_pct"])
        self.assertEqual(result["status"], "unavailable")  # blindfold: contract — absent frame totals are unavailable

    def test_zero_frames_has_no_jank_percentage(self):
        result = parse_gfxinfo(
            "Total frames rendered: 0\nJanky frames: 0 (0.00%)\n"
        )

        self.assertTrue(result["available"])
        self.assertEqual(result["frames"], 0)
        self.assertIsNone(result["janky_pct"])
        self.assertEqual(result["status"], "insufficient interaction")  # blindfold: spec — zero recorded frames means insufficient interaction

    def test_malformed_percentile_is_omitted_without_fabricating_a_value(self):
        result = parse_gfxinfo(
            "Total frames rendered: 40\nJanky frames: 2 (5%)\n"
            "90th percentile: unknown"
        )

        self.assertEqual(result["frames"], 40)  # blindfold: golden — malformed-percentile fixture has 40 total frames
        self.assertEqual(result["janky_pct"], 5.0)  # blindfold: golden — fixture explicitly reports 5 percent jank
        self.assertNotIn(90, result["percentiles_ms"])

    def test_interactive_flow_prompts_owner_and_does_not_inject_touches(self):
        adb = FakeAdb()
        prompts = []

        result = measure_interactive_frames(
            adb,
            "com.example.app",
            input_fn=lambda prompt: prompts.append(prompt),
            output_fn=lambda _message: None,
        )

        self.assertTrue(result.available)
        self.assertEqual(result.frames, 570)  # blindfold: golden — supplied gfxinfo fixture reports 570 frames
        self.assertTrue(any("scroll normally for 10 seconds" in prompt.lower() for prompt in prompts))
        self.assertFalse(any(args[:1] == ("input",) for args, _ in adb.calls))
        self.assertTrue(any(args == ("dumpsys", "gfxinfo", "com.example.app", "reset") for args, _ in adb.calls))

    def test_zero_frame_interaction_prompts_for_retry_after_navigation(self):
        adb = FakeAdb("Total frames rendered: 0\nJanky frames: 0 (0.00%)")
        prompts = []

        result = measure_interactive_frames(
            adb,
            "com.example.app",
            input_fn=lambda prompt: prompts.append(prompt) or "n",
            output_fn=lambda _message: None,
        )

        self.assertEqual(result.status, "insufficient interaction")  # blindfold: spec — fewer than 30 frames means insufficient interaction
        self.assertIsNone(result.janky_pct)
        self.assertTrue(any("scrollable screen" in prompt.lower() for prompt in prompts))

    def test_stable_interactive_helper_returns_benchmark_sample(self):
        adb = FakeAdb()

        sample = collect_interactive_frames(
            adb,
            "com.example.app",
            input_fn=lambda _prompt: "",
            output_fn=lambda _message: None,
            seconds=10,
        )

        self.assertEqual(sample.app_id, "com.example.app")  # blindfold: contract — sample retains the selected package ID
        self.assertEqual(sample.mode, "interactive_frames")  # blindfold: contract — gfxinfo results use interactive_frames mode
        self.assertTrue(sample.valid)
        self.assertEqual(sample.value_ms, 8.0)  # blindfold: golden — supplied gfxinfo fixture reports p90 as 8ms

    def test_interactive_sample_is_invalid_when_thermal_status_is_two(self):
        adb = FakeAdb(thermal="Thermal status: 2")

        sample = collect_interactive_frames(
            adb,
            "com.example.app",
            input_fn=lambda _prompt: "",
            output_fn=lambda _message: None,
        )

        self.assertFalse(sample.valid)
        self.assertEqual(sample.value_ms, 8.0)  # blindfold: golden — raw p90 remains available while thermal state invalidates it
        self.assertIn("thermal status", sample.note.lower())


if __name__ == "__main__":
    unittest.main()
