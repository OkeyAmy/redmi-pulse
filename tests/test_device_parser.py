import unittest

from redmipulse.device import build_device_context, choose_device, connect_device
from redmipulse.models import CommandResult, DeviceContext
from redmipulse.parse import parse_devices


DEVICES = """\
List of devices attached
USB-TEST-0001 device usb:1-1 product:pond_y_global model:2409BRN2CG device:pond
192.168.1.133:5555 device product:pond_y_global model:2409BRN2CG device:pond
ABCDEF unauthorized usb:2-1
OFFLINE offline
"""


class DeviceParserTests(unittest.TestCase):
    def test_parses_ready_unauthorized_and_offline_rows_and_transports(self):
        devices = parse_devices(DEVICES)

        # blindfold: spec — the approved inventory fixture has four device rows.
        self.assertEqual(len(devices), 4)
        self.assertEqual(
            [device.state for device in devices],
            ["device", "device", "unauthorized", "offline"],
        )
        self.assertEqual(
            [device.transport for device in devices], ["usb", "tcpip", "usb", "unknown"]
        )
        # blindfold: golden — the synthetic inventory fixture supplies this model.
        self.assertEqual(devices[0].model, "2409BRN2CG")
        # blindfold: golden — the synthetic serial is retained for ADB pinning.
        self.assertEqual(devices[0].serial, "USB-TEST-0001")

    def test_empty_and_header_only_outputs_return_no_devices(self):
        self.assertEqual(parse_devices(""), [])
        self.assertEqual(parse_devices("List of devices attached\n\n"), [])

    def test_unknown_rows_are_skipped_instead_of_fabricating_a_device(self):
        self.assertEqual(
            parse_devices("List of devices attached\nnot-a-device-row\n"), []
        )

    def test_malformed_row_does_not_hide_later_valid_devices(self):
        devices = parse_devices(
            "List of devices attached\n"
            "USB-TEST-0001 device usb:1-1\n"
            "malformed-row\n"
            "192.0.2.10:5555 device\n"
        )

        self.assertEqual([device.serial for device in devices], ["USB-TEST-0001", "192.0.2.10:5555"])

    def test_chooser_always_prompts_even_for_a_single_device(self):
        device = parse_devices(
            "List of devices attached\nUSB-TEST-0001 device usb:1-1 model:Redmi\n"
        )[0]
        prompts = []
        output = []

        selected = choose_device(
            [device], input_fn=lambda prompt: prompts.append(prompt) or "1",
            output_fn=output.append,
        )

        self.assertIs(selected, device)
        self.assertEqual(len(prompts), 1)  # blindfold: chooser contract requires a prompt
        self.assertTrue(any("1" in line for line in output))
        self.assertTrue(all(device.serial not in line for line in output))

    def test_chooser_rejects_bad_indexes_and_does_not_select_unready_devices(self):
        devices = parse_devices(
            "List of devices attached\nABCDEF unauthorized usb:2-1\n"
            "USB-TEST-0001 device usb:1-1\n"
        )
        answers = iter(["", "x", "3", "1", "2"])
        output = []

        selected = choose_device(
            devices, input_fn=lambda _prompt: next(answers), output_fn=output.append
        )

        self.assertIs(selected, devices[1])
        self.assertIn("That device is unauthorized; only an authorized device can be scanned.", output)
        self.assertIn("Enter one of the listed device numbers.", output)
        self.assertIn("That number is not in the device list.", output)
        self.assertNotIn("ABCDEF", "\n".join(output))

    def test_connect_device_builds_serial_pinned_client_with_injected_runner(self):
        calls = []

        def runner(args, timeout=15):
            calls.append(tuple(args))
            return CommandResult(tuple(args), 0, "ok", "", 1)

        device = parse_devices("List of devices attached\nUSB-TEST-0001 device\n")[0]
        adb = connect_device("adb", device, runner=runner)
        adb.shell("getprop", "ro.product.model")

        self.assertEqual(
            calls,
            [("adb", "-s", "USB-TEST-0001", "shell", "getprop", "ro.product.model")],
        )

    def test_build_device_context_contains_device_and_scan_observations(self):
        from redmipulse.adb import AdbClient

        class FakeRunner:
            def __call__(self, args, timeout=15):
                args = tuple(args)
                command = args[4:]
                outputs = {
                    ("getprop", "ro.product.model"): "Redmi Note 13\n",
                    ("getprop", "ro.build.version.release"): "14\n",
                    ("getprop", "ro.build.fingerprint"): "redmi/build\n",
                    ("dumpsys", "meminfo"): "",
                    ("cat", "/proc/meminfo"): "MemTotal: 1024 kB\nMemAvailable: 512 kB\n",
                    ("dumpsys", "thermalservice"): "",
                    ("dumpsys", "battery"): "",
                    ("df", "/data"): "",
                    ("settings", "get", "system", "min_refresh_rate"): "null\n",
                    ("settings", "get", "system", "peak_refresh_rate"): "null\n",
                    ("dumpsys", "display"): "",
                }
                return CommandResult(args, 0, outputs.get(command, ""), "", 1)

        device = parse_devices("List of devices attached\nUSB-TEST-0001 device\n")[0]
        context = build_device_context(
            AdbClient("adb", serial=device.serial, runner=FakeRunner()), device
        )

        self.assertIsInstance(context, DeviceContext)
        self.assertEqual(context.device, device)
        self.assertTrue(context.observations)

    def test_build_device_context_populates_real_capabilities(self):
        from redmipulse.adb import AdbClient

        class RichRunner:
            def __call__(self, args, timeout=15):
                args = tuple(args)
                command = args[4:]
                outputs = {
                    ("settings", "get", "global", "window_animation_scale"): "1.0\n",
                    ("settings", "get", "global", "transition_animation_scale"): "1.0\n",
                    ("settings", "get", "global", "animator_duration_scale"): "1.0\n",
                    ("settings", "get", "global", "disable_window_blurs"): "0\n",
                    ("settings", "get", "global", "wallpaper_animation_supported"): "1\n",
                    ("settings", "get", "secure", "miui_refresh_rate"): "60\n",
                    ("settings", "get", "system", "speed_mode"): "0\n",
                    ("device_config", "get", "activity_manager", "max_cached_processes"): "16\n",
                    ("settings", "get", "global", "cached_apps_freezer"): "enabled\n",
                    ("settings", "get", "global", "activity_starts_logging_enabled"): "1\n",
                    ("device_config", "get", "interaction_jank_monitor", "enabled"): "true\n",
                    ("settings", "get", "global", "wifi_scan_always_enabled"): "1\n",
                    ("settings", "get", "global", "ble_scan_always_enabled"): "1\n",
                    ("cmd", "deviceidle", "whitelist"): "user,com.android.phone,1001\n",
                    ("settings", "get", "system", "rt_pkg_white_list"): "com.whatsapp\n",
                    ("settings", "get", "global", "personalized_ad_enabled"): "1\n",
                    ("settings", "get", "secure", "upload_debug_log_pref"): "1\n",
                    ("getprop", "persist.sys.powmillet.enable"): "false\n",
                    ("getprop", "persist.sys.turbosched.enable"): "true\n",
                    ("pm", "path", "com.miui.msa.global"): "package:/system/app/MSA/MSA.apk\n",
                    ("pm", "path", "com.google.android.gms"): "package:/product/priv-app/PrebuiltGmsCore/PrebuiltGmsCore.apk\n",
                    ("dumpsys", "display"): "supportedRefreshRates [120.0, 90.0, 60.0]\n",
                    ("cat", "/proc/meminfo"): "MemTotal: 8192000 kB\n",
                    ("cmd", "appops", "get", "com.android.settings", "RUN_ANY_IN_BACKGROUND"): "RUN_ANY_IN_BACKGROUND: allow\n",
                    ("dumpsys", "package", "dexopt"): "arm64: [status=verify]\n",
                    ("cmd", "package", "resolve-activity", "--brief", "-c", "android.intent.category.HOME", "-a", "android.intent.action.MAIN"): "com.example.launcher/.Home\n",
                    ("cmd", "role", "get-role-holders", "android.app.role.DIALER"): "com.example.dialer\n",
                    ("settings", "get", "secure", "default_input_method"): "com.example.ime/.LatinIME\n",
                    ("pm", "path", "com.android.systemui"): "package:/system/priv-app/SystemUI.apk\n",
                    (
                        "cmd",
                        "package",
                        "query-activities",
                        "--brief",
                        "--user",
                        "0",
                        "-a",
                        "android.intent.action.MAIN",
                        "-c",
                        "android.intent.category.LAUNCHER",
                    ): "com.android.settings/.MainSettings\n",
                }
                return CommandResult(args, 0, outputs.get(command, ""), "", 1)

        device = parse_devices("List of devices attached\nUSB-TEST-0001 device\n")[0]
        context = build_device_context(
            AdbClient("adb", serial=device.serial, runner=RichRunner()), device
        )
        self.assertTrue(context.capabilities["animation_scales"])
        self.assertTrue(context.capabilities["disable_window_blurs"])
        self.assertTrue(context.capabilities["wallpaper_animation"])
        self.assertTrue(context.capabilities["miui_refresh_rate"])
        self.assertTrue(context.capabilities["standard_refresh_rate"])
        self.assertTrue(context.capabilities["hyperos_speed_mode"])
        self.assertEqual(context.capabilities["supported_refresh_rates"], (60, 90, 120))
        self.assertGreater(context.capabilities["total_ram_gib"], 7.0)
        self.assertTrue(context.capabilities["run_any_in_background"])
        self.assertTrue(context.capabilities["art_compile"])
        self.assertTrue(context.capabilities["memory_oom_tuning"])
        self.assertTrue(context.capabilities["cached_apps_freezer"])
        self.assertTrue(context.capabilities["system_tracing_off"])
        self.assertTrue(context.capabilities["background_scans_off"])
        self.assertTrue(context.capabilities["call_path_protection"])
        self.assertTrue(context.capabilities["hyperos_rt_scheduler"])
        self.assertTrue(context.capabilities["hyperos_privacy_trim"])
        self.assertTrue(context.capabilities["ad_bloat_containment"])
        self.assertEqual(context.capabilities["ad_bloat_packages"], ("com.miui.msa.global",))
        self.assertIn("com.google.android.gms", context.capabilities["core_packages"])
        self.assertEqual(context.capabilities["launchable_packages"], ("com.android.settings",))
        self.assertIn("com.example.launcher", context.capabilities["core_packages"])
        self.assertIn("com.example.dialer", context.capabilities["core_packages"])
        self.assertIn("com.example.ime", context.capabilities["core_packages"])
        self.assertIn("com.android.systemui", context.capabilities["core_packages"])

    def test_build_device_context_marks_unavailable_capabilities_false_on_non_xiaomi_device(self):
        from redmipulse.adb import AdbClient

        class GenericRunner:
            def __call__(self, args, timeout=15):
                args = tuple(args)
                command = args[4:]
                if command[:1] == ("device_config",):
                    return CommandResult(args, 1, "", "SecurityException", 1)
                if command[:2] == ("cmd", "deviceidle"):
                    return CommandResult(args, 1, "", "unavailable", 1)
                outputs = {
                    ("settings", "get", "secure", "miui_refresh_rate"): "null\n",
                    ("settings", "get", "system", "speed_mode"): "null\n",
                    ("settings", "get", "system", "rt_pkg_white_list"): "null\n",
                    ("settings", "get", "global", "personalized_ad_enabled"): "null\n",
                    ("settings", "get", "secure", "upload_debug_log_pref"): "null\n",
                    ("dumpsys", "display"): "supportedRefreshRates [60.0]\n",
                    ("cat", "/proc/meminfo"): "MemTotal: 4096000 kB\n",
                }
                return CommandResult(args, 0, outputs.get(command, "null\n"), "", 1)

        device = parse_devices("List of devices attached\nGENERIC-0001 device\n")[0]
        context = build_device_context(
            AdbClient("adb", serial=device.serial, runner=GenericRunner()), device
        )
        self.assertFalse(context.capabilities["miui_refresh_rate"])
        self.assertFalse(context.capabilities["standard_refresh_rate"])
        self.assertFalse(context.capabilities["hyperos_speed_mode"])
        self.assertFalse(context.capabilities["memory_oom_tuning"])
        self.assertFalse(context.capabilities["system_tracing_off"])
        self.assertFalse(context.capabilities["call_path_protection"])
        self.assertFalse(context.capabilities["hyperos_rt_scheduler"])
        self.assertFalse(context.capabilities["hyperos_privacy_trim"])
        self.assertEqual(context.capabilities["supported_refresh_rates"], (60,))

    def test_build_device_context_gates_powmillet_and_turbosched_and_discovers_bloat(self):
        from redmipulse.adb import AdbClient

        class HyperOsGatedRunner:
            def __call__(self, args, timeout=15):
                args = tuple(args)
                command = args[4:]
                outputs = {
                    ("settings", "get", "global", "cached_apps_freezer"): "enabled\n",
                    ("getprop", "persist.sys.powmillet.enable"): "true\n",
                    ("settings", "get", "system", "rt_pkg_white_list"): "com.whatsapp\n",
                    ("getprop", "persist.sys.turbosched.enable"): "false\n",
                    ("cmd", "appops", "get", "com.android.settings", "RUN_ANY_IN_BACKGROUND"): "Default mode: allow\n",
                    ("pm", "path", "com.miui.msa.global"): "package:/system/app/MSA/MSA.apk\n",
                    ("pm", "path", "com.miui.android.fashiongallery"): "package:/product/priv-app/Fashion/Fashion.apk\n",
                }
                if command[:2] == ("pm", "path") and command not in outputs:
                    return CommandResult(args, 1, "", "", 1)
                return CommandResult(args, 0, outputs.get(command, "null\n"), "", 1)

        device = parse_devices("List of devices attached\nHYPER-0001 device\n")[0]
        ctx = build_device_context(
            AdbClient("adb", serial=device.serial, runner=HyperOsGatedRunner()), device
        )
        self.assertFalse(ctx.capabilities["cached_apps_freezer"])
        self.assertIn("powmillet", ctx.capabilities["cached_apps_freezer_blocked_reason"])
        self.assertFalse(ctx.capabilities["hyperos_rt_scheduler"])
        self.assertIn("TurboSched", ctx.capabilities["hyperos_rt_scheduler_blocked_reason"])
        self.assertTrue(ctx.capabilities["ad_bloat_containment"])
        self.assertEqual(
            ctx.capabilities["ad_bloat_packages"],
            ("com.miui.msa.global", "com.miui.android.fashiongallery"),
        )


if __name__ == "__main__":
    unittest.main()
