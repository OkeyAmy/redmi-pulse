"""CLI workflow tests verifying selection, Guided Speed Boost, benchmark, and LIFO undo."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from redmipulse.cli import (
    Services,
    _build_dynamic_fix_menu,
    _run_benchmark_workflow,
    _run_core_compile_workflow,
    _run_guided_boost_workflow,
    _run_undo_workflow,
    main,
)
from redmipulse.journal import LocalJournal
from redmipulse.models import CommandResult, Device, Observation
from tests.test_actions import FakeAdb, device_context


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

    def test_build_dynamic_fix_menu_adapts_to_capabilities_and_supported_rates(self):
        ctx = device_context(
            animation_scales=True,
            disable_window_blurs=True,
            wallpaper_animation=True,
            miui_refresh_rate=True,
            supported_refresh_rates=(60, 90, 120),
            hyperos_speed_mode=True,
            memory_oom_tuning=True,
            cached_apps_freezer=True,
            system_tracing_off=True,
            background_scans_off=True,
            call_path_protection=True,
            hyperos_rt_scheduler=True,
            hyperos_privacy_trim=True,
            art_compile=True,
            run_any_in_background=True,
        )
        menu = _build_dynamic_fix_menu(ctx)
        ids_and_vals = [(aid, val) for aid, _lbl, val, _np in menu]
        self.assertIn(("miui_refresh_rate", "90"), ids_and_vals)
        self.assertIn(("miui_refresh_rate", "120"), ids_and_vals)
        self.assertIn(("cached_apps_freezer", "enabled"), ids_and_vals)
        self.assertIn(("call_path_protection", None), ids_and_vals)
        self.assertIn(("hyperos_rt_scheduler", None), ids_and_vals)
        self.assertIn(("hyperos_privacy_trim", None), ids_and_vals)

        # Standard Android phone (no HyperOS, 60 Hz only) must exclude HyperOS/90Hz entries.
        plain_ctx = device_context(
            animation_scales=True,
            supported_refresh_rates=(60,),
            miui_refresh_rate=False,
            hyperos_speed_mode=False,
            hyperos_rt_scheduler=False,
            hyperos_privacy_trim=False,
        )
        plain_ids = {aid for aid, _lbl, _val, _np in _build_dynamic_fix_menu(plain_ctx)}
        self.assertNotIn("miui_refresh_rate", plain_ids)
        self.assertNotIn("hyperos_speed_mode", plain_ids)
        self.assertNotIn("hyperos_rt_scheduler", plain_ids)
        self.assertNotIn("hyperos_privacy_trim", plain_ids)

    def test_guided_boost_and_lifo_undo_workflows_execute_and_restore_end_to_end(self):
        ctx = device_context(
            animation_scales=True,
            disable_window_blurs=True,
            wallpaper_animation=True,
            miui_refresh_rate=True,
            supported_refresh_rates=(60, 90),
            hyperos_speed_mode=True,
            memory_oom_tuning=True,
            cached_apps_freezer=True,
            system_tracing_off=True,
            background_scans_off=True,
            call_path_protection=True,
            call_path_packages=("com.google.android.dialer", "com.android.phone"),
            hyperos_rt_scheduler=True,
            core_packages=("com.miui.home", "com.android.systemui"),
            hyperos_privacy_trim=True,
            total_ram_gib=3.56,
            art_compile=False,
        )
        device = ctx.device
        adb = FakeAdb(
            values={
                ("global", "window_animation_scale"): "1.0",
                ("global", "transition_animation_scale"): "1.0",
                ("global", "animator_duration_scale"): "1.0",
                ("global", "disable_window_blurs"): "0",
                ("global", "wallpaper_animation_supported"): "1",
                ("secure", "miui_refresh_rate"): "60",
                ("system", "min_refresh_rate"): "60",
                ("system", "peak_refresh_rate"): "60",
                ("system", "speed_mode"): "0",
                ("secure", "speed_mode_enable"): "0",
                ("global", "activity_starts_logging_enabled"): "1",
                ("global", "binder_calls_stats"): "1",
                ("dc", "interaction_jank_monitor", "enabled"): "true",
                ("global", "wifi_scan_always_enabled"): "1",
                ("global", "ble_scan_always_enabled"): "1",
                "deviceidle_whitelist": set(),
                ("bucket", "com.google.android.dialer"): "20",
                ("bucket", "com.android.phone"): "10",
                ("system", "rt_pkg_white_list"): "com.miui.home",
                ("global", "personalized_ad_enabled"): "3",
                ("secure", "upload_debug_log_pref"): "1",
                ("global", "OFFLINE_FIND_SCAN"): "1",
            }
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            journal = LocalJournal(Path(tmpdir))
            lines = []
            # Approve every action EXCEPT background_scans_off (index 7: yes..no..yes).
            answers = iter(["y", "y", "y", "y", "y", "y", "y", "y", "n", "y", "y", "y"])
            with patch("redmipulse.device.build_device_context", return_value=ctx), patch(
                "redmipulse.journal.LocalJournal", return_value=journal
            ):
                rc = _run_guided_boost_workflow(
                    adb, device, lambda _p: next(answers), lines.append
                )

            self.assertEqual(rc, 0)
            self.assertEqual(adb.values[("global", "window_animation_scale")], "0.5")
            self.assertEqual(adb.values[("secure", "miui_refresh_rate")], "90")
            self.assertEqual(adb.values[("system", "user_refresh_rate")], "90")
            self.assertEqual(adb.values[("global", "cached_apps_freezer")], "enabled")
            self.assertEqual(adb.values[("dc", "activity_manager", "max_cached_processes")], "24")
            self.assertEqual(adb.values[("global", "OFFLINE_FIND_SCAN")], "0")
            # Declined action must remain at original value and NOT be journaled.
            self.assertEqual(adb.values[("global", "wifi_scan_always_enabled")], "1")
            pending_ids = [r.action_id for r in journal.pending()]
            self.assertNotIn("background_scans_off", pending_ids)
            self.assertIn("cached_apps_freezer", pending_ids)
            self.assertTrue(any("11 setting change(s) applied & verified" in l for l in lines))

            # Verify LIFO Restore ALL on overlapping settings (apply display_refresh_rate 60 on top of 90).
            # Choose option len(pending)+1 == Restore ALL and confirm "y".
            from redmipulse.actions import apply_action

            ctx2 = device_context(standard_refresh_rate=True, supported_refresh_rates=(60, 90))
            apply_action("display_refresh_rate", adb, ctx2, journal, value="60", confirm=lambda _d: True)
            undo_all_choice = str(len(journal.pending()) + 1)
            undo_answers = iter([undo_all_choice, "y"])
            undo_lines = []
            with patch("redmipulse.journal.LocalJournal", return_value=journal):
                rc_undo = _run_undo_workflow(adb, device, lambda _p: next(undo_answers), undo_lines.append)

            self.assertEqual(rc_undo, 0)
            self.assertEqual(journal.pending(), [])
            # Must restore back to original 60 Hz (not 90 Hz from intermediate display_refresh_rate step).
            self.assertEqual(adb.values[("system", "peak_refresh_rate")], "60")
            self.assertNotIn(("global", "cached_apps_freezer"), adb.values)

    def test_benchmark_workflow_option_4_runs_live_swap_rate_and_handles_unavailable(self):
        device = Device("ABCDEF1234567890", "device", model="Redmi A3 Pro", transport="usb")
        lines = []

        class SwapMockAdb:
            def shell(self, *args, timeout=15):
                return CommandResult(
                    args,
                    0,
                    "pswpin 1000\npswpout 2000\n10.0 1.0\nSEP\n"
                    "pswpin 2024\npswpout 4048\n25.0 2.0\n",
                    "",
                    1,
                )

        rc = _run_benchmark_workflow(SwapMockAdb(), device, lambda _p: "4", lines.append)
        self.assertEqual(rc, 0)
        self.assertTrue(any("swap-in 0.938 GiB/h | swap-out 1.875 GiB/h" in l for l in lines))

        bad_lines = []

        class BadSwapAdb:
            def shell(self, *args, timeout=15):
                return CommandResult(args, 1, "", "denied", 1)

        rc_bad = _run_benchmark_workflow(BadSwapAdb(), device, lambda _p: "4", bad_lines.append)
        self.assertEqual(rc_bad, 0)
        self.assertTrue(any("Swap benchmark unavailable" in l for l in bad_lines))

    def test_guided_boost_stops_prompting_settings_after_exit_255_and_continues_allowed_fixes(self):
        ctx = device_context(
            animation_scales=True,
            disable_window_blurs=True,
            wallpaper_animation=True,
            miui_refresh_rate=True,
            supported_refresh_rates=(60, 90),
            hyperos_speed_mode=True,
            memory_oom_tuning=True,
            cached_apps_freezer=False,
            cached_apps_freezer_blocked_reason="Overridden by Xiaomi powmillet (persist.sys.powmillet.enable=true).",
            system_tracing_off=True,
            background_scans_off=True,
            call_path_protection=True,
            call_path_packages=("com.google.android.dialer", "com.android.phone"),
            hyperos_rt_scheduler=False,
            hyperos_rt_scheduler_blocked_reason="HyperOS TurboSched is disabled in firmware (persist.sys.turbosched.enable=false).",
            hyperos_privacy_trim=True,
            ad_bloat_containment=True,
            ad_bloat_packages=("com.miui.msa.global",),
            total_ram_gib=3.56,
            art_compile=False,
        )
        adb = FakeAdb(
            values={
                ("global", "window_animation_scale"): "1.0",
                ("global", "transition_animation_scale"): "1.0",
                ("global", "animator_duration_scale"): "1.0",
                "deviceidle_whitelist": set(),
                ("bucket", "com.google.android.dialer"): "20",
                ("bucket", "com.android.phone"): "5",
                ("com.miui.msa.global", "RUN_ANY_IN_BACKGROUND"): "allow",
                ("com.miui.msa.global", "RUN_IN_BACKGROUND"): "allow",
                ("bucket", "com.miui.msa.global"): "10",
            },
            fail_settings_put_255=True,
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            journal = LocalJournal(Path(tmpdir))
            prompts = []
            outputs = []
            # Only 4 prompts should happen: (1) animation_scale -> blocked, (2) memory_oom_tuning -> y,
            # (3) call_path_protection -> y, (4) ad_bloat_containment -> y.
            answers = iter(["y", "y", "y", "y"])

            def prompt_fn(text):
                prompts.append(text)
                return next(answers)

            with patch("redmipulse.device.build_device_context", return_value=ctx), patch(
                "redmipulse.journal.LocalJournal", return_value=journal
            ):
                rc = _run_guided_boost_workflow(adb, ctx.device, prompt_fn, outputs.append)

            self.assertEqual(rc, 0)
            self.assertEqual(len(prompts), 4)
            self.assertEqual(len(journal.pending()), 3)
            self.assertEqual(
                {r.action_id for r in journal.pending()},
                {"memory_oom_tuning", "call_path_protection", "ad_bloat_containment"},
            )
            self.assertTrue(any("powmillet" in l for l in outputs))
            self.assertTrue(any("TurboSched" in l for l in outputs))
            self.assertTrue(any("USB debugging (Security settings)" in l for l in outputs))
            self.assertTrue(any("3 setting change(s) applied & verified" in l for l in outputs))

    def test_guided_boost_skips_already_active_actions_without_inflating_count(self):
        ctx = device_context(
            animation_scales=True,
            disable_window_blurs=True,
            wallpaper_animation=True,
            art_compile=False,
        )
        adb = FakeAdb(
            values={
                # animation_scale and wallpaper_animation already match; only disable_window_blurs needs applying.
                ("global", "window_animation_scale"): "0.5",
                ("global", "transition_animation_scale"): "0.5",
                ("global", "animator_duration_scale"): "0.5",
                ("global", "disable_window_blurs"): "0",
                ("global", "wallpaper_animation_supported"): "0",
            }
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            journal = LocalJournal(Path(tmpdir))
            outputs = []
            prompts = []

            def prompt_fn(text):
                prompts.append(text)
                return "y"

            with patch("redmipulse.device.build_device_context", return_value=ctx), patch(
                "redmipulse.journal.LocalJournal", return_value=journal
            ):
                rc = _run_guided_boost_workflow(adb, ctx.device, prompt_fn, outputs.append)

            self.assertEqual(rc, 0)
            self.assertEqual(len(prompts), 1)
            self.assertEqual(len(journal.pending()), 1)
            self.assertEqual(journal.pending()[0].action_id, "disable_window_blurs")
            self.assertEqual(sum("Already active:" in l for l in outputs), 2)
            self.assertTrue(any("1 setting change(s) applied & verified" in l for l in outputs))

    def test_core_compile_workflow_caps_heavy_shared_runtimes_to_speed_profile(self):
        ctx = device_context(
            art_compile=True,
            core_packages=("com.miui.home", "com.google.android.gms", "com.android.vending"),
        )
        adb = FakeAdb(
            values={
                ("dexopt", "com.miui.home"): "verify",
                ("dexopt", "com.google.android.gms"): "verify",
                ("dexopt", "com.android.vending"): "verify",
            }
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            journal = LocalJournal(Path(tmpdir))
            lines = []
            answers = iter(["2", "y"])
            with patch("redmipulse.device.build_device_context", return_value=ctx), patch(
                "redmipulse.journal.LocalJournal", return_value=journal
            ):
                compiled = _run_core_compile_workflow(
                    adb, ctx.device, lambda _p: next(answers), lines.append
                )

            self.assertEqual(compiled, 3)
            self.assertEqual(adb.values[("dexopt", "com.miui.home")], "speed")
            self.assertEqual(adb.values[("dexopt", "com.google.android.gms")], "speed-profile")
            self.assertEqual(adb.values[("dexopt", "com.android.vending")], "speed-profile")
            self.assertTrue(any("capped from speed" in l for l in lines))


if __name__ == "__main__":
    unittest.main()
