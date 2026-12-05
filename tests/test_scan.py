import unittest

from redmipulse.adb import AdbClient, AdbTimeoutError
from redmipulse.models import CommandResult, Device
from redmipulse.scan import (
    collect_scan,
    parse_battery,
    parse_meminfo,
    parse_supported_refresh_rates,
    parse_thermal,
    summarize_diagnosis,
)


MEMINFO = """\
MemTotal:       3733984 kB
MemAvailable:   1200000 kB
SwapTotal:      4194300 kB
SwapFree:       2500000 kB
"""

BATTERY = """\
AC powered: false
USB powered: true
Wireless powered: false
status: 2
level: 87
temperature: 315
"""

THERMAL = """\
Thermal Status: 3
Thermal Sensors:
  Sensor Name: skin, Type: SKIN, Value: 42.0
  Sensor Name: battery, Type: BATTERY, Value: 38.5
"""


class FakeRunner:
    def __init__(self, responses):
        self.responses = responses
        self.calls = []

    def __call__(self, args, timeout=15):
        args = tuple(args)
        self.calls.append(args)
        key = args[args.index("shell") + 1 :]
        response = self.responses.get(tuple(key), ("", 0, ""))
        stdout, returncode, stderr = response
        return CommandResult(args, returncode, stdout, stderr, 1)


class ScanParserTests(unittest.TestCase):
    def test_meminfo_converts_kibibytes_to_mibibytes_and_keeps_missing_unknown(self):
        memory = parse_meminfo(MEMINFO)

        # blindfold: math — the approved fixture's kB values are divided by 1,024 per MiB.
        self.assertEqual(memory["mem_total_mib"], 3646.46875)
        # blindfold: math — 1,200,000 kB divided by 1,024 kB per MiB.
        self.assertEqual(memory["mem_available_mib"], 1171.875)
        # blindfold: math — 4,194,300 kB divided by 1,024 kB per MiB.
        self.assertEqual(memory["swap_total_mib"], 4095.99609375)
        # blindfold: math — 2,500,000 kB divided by 1,024 kB per MiB.
        self.assertEqual(memory["swap_free_mib"], 2441.40625)
        # blindfold: contract — absent counters remain unavailable rather than becoming zero.
        self.assertIsNone(parse_meminfo("MemTotal: 1024 kB")["swap_total_mib"])

    def test_thermal_parser_preserves_framework_status_and_named_temperatures(self):
        thermal = parse_thermal(THERMAL)

        # blindfold: golden — framework status is retained as reported by the sample.
        self.assertEqual(thermal["status"], 3)
        # blindfold: golden — named sensor temperatures are preserved in Celsius.
        self.assertEqual(thermal["temperatures_c"]["skin"], 42.0)
        # blindfold: golden — named sensor temperatures are preserved in Celsius.
        self.assertEqual(thermal["temperatures_c"]["battery"], 38.5)

    def test_thermal_parser_handles_android_sensor_object_shape(self):
        thermal = parse_thermal(
            "Thermal Status: 2\n"
            "ThermalSensor{mValue=43.25, mType=SKIN, mName='skin'}\n"
        )

        # blindfold: golden — Android thermal sensor objects retain their named reading.
        self.assertEqual(thermal["temperatures_c"]["skin"], 43.25)

    def test_battery_parser_preserves_power_level_status_and_temperature(self):
        battery = parse_battery(BATTERY)

        self.assertFalse(battery["ac_powered"])
        self.assertTrue(battery["usb_powered"])
        # blindfold: golden — battery level and status are kept from the provided dump.
        self.assertEqual(battery["level_pct"], 87)
        # blindfold: standard — Android status code 2 is the reported charging state.
        self.assertEqual(battery["status_code"], 2)
        # blindfold: math — Android battery temperature 315 is tenths of a degree Celsius.
        self.assertEqual(battery["temperature_c"], 31.5)

    def test_scan_marks_failed_and_missing_measurements_unknown_not_zero(self):
        runner = FakeRunner(
            {
                ("cat", "/proc/meminfo"): ("MemTotal: 1024 kB\n", 0, ""),
                ("dumpsys", "thermalservice"): ("", 1, "permission denied"),
                ("dumpsys", "battery"): ("", 0, ""),
                ("df", "/data"): ("", 1, "permission denied"),
                ("settings", "get", "system", "min_refresh_rate"): ("null\n", 0, ""),
                ("settings", "get", "system", "peak_refresh_rate"): ("null\n", 0, ""),
                ("dumpsys", "display"): ("", 1, "permission denied"),
                ("getprop", "ro.product.model"): ("", 0, ""),
                ("getprop", "ro.build.version.release"): ("", 0, ""),
                ("getprop", "ro.build.fingerprint"): ("", 0, ""),
            }
        )
        device = Device(serial="SERIAL-1", state="device", model="Redmi", transport="usb")
        adb = AdbClient("adb", serial=device.serial, runner=runner)

        observations = collect_scan(adb, device)
        by_key = {observation.key: observation for observation in observations}

        # blindfold: spec — missing memory measurements must have unknown status.
        self.assertEqual(by_key["memory.swap_total"].status, "unknown")
        # blindfold: spec — unavailable memory must not be presented as a zero reading.
        self.assertNotEqual(by_key["memory.swap_total"].value, "0")
        # blindfold: spec — permission-denied and empty diagnostics remain unknown.
        self.assertEqual(by_key["thermal"].status, "unknown")
        # blindfold: spec — a missing battery dump is an unknown measurement.
        self.assertEqual(by_key["battery"].status, "unknown")
        self.assertTrue(runner.calls)
        self.assertTrue(all(call[1:3] == ("-s", device.serial) for call in runner.calls))
        forbidden = {"reboot", "setprop", "rm", "wipe", "format", "uninstall", "clear"}
        self.assertFalse(any(any(part in forbidden for part in call) for call in runner.calls))

    def test_memory_probe_falls_back_to_proc_meminfo_when_dumpsys_fails(self):
        runner = FakeRunner(
            {
                ("dumpsys", "meminfo"): ("", 1, "permission denied"),
                ("cat", "/proc/meminfo"): (MEMINFO, 0, ""),
            }
        )
        device = Device(serial="SERIAL-1", state="device")
        observations = collect_scan(
            AdbClient("adb", serial=device.serial, runner=runner), device
        )
        by_key = {observation.key: observation for observation in observations}

        # blindfold: spec — a successfully read /proc memory counter is observed.
        self.assertEqual(by_key["memory.available"].status, "observed")
        # blindfold: math — 1,200,000 kB is 1,171.875 MiB, displayed to one decimal.
        self.assertIn("1171.9 MiB", by_key["memory.available"].value)
        self.assertIn(("dumpsys", "meminfo"), [call[4:] for call in runner.calls])
        self.assertIn(("cat", "/proc/meminfo"), [call[4:] for call in runner.calls])

    def test_memory_probe_falls_back_when_dumpsys_times_out(self):
        class TimeoutRunner(FakeRunner):
            def __call__(self, args, timeout=15):
                args = tuple(args)
                self.calls.append(args)
                if args[args.index("shell") + 1 :] == ("dumpsys", "meminfo"):
                    raise AdbTimeoutError("probe timed out")
                if args[args.index("shell") + 1 :] == ("cat", "/proc/meminfo"):
                    return CommandResult(args, 0, MEMINFO, "", 1)
                return CommandResult(args, 0, "", "", 1)

        runner = TimeoutRunner({})
        device = Device(serial="SERIAL-1", state="device")
        observations = collect_scan(
            AdbClient("adb", serial=device.serial, runner=runner), device
        )
        by_key = {observation.key: observation for observation in observations}

        # blindfold: spec — a timeout on dumpsys triggers the /proc memory fallback.
        self.assertEqual(by_key["memory.available"].status, "observed")
        self.assertIn(("cat", "/proc/meminfo"), [call[4:] for call in runner.calls])

    def test_requested_refresh_rate_above_active_rate_is_reported_as_mismatch(self):
        responses = {
            ("getprop", "ro.product.model"): ("Redmi Note 13\n", 0, ""),
            ("getprop", "ro.build.version.release"): ("14\n", 0, ""),
            ("getprop", "ro.build.fingerprint"): ("redmi/build\n", 0, ""),
            ("dumpsys", "meminfo"): (MEMINFO, 0, ""),
            ("dumpsys", "thermalservice"): (THERMAL, 0, ""),
            ("dumpsys", "battery"): (BATTERY, 0, ""),
            ("df", "/data"): (
                "Filesystem 1K-blocks Used Available Use% Mounted on\n"
                "/dev/block/dm-3 1000 500 500 50% /data\n",
                0,
                "",
            ),
            ("settings", "get", "system", "min_refresh_rate"): ("90.0\n", 0, ""),
            ("settings", "get", "system", "peak_refresh_rate"): ("90.0\n", 0, ""),
            ("dumpsys", "display"): ("mRenderFrameRate=60.0\n", 0, ""),
        }
        runner = FakeRunner(responses)
        device = Device(serial="SERIAL-1", state="device")

        observations = collect_scan(
            AdbClient("adb", serial=device.serial, runner=runner), device
        )
        display = next(item for item in observations if item.key == "display.refresh_rate")

        # blindfold: spec — a stored request above active rate is reported as overridden.
        self.assertEqual(display.status, "likely")
        # blindfold: spec — stored request of 90 Hz is retained separately from active rate.
        self.assertIn("requested: 90 Hz", display.value)
        # blindfold: spec — active rate is shown as reported, not as the requested setting.
        self.assertIn("active: 60 Hz", display.value)

    def test_display_observation_reads_active_votes_and_ignores_historical_votes(self):
        device = Device(serial="SERIAL-1", state="device")

        # Historical thermal vote earlier in the day, but clean current mVotesByDisplay at 90 Hz:
        # must NOT falsely report a thermal limit cap.
        historical_only_dump = (
            '  DisplayDeviceInfo{"Built-in Screen": modeId 1, renderFrameRate 90.0, supportedRefreshRates [90.0, 60.0]}\n'
            "  12-05 12:00:00.000  Display 0:\n"
            "  mVotes:\n"
            "      PRIORITY_THERMAL_LIMIT_REFRESH_RATE -> RenderVote{ mMaxRefreshRate=60.0 }\n"
            "  mVotesByDisplay:\n"
            "    -1:\n"
            "      PRIORITY_MIUI_REFRESH_RATE -> RenderVote{ mMinRefreshRate=0.0, mMaxRefreshRate=90.0 }\n"
            "  SensorObserver\n"
            "    mIsProxActive=false\n"
        )
        obs_clean = collect_scan(
            AdbClient(
                "adb",
                serial=device.serial,
                runner=FakeRunner(
                    {
                        ("settings", "get", "system", "min_refresh_rate"): ("90\n", 0, ""),
                        ("settings", "get", "system", "peak_refresh_rate"): ("90\n", 0, ""),
                        ("dumpsys", "display"): (historical_only_dump, 0, ""),
                    }
                ),
            ),
            device,
        )
        clean_display = next(item for item in obs_clean if item.key == "display.refresh_rate")
        self.assertEqual(clean_display.status, "observed")
        self.assertNotIn("thermal limit vote active", clean_display.value)
        self.assertNotIn("app frame-rate vote active", clean_display.value)

        # Active thermal + app frame-rate votes inside current mVotesByDisplay while at 60 Hz:
        active_cap_dump = (
            '  DisplayDeviceInfo{"Built-in Screen": modeId 2, renderFrameRate 60.0, supportedRefreshRates [90.0, 60.0]}\n'
            "  mVotesByDisplay:\n"
            "    -1:\n"
            "      PRIORITY_MIUI_REFRESH_RATE -> RenderVote{ mMinRefreshRate=0.0, mMaxRefreshRate=90.0 }\n"
            "      PRIORITY_APP_REQUEST_RENDER_FRAME_RATE_RANGE -> RenderVote{ mMaxRefreshRate=60.0 }\n"
            "      PRIORITY_THERMAL_LIMIT_REFRESH_RATE -> RenderVote{ mMaxRefreshRate=60.0 }\n"
            "  SensorObserver\n"
            "    PRIORITY_THERMAL_LIMIT_REFRESH_RATE\n"
        )
        obs_capped = collect_scan(
            AdbClient(
                "adb",
                serial=device.serial,
                runner=FakeRunner(
                    {
                        ("settings", "get", "system", "min_refresh_rate"): ("90\n", 0, ""),
                        ("settings", "get", "system", "peak_refresh_rate"): ("90\n", 0, ""),
                        ("dumpsys", "display"): (active_cap_dump, 0, ""),
                    }
                ),
            ),
            device,
        )
        capped_display = next(item for item in obs_capped if item.key == "display.refresh_rate")
        self.assertEqual(capped_display.status, "likely")
        self.assertIn("thermal limit vote active", capped_display.value)
        self.assertIn("app frame-rate vote active", capped_display.value)

    def test_storage_probe_matches_data_user_zero_mount_on_android_16(self):
        runner = FakeRunner(
            {
                ("df", "/data"): (
                    "Filesystem       1K-blocks     Used Available Use% Mounted on\n"
                    "/dev/block/dm-57 111901664 81888668  29476128  74% /data/user/0\n",
                    0,
                    "",
                ),
            }
        )
        device = Device(serial="SERIAL-1", state="device")
        observations = collect_scan(
            AdbClient("adb", serial=device.serial, runner=runner), device
        )
        storage = next(item for item in observations if item.key == "storage.data")
        self.assertEqual(storage.status, "observed")
        self.assertEqual(storage.value, "74% used")

    def test_thermal_distinguishes_stale_cached_status_from_live_hal(self):
        dump = (
            "Thermal Status: 3\n"
            "Cached temperatures:\n"
            "\tTemperature{mValue=50.0, mType=3, mName=SKIN, mStatus=3}\n"
            "Current temperatures from HAL:\n"
            "\tTemperature{mValue=40.0, mType=3, mName=SKIN, mStatus=0}\n"
        )
        runner = FakeRunner({("dumpsys", "thermalservice"): (dump, 0, "")})
        device = Device(serial="SERIAL-1", state="device")
        observations = collect_scan(
            AdbClient("adb", serial=device.serial, runner=runner), device
        )
        thermal = next(item for item in observations if item.key == "thermal")
        self.assertEqual(thermal.status, "likely")
        self.assertIn("framework status 3", thermal.value)
        self.assertIn("live HAL status 0", thermal.value)
        self.assertIn("SKIN: 40 °C", thermal.value)

    def test_parse_supported_refresh_rates_handles_60_90_120_144(self):
        text = (
            "supportedRefreshRates [120.0, 90.0, 60.0], "
            "supportedModes [{id=1, fps=144.0}, {id=2, fps=60.0}]"
        )
        self.assertEqual(parse_supported_refresh_rates(text), (60, 90, 120, 144))

    def test_summarize_diagnosis_flags_compact_ram_animations_and_verify_dexopt(self):
        from redmipulse.models import Observation

        obs = [
            Observation("memory.total", "Total memory", "observed", "3646.5 MiB", ""),
            Observation("memory.available", "Available memory", "observed", "720.0 MiB", ""),
            Observation("ui.animation_scales", "Animations", "observed", "1.0, 1.0, 1.0", ""),
            Observation("runtime.dexopt", "ART", "likely", "30 speed-compiled; 350 uncompiled/verify-only", ""),
        ]
        summary = summarize_diagnosis(obs)
        joined = "\n".join(summary)
        self.assertIn("Compact RAM", joined)
        self.assertIn("Tight free memory", joined)
        self.assertIn("1.0×", joined)
        self.assertIn("uncompiled", joined)

    def test_scan_refuses_device_mismatch_before_any_command(self):
        device = Device(serial="SERIAL-2", state="device")

        for selected_serial in ("SERIAL-1", None):
            with self.subTest(selected_serial=selected_serial):
                runner = FakeRunner({})
                adb = AdbClient("adb", serial=selected_serial, runner=runner)
                with self.assertRaises(ValueError):
                    collect_scan(adb, device)

                self.assertEqual(runner.calls, [])

    def test_scan_refuses_unauthorized_device_before_any_command(self):
        runner = FakeRunner({})
        device = Device(serial="USB-TEST-0001", state="unauthorized")
        adb = AdbClient("adb", serial=device.serial, runner=runner)

        with self.assertRaises(ValueError) as raised:
            collect_scan(adb, device)

        # blindfold: spec — scans are allowed only after ADB authorization.
        self.assertEqual(str(raised.exception), "Only an authorized ADB device can be scanned")
        self.assertEqual(runner.calls, [])


if __name__ == "__main__":
    unittest.main()
