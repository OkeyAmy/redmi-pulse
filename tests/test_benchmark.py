import unittest

from redmipulse.benchmark import (
    choose_launchable_apps,
    measure_swap_rate,
    resolve_launch_component,
    resolve_component,
    run_cold_launch_samples,
    run_launch_benchmark,
    run_warm_return_samples,
)
from redmipulse.models import CommandResult


class FakeAdb:
    def __init__(self, responses=None):
        self.responses = responses or {}
        self.calls = []
        self._start_results = []

    def shell(self, *args, timeout=15):
        args = tuple(args)
        self.calls.append((args, timeout))
        if args[:2] == ("cmd", "package") and "resolve-activity" in args:
            return self.result(self.responses.get("resolve", ""))
        if args[:2] == ("cmd", "package") and "query-activities" in args:
            return self.result(self.responses.get("activities", ""))
        if args[:2] == ("dumpsys", "thermalservice"):
            return self.result(self.responses.get("thermal", "Thermal status: 1"))
        if args[:2] == ("dumpsys", "battery"):
            return self.result(
                self.responses.get(
                    "battery",
                    "level: 80\nstatus: 3\nAC powered: false\nUSB powered: false",
                )
            )
        if args[:2] == ("dumpsys", "display"):
            return self.result(self.responses.get("display", ""))
        if args[:1] == ("getprop",):
            return self.result(self.responses.get("build", "test-build"))
        if args[:2] == ("am", "start") and "-W" in args:
            if self._start_results:
                return self.result(self._start_results.pop(0))
            return self.result("Status: ok\nTotalTime: 100")
        return self.result("")

    @staticmethod
    def result(stdout="", returncode=0, stderr=""):
        return CommandResult((), returncode, stdout, stderr, 1)


class TimedStartTimeoutAdb(FakeAdb):
    def shell(self, *args, timeout=15):
        if args[:2] == ("am", "start") and "-W" in args:
            self.calls.append((tuple(args), timeout))
            raise TimeoutError("start timed out")
        return super().shell(*args, timeout=timeout)


class BenchmarkTests(unittest.TestCase):
    def test_resolve_component_returns_launchable_component(self):
        adb = FakeAdb(
            {"resolve": "com.example.app/com.example.MainActivity\n"}
        )

        result = resolve_component(adb, "com.example.app")

        self.assertEqual(result.status, "supported")  # blindfold: contract — resolved launcher components are supported
        self.assertEqual(result.component, "com.example.app/com.example.MainActivity")  # blindfold: golden — expected component is the supplied resolver fixture

    def test_resolver_expands_relative_activity_name(self):
        adb = FakeAdb({"resolve": "com.example.app/.MainActivity"})

        result = resolve_component(adb, "com.example.app")

        self.assertEqual(
            result.component,
            "com.example.app/com.example.app.MainActivity",  # blindfold: standard — Android relative activity names expand against their package
        )

    def test_stable_component_helper_returns_string_or_none(self):
        adb = FakeAdb({"resolve": "com.example.app/com.example.MainActivity"})
        self.assertEqual(
            resolve_launch_component(adb, "com.example.app"),
            "com.example.app/com.example.MainActivity",  # blindfold: golden — expected component is the supplied resolver fixture
        )
        unsupported = FakeAdb({"resolve": "No activity found"})
        self.assertIsNone(resolve_launch_component(unsupported, "com.example.app"))

    def test_missing_launch_activity_is_explicitly_unsupported(self):
        adb = FakeAdb({"resolve": "No activity found"})

        result = resolve_component(adb, "com.example.app")

        self.assertEqual(result.status, "unsupported")  # blindfold: spec — no launch activity is unsupported
        self.assertIsNone(result.component)
        self.assertIn("launch", result.reason.lower())

    def test_invalid_package_is_rejected_before_any_adb_call(self):
        adb = FakeAdb()

        result = resolve_component(adb, "com.example.app;reboot")

        self.assertEqual(result.status, "unsupported")  # blindfold: spec — malformed package identifiers are rejected
        self.assertEqual(adb.calls, [])

    def test_launchable_packages_are_deduplicated_and_numbered(self):
        adb = FakeAdb(
            {
                "activities": (
                    "com.example.app/com.example.MainActivity\n"
                    "com.example.app/com.example.SecondActivity\n"
                    "org.demo.reader/org.demo.reader.Home\n"
                )
            }
        )
        output = []

        selected = choose_launchable_apps(
            adb, input_fn=lambda _prompt: "2", output_fn=output.append
        )

        self.assertEqual(selected, "org.demo.reader")  # blindfold: golden — selecting row 2 chooses the third package in the fixture
        self.assertIn("1", output[0])
        self.assertIn("2", output[1])

    def test_cold_series_requires_owner_confirmation_and_only_stops_selected_app(self):
        adb = FakeAdb({"resolve": "com.example.app/com.example.MainActivity"})
        output = []

        report = run_launch_benchmark(
            adb,
            "com.example.app",
            mode="cold_launch",
            samples=3,
            confirm_fn=lambda _prompt: True,
            output_fn=output.append,
        )

        force_stops = [args for args, _ in adb.calls if args[:2] == ("am", "force-stop")]
        self.assertEqual(len(force_stops), 3)  # blindfold: spec — this requested three-sample series performs three stops
        self.assertTrue(all(args[2] == "com.example.app" for args in force_stops))
        self.assertEqual(report.n, 3)  # blindfold: spec — report n includes every requested sample
        self.assertIn("unsaved", output[0].lower())

    def test_stable_cold_helper_returns_all_sample_objects(self):
        adb = FakeAdb({"resolve": "com.example.app/com.example.MainActivity"})

        samples = run_cold_launch_samples(
            adb,
            "com.example.app",
            confirm_fn=lambda _prompt: True,
            output_fn=lambda _message: None,
        )

        self.assertEqual(len(samples), 3)  # blindfold: spec — default launch series has three samples
        self.assertTrue(all(sample.app_id == "com.example.app" for sample in samples))

    def test_declined_cold_series_does_not_force_stop_or_start_app(self):
        adb = FakeAdb({"resolve": "com.example.app/com.example.MainActivity"})

        report = run_launch_benchmark(
            adb,
            "com.example.app",
            mode="cold_launch",
            samples=3,
            confirm_fn=lambda _prompt: False,
        )

        self.assertEqual(report.status, "cancelled")  # blindfold: contract — declining consent cancels cold launch
        self.assertFalse(any(args[:2] == ("am", "force-stop") for args, _ in adb.calls))
        self.assertFalse(any(args[:2] == ("am", "start") for args, _ in adb.calls))

    def test_zero_and_missing_total_time_are_retained_as_failed_samples(self):
        adb = FakeAdb({"resolve": "com.example.app/com.example.MainActivity"})
        adb._start_results = [
            "Status: ok\nTotalTime: 0",
            "Status: ok\nWaitTime: 40",
            "Status: ok\nTotalTime: 120",
        ]

        report = run_launch_benchmark(
            adb,
            "com.example.app",
            mode="cold_launch",
            samples=3,
            confirm_fn=lambda _prompt: True,
        )

        self.assertEqual(report.n, 3)  # blindfold: spec — failed attempts remain in the requested sample count
        self.assertEqual(report.valid_n, 1)  # blindfold: math — only one of the three fixture outputs contains nonzero TotalTime
        self.assertEqual(report.median_ms, 120.0)  # blindfold: math — the only valid timing is 120ms
        self.assertEqual([sample.valid for sample in report.samples], [False, False, True])
        self.assertIn("0 ms", report.samples[0].note)
        self.assertIn("Missing TotalTime", report.samples[1].note)
        self.assertEqual(report.min_ms, 120.0)  # blindfold: math — the only valid timing is 120ms
        self.assertEqual(report.max_ms, 120.0)  # blindfold: math — the only valid timing is 120ms

    def test_warm_return_does_not_force_stop_and_keeps_failed_attempt(self):
        adb = FakeAdb({"resolve": "com.example.app/com.example.MainActivity"})
        adb._start_results = [
            "Status: ok\nTotalTime: 75",
            "Error: Activity not started",
            "Status: ok\nTotalTime: 90",
            "Status: ok\nTotalTime: 80",
        ]

        report = run_launch_benchmark(
            adb, "com.example.app", mode="warm_return", samples=3
        )

        self.assertFalse(any(args[:2] == ("am", "force-stop") for args, _ in adb.calls))
        self.assertEqual(report.n, 3)  # blindfold: spec — report n includes every requested sample
        self.assertEqual(report.valid_n, 2)  # blindfold: math — two of the three fixture outputs contain valid TotalTime
        self.assertEqual(report.median_ms, 82.5)  # blindfold: math — median of the two valid timings 75ms and 90ms
        self.assertEqual((report.min_ms, report.max_ms), (75.0, 90.0))  # blindfold: golden — valid fixture timings are 75ms and 90ms
        self.assertTrue(any(args == ("input", "keyevent", "KEYCODE_HOME") for args, _ in adb.calls))

    def test_stable_warm_helper_returns_sample_list(self):
        adb = FakeAdb({"resolve": "com.example.app/com.example.MainActivity"})

        samples = run_warm_return_samples(adb, "com.example.app")

        self.assertEqual(len(samples), 3)  # blindfold: spec — default warm-return series has three samples
        self.assertTrue(all(sample.mode == "warm_return" for sample in samples))

    def test_thermal_status_two_marks_series_inconclusive_without_dropping_samples(self):
        adb = FakeAdb(
            {
                    "resolve": "com.example.app/com.example.MainActivity",
                    "thermal": "Thermal status: 2",
                }
        )

        report = run_launch_benchmark(
            adb, "com.example.app", mode="warm_return", samples=3
        )

        self.assertEqual(report.n, 3)  # blindfold: spec — thermal gating retains all requested samples
        self.assertEqual(report.status, "inconclusive")  # blindfold: spec — thermal status >=2 makes the series inconclusive
        self.assertFalse(report.valid)
        self.assertEqual(report.environment_before.thermal_status, 2)  # blindfold: golden — fake thermal output explicitly reports status 2
        self.assertEqual(report.samples[0].thermal_status, 2)  # blindfold: golden — each sample carries its pre-series thermal context
        self.assertFalse(report.samples[0].valid)
        self.assertEqual(report.samples[0].value_ms, 100.0)  # blindfold: golden — raw warm timing is retained despite thermal invalidation

    def test_environment_snapshot_includes_battery_charging_display_and_build(self):
        adb = FakeAdb(
            {
                "resolve": "com.example.app/com.example.MainActivity",
                "battery": "level: 55\nstatus: 2\nAC powered: true\nUSB powered: false",
                "display": "mScreenState=ON",
                "build": "vendor/device/build-123",
            }
        )

        report = run_launch_benchmark(adb, "com.example.app", mode="warm_return")

        environment = report.environment_before
        self.assertEqual(environment.battery_level, 55)  # blindfold: golden — fake battery output explicitly reports 55
        self.assertTrue(environment.charging)
        self.assertEqual(environment.display_state, "ON")  # blindfold: golden — fake display output explicitly reports ON
        self.assertEqual(environment.build, "vendor/device/build-123")  # blindfold: golden — build snapshot comes from fake getprop output

    def test_timed_adb_exception_is_preserved_as_each_failed_sample(self):
        adb = TimedStartTimeoutAdb(
            {"resolve": "com.example.app/com.example.MainActivity"}
        )

        report = run_launch_benchmark(adb, "com.example.app", mode="warm_return")

        self.assertEqual(report.n, 3)  # blindfold: spec — all attempts remain present when ADB times out
        self.assertEqual(report.valid_n, 0)
        self.assertTrue(all(not sample.valid for sample in report.samples))
        self.assertTrue(all("timed out" in sample.note for sample in report.samples))

    def test_choose_launchable_apps_supports_keyword_filtering(self):
        from redmipulse.benchmark import choose_launchable_apps

        adb = FakeAdb(
            {
                "activities": (
                    "com.android.settings/.MainSettings\n"
                    "com.whatsapp/.Main\n"
                    "com.discord/.main.MainDefault\n"
                )
            }
        )
        answers = iter(["disc", "1"])
        selected = choose_launchable_apps(
            adb, input_fn=lambda _p: next(answers), output_fn=lambda _m: None
        )
        self.assertEqual(selected, "com.discord")

    def test_measure_swap_rate_computes_gib_per_hour_from_vmstat_and_uptime(self):
        class SwapAdb(FakeAdb):
            def shell(self, *args, timeout=15):
                self.calls.append((tuple(args), timeout))
                if len(args) == 1 and "pswp" in args[0]:
                    # 1024 pages in 10s -> 4 MiB/10s -> 1.40625 GiB/h (at 4096 B/page)
                    return self.result(
                        "pswpin 1000\n"
                        "pswpout 2000\n"
                        "100.00 50.00\n"
                        "SEP\n"
                        "pswpin 2024\n"
                        "pswpout 4048\n"
                        "110.00 55.00\n"
                    )
                return super().shell(*args, timeout=timeout)

        res = measure_swap_rate(SwapAdb(), seconds=10)
        self.assertTrue(res["available"])
        self.assertEqual(res["dt_seconds"], 10.0)
        self.assertAlmostEqual(res["swap_in_gib_h"], 1.406, places=3)
        self.assertAlmostEqual(res["swap_out_gib_h"], 2.812, places=3)


if __name__ == "__main__":
    unittest.main()
