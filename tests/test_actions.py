import tempfile
import unittest
from pathlib import Path

from redmipulse.actions import (
    ACTION_REGISTRY,
    _checked_shell,
    apply_action,
    apply_animation_scale,
    recover_pending,
    restrict_background,
    restore_action,
)
from redmipulse.journal import ActionJournal, LocalJournal
from redmipulse.models import CommandResult, Device, DeviceContext


class FakeAdb:
    def __init__(self, values=None, fail_on=(), override_reads=None):
        self.serial = "FAKE-DEVICE-12345"
        self.values = dict(values or {})
        self.fail_on = set(fail_on)
        self.override_reads = dict(override_reads or {})
        self.calls = []
        self.timeouts = []

    def shell(self, *args, timeout=15):
        self.calls.append(tuple(args))
        self.timeouts.append(timeout)
        command = tuple(args)
        if command in self.fail_on:
            return CommandResult(command, 1, "", "simulated failure", 1)

        if args[0] == "settings" and args[1] == "get":
            key = args[3]
            if key in self.override_reads:
                override = self.override_reads[key]
                if isinstance(override, list):
                    stdout = override.pop(0) if override else self.values.get(key, "null")
                else:
                    stdout = override
            else:
                stdout = self.values.get(key, "null")
            return CommandResult(command, 0, stdout, "", 1)
        if args[0] == "settings" and args[1] == "put":
            self.values[args[3]] = args[4]
            return CommandResult(command, 0, "", "", 1)
        if args[0] == "settings" and args[1] == "delete":
            self.values.pop(args[3], None)
            return CommandResult(command, 0, "", "", 1)
        if args[0] == "cmd" and len(args) >= 4 and args[1] == "appops" and args[2] == "get":
            package, operation = args[3], args[4]
            if (package, operation) in self.override_reads:
                stdout = self.override_reads[(package, operation)]
                return CommandResult(command, 0, stdout, "", 1)
            mode = self.values.get((package, operation), "default")
            return CommandResult(
                command,
                0,
                f"{operation}: {mode}\n",
                "",
                1,
            )
        if args[0] == "cmd" and len(args) >= 5 and args[1] == "appops" and args[2] == "set":
            self.values[(args[3], args[4])] = args[5]
            return CommandResult(command, 0, "", "", 1)
        if args[0] == "dumpsys" and len(args) >= 3 and args[1] == "package":
            pkg = args[2]
            status = self.values.get(("dexopt", pkg), "verify")
            return CommandResult(command, 0, f"arm64: [status={status}] [reason=vdex]\n", "", 1)
        if args[0] == "cmd" and len(args) >= 4 and args[1] == "package" and args[2] == "compile":
            pkg = args[-1]
            if "--reset" in args:
                self.values[("dexopt", pkg)] = "verify"
            else:
                mode = args[4] if len(args) > 4 and args[3] == "-m" else "speed-profile"
                self.values[("dexopt", pkg)] = mode
            return CommandResult(command, 0, "Success\n", "", 1)
        if args[0] == "cmd" and len(args) == 3 and args[1] == "looper_stats":
            self.values["looper_stats"] = args[2]
            return CommandResult(command, 0, "", "", 1)
        if args[0] == "cmd" and args[1:3] == ("display", "get-match-content-frame-rate-pref"):
            pref = self.values.get("match_content_frame_rate", "1")
            return CommandResult(command, 0, f"Match content frame rate type: {pref}\n", "", 1)
        if args[0] == "cmd" and args[1:3] == ("display", "set-match-content-frame-rate-pref"):
            self.values["match_content_frame_rate"] = args[3]
            return CommandResult(command, 0, "", "", 1)
        if args[0] == "cmd" and args[1:3] == ("power", "set-adaptive-power-saver-enabled"):
            self.values["adaptive_power_saver"] = args[3]
            return CommandResult(command, 0, "", "", 1)
        if args[0] == "cmd" and args[1:3] == ("deviceidle", "whitelist"):
            wl = set(self.values.get("deviceidle_whitelist", set()))
            if len(args) == 3:
                out = "\n".join(f"user,{p},10000" for p in sorted(wl))
                return CommandResult(command, 0, out + ("\n" if out else ""), "", 1)
            arg = args[3]
            if arg.startswith("+"):
                wl.add(arg[1:])
            elif arg.startswith("-"):
                wl.discard(arg[1:])
            self.values["deviceidle_whitelist"] = wl
            return CommandResult(command, 0, "", "", 1)
        if args[0] == "am" and args[1] == "get-standby-bucket":
            bucket = self.values.get(("bucket", args[2]), "10")
            return CommandResult(command, 0, f"{bucket}\n", "", 1)
        if args[0] == "am" and args[1] == "set-standby-bucket":
            name_to_code = {"active": "10", "working_set": "20", "frequent": "30", "rare": "40", "restricted": "45"}
            self.values[("bucket", args[2])] = name_to_code.get(args[3], args[3])
            return CommandResult(command, 0, "", "", 1)
        if args[0] == "device_config":
            subcmd, namespace, key = args[1], args[2], args[3]
            if subcmd == "get":
                if (namespace, key) in self.override_reads:
                    override = self.override_reads[(namespace, key)]
                    stdout = override.pop(0) if isinstance(override, list) else override
                else:
                    stdout = self.values.get(("dc", namespace, key), "null")
                return CommandResult(command, 0, stdout, "", 1)
            if subcmd == "put":
                self.values[("dc", namespace, key)] = args[4]
                return CommandResult(command, 0, "", "", 1)
            if subcmd == "delete":
                self.values.pop(("dc", namespace, key), None)
                return CommandResult(command, 0, "", "", 1)
        raise AssertionError(f"Unexpected shell command: {command!r}")


def device_context(**capabilities):
    return DeviceContext(
        Device(serial="FAKE-DEVICE-12345", state="device"),
        capabilities=capabilities,
    )


class ActionTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.journal = LocalJournal(Path(self.temporary_directory.name))
        self.context = device_context(animation_scales=True)

    def tearDown(self):
        self.temporary_directory.cleanup()

    def test_animation_action_applies_and_restores_exact_snapshot(self):
        keys = (
            "window_animation_scale",
            "transition_animation_scale",
            "animator_duration_scale",
        )
        adb = FakeAdb(
            values={
                "window_animation_scale": "1.0",
                "transition_animation_scale": "0.75",
                # The missing animator key must be deleted, not set to a guessed default.
            }
        )

        result = apply_action(
            "animation_scale",
            adb,
            self.context,
            self.journal,
            value="0.5",
            confirm=lambda _details: True,
        )

        self.assertTrue(result.applied)
        self.assertTrue(result.verified)
        for key in keys:
            self.assertEqual(
                adb.values.get(key),
                "0.5",  # blindfold: spec — the selected animation-scale value is written to each key
            )
        restored = restore_action(adb, self.journal, self.journal.records()[0])
        self.assertTrue(restored.verified)
        self.assertEqual(
            adb.values["window_animation_scale"],
            "1.0",  # blindfold: invariant — restore returns the seeded prior value exactly
        )
        self.assertEqual(
            adb.values["transition_animation_scale"],
            "0.75",  # blindfold: invariant — restore returns each seeded prior value exactly
        )
        self.assertNotIn("animator_duration_scale", adb.values)
        self.assertEqual(self.journal.pending(), [])

    def test_declined_confirmation_does_not_mutate_or_leave_pending_record(self):
        adb = FakeAdb(values={"window_animation_scale": "1"})
        pending_seen_during_confirmation = []

        def decline_after_inspecting(details):
            pending_seen_during_confirmation.extend(self.journal.pending())
            self.assertEqual(
                details["old_value"]["window_animation_scale"],
                "1",  # blindfold: invariant — the confirmation shows the captured current setting
            )
            return False

        result = apply_action(
            "animation_scale",
            adb,
            self.context,
            self.journal,
            value="0.5",
            confirm=decline_after_inspecting,
        )

        self.assertFalse(result.applied)
        self.assertEqual(len(pending_seen_during_confirmation), 1)
        self.assertEqual(
            adb.values["window_animation_scale"],
            "1",  # blindfold: invariant — declined confirmation leaves the seeded value unchanged
        )
        self.assertEqual(self.journal.pending(), [])
        self.assertFalse(any(call[:2] == ("settings", "put") for call in adb.calls))

    def test_failed_write_rolls_back_and_keeps_journal_recoverable_if_rollback_fails(self):
        failed_write = ("settings", "put", "global", "window_animation_scale", "0.5")
        failed_restore = ("settings", "put", "global", "window_animation_scale", "1")
        adb = FakeAdb(
            values={"window_animation_scale": "1"},
            fail_on=(failed_write, failed_restore),
        )

        result = apply_action(
            "animation_scale",
            adb,
            self.context,
            self.journal,
            value="0.5",
            confirm=lambda _details: True,
        )

        self.assertFalse(result.verified)
        self.assertEqual(len(self.journal.pending()), 1)
        self.assertIn(failed_restore, adb.calls)

    def test_failed_write_is_rolled_back_when_restore_succeeds(self):
        failed_write = ("settings", "put", "global", "window_animation_scale", "0.5")
        adb = FakeAdb(
            values={"window_animation_scale": "1"},
            fail_on=(failed_write,),
        )

        result = apply_action(
            "animation_scale",
            adb,
            self.context,
            self.journal,
            value="0.5",
            confirm=lambda _details: True,
        )

        self.assertFalse(result.verified)
        self.assertEqual(
            adb.values["window_animation_scale"],
            "1",  # blindfold: invariant — successful rollback restores the seeded prior value
        )
        self.assertEqual(self.journal.pending(), [])

    def test_readback_mismatch_triggers_restore(self):
        adb = FakeAdb(
            values={"window_animation_scale": "1"},
            override_reads={"window_animation_scale": ["1", "0.25", "1"]},
        )

        result = apply_action(
            "animation_scale",
            adb,
            self.context,
            self.journal,
            value="0.5",
            confirm=lambda _details: True,
        )

        self.assertFalse(result.verified)
        self.assertEqual(
            adb.values["window_animation_scale"],
            "1",  # blindfold: invariant — mismatch rollback restores the seeded prior value
        )
        self.assertEqual(self.journal.pending(), [])

    def test_interrupted_record_is_listed_and_restored_on_recovery(self):
        serial = self.context.device.serial
        self.journal.create_pending(
            device_serial=serial,
            action_id="animation_scale",
            setting="animation_scales",
            package=None,
            operation="set",
            old_value={
                "window_animation_scale": "1",
                "transition_animation_scale": None,
                "animator_duration_scale": "1",
            },
            new_value="0.5",
            restore_operation={
                "kind": "animation_scales",
                "keys": [
                    "window_animation_scale",
                    "transition_animation_scale",
                    "animator_duration_scale",
                ],
            },
        )
        adb = FakeAdb(values={key: "0.5" for key in (
            "window_animation_scale",
            "transition_animation_scale",
            "animator_duration_scale",
        )})
        record = self.journal.pending()[0]

        outcomes = recover_pending(
            adb,
            self.journal,
            device_key=record.device_key,
            confirm=lambda pending: pending.record_id == record.record_id,
        )

        self.assertEqual(len(outcomes), 1)
        self.assertTrue(outcomes[0].verified)
        self.assertEqual(
            adb.values["window_animation_scale"],
            "1",  # blindfold: invariant — recovery restores the saved original value
        )
        self.assertNotIn("transition_animation_scale", adb.values)
        self.assertEqual(self.journal.pending(), [])

    def test_appop_restores_exact_prior_mode_and_requires_selected_launchable_app(self):
        package = "com.example.reader"
        context = device_context(
            run_any_in_background=True,
            launchable_packages=(package,),
        )
        adb = FakeAdb(values={(package, "RUN_ANY_IN_BACKGROUND"): "foreground"})

        result = apply_action(
            "background_restriction",
            adb,
            context,
            self.journal,
            package=package,
            confirm=lambda _details: True,
        )

        self.assertTrue(result.verified)
        self.assertEqual(
            adb.values[(package, "RUN_ANY_IN_BACKGROUND")],
            "ignore",  # blindfold: spec — the opt-in restriction writes the app-op mode "ignore"
        )
        restored = restore_action(adb, self.journal, self.journal.records()[0])
        self.assertTrue(restored.verified)
        self.assertEqual(
            adb.values[(package, "RUN_ANY_IN_BACKGROUND")],
            "foreground",  # blindfold: invariant — undo restores the exact captured mode
        )

    def test_cli_facing_action_functions_return_action_results(self):
        journal = ActionJournal(root=Path(self.temporary_directory.name) / "cli")
        adb = FakeAdb(values={"window_animation_scale": "1"})

        result = apply_animation_scale(
            adb,
            journal,
            "0.5",
            lambda details: details["new_value"] == "0.5",
        )

        self.assertTrue(result.verified)
        self.assertEqual(
            journal.pending()[0].action_id,
            "animation_scale",  # blindfold: contract — the first confirmed action has this registry ID
        )

        app_package = "com.example.reader"
        adb.values[(app_package, "RUN_ANY_IN_BACKGROUND")] = "default"
        restricted = restrict_background(
            adb,
            journal,
            app_package,
            lambda details: details["package"] == app_package,
        )
        self.assertTrue(restricted.verified)
        self.assertEqual(
            adb.values[(app_package, "RUN_ANY_IN_BACKGROUND")],
            "ignore",  # blindfold: spec — the opt-in restriction requests the "ignore" mode
        )

    def test_blank_settings_read_is_not_treated_as_an_absent_key(self):
        adb = FakeAdb(
            values={"window_animation_scale": "1"},
            override_reads={"window_animation_scale": ""},
        )

        result = apply_animation_scale(
            adb,
            self.journal,
            "0.5",
            lambda _details: True,
        )

        self.assertFalse(result.applied)
        self.assertEqual(
            adb.values["window_animation_scale"],
            "1",  # blindfold: invariant — an unreadable key cannot authorize a change
        )
        self.assertEqual(self.journal.pending(), [])

    def test_malformed_package_is_rejected_before_any_adb_call(self):
        adb = FakeAdb()
        context = device_context(
            run_any_in_background=True,
            launchable_packages=("com.example.reader;reboot",),
        )

        with self.assertRaises(ValueError):
            apply_action(
                "background_restriction",
                adb,
                context,
                self.journal,
                package="com.example.reader;reboot",
                confirm=lambda _details: True,
            )

        self.assertEqual(adb.calls, [])
        self.assertEqual(self.journal.pending(), [])

    def test_action_registry_contains_only_allowlisted_reversible_actions(self):
        self.assertEqual(
            set(ACTION_REGISTRY),
            {
                "animation_scale",
                "disable_window_blurs",
                "wallpaper_animation",
                "miui_refresh_rate",
                "display_refresh_rate",
                "hyperos_speed_mode",
                "background_restriction",
                "art_compile",
                "memory_oom_tuning",
                "system_tracing_off",
                "background_scans_off",
                "call_path_protection",
                "hyperos_rt_scheduler",
                "hyperos_privacy_trim",
                "cached_apps_freezer",
            },
        )

    def test_blur_miui_refresh_and_art_compile_apply_and_restore(self):
        pkg = "com.example.reader"
        ctx = device_context(
            disable_window_blurs=True,
            miui_refresh_rate=True,
            art_compile=True,
            launchable_packages=(pkg,),
        )
        adb = FakeAdb(
            values={
                "disable_window_blurs": "0",
                "miui_refresh_rate": "60",
                ("dexopt", pkg): "verify",
            }
        )

        blur_res = apply_action(
            "disable_window_blurs", adb, ctx, self.journal, value="1", confirm=lambda _d: True
        )
        self.assertTrue(blur_res.verified)
        self.assertEqual(adb.values["disable_window_blurs"], "1")

        hz_res = apply_action(
            "miui_refresh_rate", adb, ctx, self.journal, value="90", confirm=lambda _d: True
        )
        self.assertTrue(hz_res.verified)
        self.assertEqual(adb.values["miui_refresh_rate"], "90")

        art_res = apply_action(
            "art_compile", adb, ctx, self.journal, value="speed-profile", package=pkg, confirm=lambda _d: True
        )
        self.assertTrue(art_res.verified)
        self.assertEqual(adb.values[("dexopt", pkg)], "speed-profile")

        for record in list(self.journal.pending()):
            restored = restore_action(adb, self.journal, record)
            self.assertTrue(restored.verified)

        self.assertEqual(adb.values["disable_window_blurs"], "0")
        self.assertEqual(adb.values["miui_refresh_rate"], "60")
        self.assertEqual(adb.values[("dexopt", pkg)], "verify")
        self.assertEqual(self.journal.pending(), [])

    def test_appop_parses_no_operations_default_mode_allow(self):
        pkg = "com.example.reader"
        adb = FakeAdb(
            override_reads={(pkg, "RUN_ANY_IN_BACKGROUND"): "No operations.\nDefault mode: allow\n"}
        )
        from redmipulse.actions import _read_appop

        self.assertEqual(_read_appop(adb, pkg), "allow")

    def test_120hz_standard_display_and_hyperos_speed_mode_apply_and_restore(self):
        ctx = device_context(
            miui_refresh_rate=True,
            standard_refresh_rate=True,
            hyperos_speed_mode=True,
            supported_refresh_rates=(60, 90, 120),
        )
        adb = FakeAdb(
            values={
                "miui_refresh_rate": "60",
                "min_refresh_rate": "60",
                "peak_refresh_rate": "60",
                "speed_mode": "0",
                "speed_mode_enable": "0",
            }
        )

        # Unsupported 144 Hz must be rejected when panel reports (60, 90, 120).
        with self.assertRaises(ValueError):
            apply_action("miui_refresh_rate", adb, ctx, self.journal, value="144", confirm=lambda _d: True)

        hz_res = apply_action("miui_refresh_rate", adb, ctx, self.journal, value="120", confirm=lambda _d: True)
        self.assertTrue(hz_res.verified)
        self.assertEqual(adb.values["miui_refresh_rate"], "120")

        aosp_hz = apply_action("display_refresh_rate", adb, ctx, self.journal, value="120", confirm=lambda _d: True)
        self.assertTrue(aosp_hz.verified)
        self.assertEqual(adb.values["peak_refresh_rate"], "120")

        spd_res = apply_action("hyperos_speed_mode", adb, ctx, self.journal, value="1", confirm=lambda _d: True)
        self.assertTrue(spd_res.verified)
        self.assertEqual(adb.values["speed_mode"], "1")
        self.assertEqual(adb.values["speed_mode_enable"], "1")

        for record in reversed(list(self.journal.pending())):
            self.assertTrue(restore_action(adb, self.journal, record).verified)

        self.assertEqual(adb.values["miui_refresh_rate"], "60")
        self.assertEqual(adb.values["peak_refresh_rate"], "60")
        self.assertEqual(adb.values["speed_mode"], "0")
        self.assertEqual(adb.values["speed_mode_enable"], "0")

    def test_action_commands_never_contain_forbidden_command_roots(self):
        adb = FakeAdb(values={"window_animation_scale": "1"})
        apply_action(
            "animation_scale",
            adb,
            self.context,
            self.journal,
            value="0.5",
            confirm=lambda _details: True,
        )

        forbidden_roots = {
            "pm",  # Includes both forbidden package-manager subcommands: uninstall and clear.
            "fastboot",
            "reboot",
            "wipe",
            "format",
            "setprop",
            "rm",
        }
        roots_sent = {call[0] for call in adb.calls}
        self.assertEqual(roots_sent & forbidden_roots, set())  # blindfold: action policy permits settings/appops only
        self.assertEqual(roots_sent, {"settings"})  # blindfold: this test invokes animation settings only

    def test_forbidden_command_prefixes_are_rejected_before_adb(self):
        adb = FakeAdb()
        forbidden_commands = (
            (),
            ("pm", "uninstall", "com.example.reader"),
            ("pm", "clear", "com.example.reader"),
            ("fastboot", "reboot"),
            ("reboot",),
            ("wipe",),
            ("format",),
            ("setprop", "persist.example", "1"),
            ("rm", "/data/example"),
        )

        for command in forbidden_commands:
            with self.subTest(command=command):
                with self.assertRaises(ValueError):
                    _checked_shell(adb, *command)

        self.assertEqual(adb.calls, [])

    def test_device_config_rejects_non_allowlisted_namespace_or_key(self):
        adb = FakeAdb()
        disallowed = (
            ("device_config", "put", "runtime_native", "metrics.write-to-statsd", "false"),
            ("device_config", "put", "activity_manager", "disable_app_profiler_pss_profiling", "true"),
            ("device_config", "delete", "systemui", "notification_memory_logging_enabled"),
            ("cmd", "looper_stats", "dump"),
        )
        for command in disallowed:
            with self.subTest(command=command):
                with self.assertRaises(ValueError):
                    _checked_shell(adb, *command)
        self.assertEqual(adb.calls, [])

    def test_memory_oom_tuning_adapts_to_ram_and_restores_exact_prior_state(self):
        # Low-RAM (<= 4.5 GiB) device sets all 5 keys and deletes unset ones on undo.
        low_ram_ctx = device_context(memory_oom_tuning=True, total_ram_gib=3.56)
        adb = FakeAdb(values={("dc", "activity_manager", "use_oom_re_ranking"): "false"})

        res = apply_action("memory_oom_tuning", adb, low_ram_ctx, self.journal, confirm=lambda _d: True)
        self.assertTrue(res.verified)
        self.assertEqual(adb.values[("dc", "activity_manager", "max_cached_processes")], "24")
        self.assertEqual(adb.values[("dc", "activity_manager", "low_swap_threshold_percent")], "0.25")
        self.assertEqual(adb.values[("dc", "activity_manager", "proactive_kills_enabled")], "true")

        restored = restore_action(adb, self.journal, self.journal.pending()[0])
        self.assertTrue(restored.verified)
        self.assertEqual(adb.values[("dc", "activity_manager", "use_oom_re_ranking")], "false")
        self.assertNotIn(("dc", "activity_manager", "max_cached_processes"), adb.values)
        self.assertNotIn(("dc", "activity_manager", "proactive_kills_enabled"), adb.values)

        # High-RAM (> 4.5 GiB) device skips max_cached_processes and low_swap_threshold_percent.
        high_ram_adb = FakeAdb()
        high_ram_ctx = device_context(memory_oom_tuning=True, total_ram_gib=8.0)
        res_hi = apply_action("memory_oom_tuning", high_ram_adb, high_ram_ctx, self.journal, confirm=lambda _d: True)
        self.assertTrue(res_hi.verified)
        self.assertNotIn(("dc", "activity_manager", "max_cached_processes"), high_ram_adb.values)
        self.assertEqual(high_ram_adb.values[("dc", "activity_manager", "proactive_kills_enabled")], "true")

    def test_system_tracing_off_and_background_scans_off_apply_rollback_and_undo(self):
        ctx = device_context(system_tracing_off=True, background_scans_off=True)
        adb = FakeAdb(
            values={
                "activity_starts_logging_enabled": "1",
                "binder_calls_stats": "latency_observer_sharding_modulo=100",
                ("dc", "interaction_jank_monitor", "enabled"): "true",
                "wifi_scan_always_enabled": "1",
                "ble_scan_always_enabled": "1",
            }
        )

        tr_res = apply_action("system_tracing_off", adb, ctx, self.journal, confirm=lambda _d: True)
        self.assertTrue(tr_res.verified)
        self.assertEqual(adb.values["activity_starts_logging_enabled"], "0")
        self.assertEqual(adb.values["binder_calls_stats"], "enabled=false")
        self.assertEqual(adb.values[("dc", "interaction_jank_monitor", "enabled")], "false")
        self.assertEqual(adb.values["looper_stats"], "reset")

        sc_res = apply_action("background_scans_off", adb, ctx, self.journal, confirm=lambda _d: True)
        self.assertTrue(sc_res.verified)
        self.assertEqual(adb.values["wifi_scan_always_enabled"], "0")
        self.assertEqual(adb.values["ble_scan_always_enabled"], "0")

        for record in reversed(list(self.journal.pending())):
            self.assertTrue(restore_action(adb, self.journal, record).verified)

        self.assertEqual(adb.values["activity_starts_logging_enabled"], "1")
        self.assertEqual(adb.values["binder_calls_stats"], "latency_observer_sharding_modulo=100")
        self.assertEqual(adb.values[("dc", "interaction_jank_monitor", "enabled")], "true")
        self.assertEqual(adb.values["looper_stats"], "enable")
        self.assertEqual(adb.values["wifi_scan_always_enabled"], "1")
        self.assertEqual(adb.values["ble_scan_always_enabled"], "1")

        # Verify rollback when read-back mismatches on background_scans_off.
        fail_adb = FakeAdb(
            values={"wifi_scan_always_enabled": "1", "ble_scan_always_enabled": "1"},
            override_reads={"wifi_scan_always_enabled": ["1", "1", "1"]},
        )
        failed = apply_action("background_scans_off", fail_adb, ctx, self.journal, confirm=lambda _d: True)
        self.assertFalse(failed.verified)
        self.assertEqual(fail_adb.values["ble_scan_always_enabled"], "1")
        self.assertEqual(self.journal.pending(), [])

    def test_art_compile_uses_long_timeout_and_preserves_prior_compiled_mode(self):
        pkg = "com.google.android.dialer"
        ctx = device_context(art_compile=True)
        adb = FakeAdb(values={("dexopt", pkg): "speed-profile"})

        res = apply_action(
            "art_compile", adb, ctx, self.journal, value="speed", package=pkg, confirm=lambda _d: True
        )
        self.assertTrue(res.verified)
        compile_timeouts = [
            t for call, t in zip(adb.calls, adb.timeouts)
            if call[:3] == ("cmd", "package", "compile")
        ]
        self.assertTrue(compile_timeouts)
        self.assertTrue(all(t >= 180 for t in compile_timeouts))
        self.assertTrue(any("--secondary-dex" in call for call in adb.calls))

        restored = restore_action(adb, self.journal, self.journal.pending()[0])
        self.assertTrue(restored.verified)
        self.assertEqual(adb.values[("dexopt", pkg)], "speed-profile")

    def test_call_path_protection_rt_scheduler_and_privacy_trim_apply_and_undo(self):
        ctx = device_context(
            call_path_protection=True,
            call_path_packages=("com.google.android.dialer", "com.android.phone"),
            hyperos_rt_scheduler=True,
            core_packages=("com.miui.home", "com.android.systemui"),
            hyperos_privacy_trim=True,
            cached_apps_freezer=True,
        )
        adb = FakeAdb(
            values={
                "deviceidle_whitelist": {"com.android.phone"},
                ("bucket", "com.google.android.dialer"): "20",
                ("bucket", "com.android.phone"): "10",
                "rt_pkg_white_list": "com.whatsapp,com.miui.home",
                "personalized_ad_enabled": "3",
                "lock_screen_magazine_status": "1",
                "upload_log_pref": "1",
                "upload_debug_log_pref": "1",
                "OFFLINE_FIND_SCAN": "1",
                "bluetooth_support_xiao_ai_scan": "1",
            }
        )

        cp = apply_action("call_path_protection", adb, ctx, self.journal, confirm=lambda _d: True)
        self.assertTrue(cp.verified)
        self.assertIn("com.google.android.dialer", adb.values["deviceidle_whitelist"])
        self.assertIn("com.android.phone", adb.values["deviceidle_whitelist"])

        rt = apply_action("hyperos_rt_scheduler", adb, ctx, self.journal, confirm=lambda _d: True)
        self.assertTrue(rt.verified)
        self.assertEqual(
            adb.values["rt_pkg_white_list"],
            "com.whatsapp,com.miui.home,com.android.systemui",
        )

        priv = apply_action("hyperos_privacy_trim", adb, ctx, self.journal, confirm=lambda _d: True)
        self.assertTrue(priv.verified)
        self.assertEqual(adb.values["personalized_ad_enabled"], "0")
        self.assertEqual(adb.values["upload_debug_log_pref"], "0")
        self.assertEqual(adb.values["OFFLINE_FIND_SCAN"], "0")
        self.assertEqual(adb.values["bluetooth_support_xiao_ai_scan"], "0")

        frz = apply_action("cached_apps_freezer", adb, ctx, self.journal, value="enabled", confirm=lambda _d: True)
        self.assertTrue(frz.verified)
        self.assertEqual(adb.values["cached_apps_freezer"], "enabled")

        for record in reversed(list(self.journal.pending())):
            self.assertTrue(restore_action(adb, self.journal, record).verified)

        # Phone was already whitelisted so it stays; dialer was added so it is removed.
        self.assertNotIn("com.google.android.dialer", adb.values["deviceidle_whitelist"])
        self.assertIn("com.android.phone", adb.values["deviceidle_whitelist"])
        self.assertEqual(adb.values[("bucket", "com.google.android.dialer")], "20")
        self.assertEqual(adb.values["rt_pkg_white_list"], "com.whatsapp,com.miui.home")
        self.assertEqual(adb.values["personalized_ad_enabled"], "3")
        self.assertEqual(adb.values["upload_debug_log_pref"], "1")
        self.assertEqual(adb.values["OFFLINE_FIND_SCAN"], "1")
        self.assertNotIn("cached_apps_freezer", adb.values)


if __name__ == "__main__":
    unittest.main()
