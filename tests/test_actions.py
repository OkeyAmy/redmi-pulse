"""Contract, rollback, boundary, and error-path tests for redmipulse.actions."""

import tempfile
import unittest
from pathlib import Path

from redmipulse.actions import (
    ACTION_REGISTRY,
    FORBIDDEN_COMMANDS,
    _checked_shell,
    _read_appop,
    _restore_data,
    apply_action,
    apply_animation_scale,
    is_action_already_applied,
    recover_pending,
    restrict_background,
    restore_action,
)
from redmipulse.adb import AdbCommandError, AdbTimeoutError
from redmipulse.journal import ActionJournal, LocalJournal
from redmipulse.models import CommandResult, Device, DeviceContext


VALID_SETTING_NAMESPACES = frozenset({"global", "secure", "system"})
VALID_STANDBY_BUCKETS = {
    "active": "10",
    "working_set": "20",
    "frequent": "30",
    "rare": "40",
    "restricted": "45",
}


class FakeAdb:
    """Strict Android shell contract simulator keyed by exact (namespace, key)."""

    def __init__(
        self,
        values=None,
        fail_on=(),
        override_reads=None,
        min_compile_timeout=None,
        fail_settings_put_255=False,
    ):
        self.serial = "FAKE-DEVICE-12345"
        self.values = dict(values or {})
        self.fail_on = set(fail_on)
        self.override_reads = dict(override_reads or {})
        self.min_compile_timeout = min_compile_timeout
        self.fail_settings_put_255 = fail_settings_put_255
        self.calls = []
        self.timeouts = []

    def shell(self, *args, timeout=15):
        command = tuple(args)
        self.calls.append(command)
        self.timeouts.append(timeout)
        if command in self.fail_on:
            return CommandResult(command, 1, "", "simulated failure", 1)
        if self.fail_settings_put_255 and args[:2] == ("settings", "put"):
            raise AdbCommandError(
                CommandResult(
                    ("adb", "-s", self.serial, "shell", *command),
                    255,
                    "",
                    "SecurityException: Permission denial: WRITE_SECURE_SETTINGS",
                    1,
                )
            )

        if args[0] == "settings":
            assert len(args) >= 4, f"Malformed settings command: {command!r}"
            subcmd, namespace, key = args[1], args[2], args[3]
            assert namespace in VALID_SETTING_NAMESPACES, f"Invalid namespace: {namespace!r}"
            if subcmd == "get":
                assert len(args) == 4, f"Unexpected settings get args: {command!r}"
                lookup = (namespace, key)
                if lookup in self.override_reads:
                    override = self.override_reads[lookup]
                    stdout = override.pop(0) if isinstance(override, list) else override
                else:
                    stdout = self.values.get(lookup, "null")
                return CommandResult(command, 0, stdout, "", 1)
            if subcmd == "put":
                assert len(args) == 5, f"Unexpected settings put args: {command!r}"
                self.values[(namespace, key)] = args[4]
                return CommandResult(command, 0, "", "", 1)
            if subcmd == "delete":
                assert len(args) == 4, f"Unexpected settings delete args: {command!r}"
                self.values.pop((namespace, key), None)
                return CommandResult(command, 0, "", "", 1)
            raise AssertionError(f"Unsupported settings subcommand: {command!r}")

        if args[0] == "cmd" and args[1] == "appops":
            assert args[2] in {"get", "set"}, f"Unexpected appops command: {command!r}"
            if args[2] == "get":
                assert len(args) == 5, f"Unexpected appops get: {command!r}"
                package, operation = args[3], args[4]
                if (package, operation) in self.override_reads:
                    return CommandResult(command, 0, self.override_reads[(package, operation)], "", 1)
                mode = self.values.get((package, operation), "default")
                return CommandResult(command, 0, f"{operation}: {mode}\n", "", 1)
            assert len(args) == 6, f"Unexpected appops set: {command!r}"
            self.values[(args[3], args[4])] = args[5]
            return CommandResult(command, 0, "", "", 1)

        if args[:2] == ("dumpsys", "package"):
            assert len(args) == 3, f"Unexpected dumpsys package: {command!r}"
            pkg = args[2]
            status = self.values.get(("dexopt", pkg), "verify")
            return CommandResult(command, 0, f"arm64: [status={status}] [reason=vdex]\n", "", 1)

        if args[:3] == ("cmd", "package", "compile"):
            if self.min_compile_timeout is not None and timeout < self.min_compile_timeout:
                raise AdbTimeoutError(f"ADB command exceeded {timeout} seconds")
            if len(args) == 5 and args[3] == "--reset":
                self.values[("dexopt", args[4])] = "verify"
                return CommandResult(command, 0, "Success\n", "", 1)
            if len(args) == 7 and args[3] == "-m" and args[5] == "-f":
                assert args[4] in {"speed", "speed-profile"}
                self.values[("dexopt", args[6])] = args[4]
                return CommandResult(command, 0, "Success\n", "", 1)
            if len(args) == 8 and args[3] == "-m" and args[5] == "--secondary-dex" and args[6] == "-f":
                assert args[4] in {"speed", "speed-profile"}
                self.values[("dexopt", args[7])] = args[4]
                return CommandResult(command, 0, "Success\n", "", 1)
            raise AssertionError(f"Unexpected cmd package compile shape: {command!r}")

        if args[:2] == ("cmd", "looper_stats"):
            assert len(args) == 3 and args[2] in {"enable", "disable", "reset"}
            self.values["looper_stats"] = args[2]
            return CommandResult(command, 0, "", "", 1)

        if args[:3] == ("cmd", "display", "get-match-content-frame-rate-pref"):
            assert len(args) == 3
            pref = self.values.get("match_content_frame_rate", "1")
            return CommandResult(command, 0, f"Match content frame rate type: {pref}\n", "", 1)

        if args[:3] == ("cmd", "display", "set-match-content-frame-rate-pref"):
            assert len(args) == 4 and args[3] in {"0", "1", "2"}
            self.values["match_content_frame_rate"] = args[3]
            return CommandResult(command, 0, "", "", 1)

        if args[:3] == ("cmd", "power", "set-adaptive-power-saver-enabled"):
            assert len(args) == 4 and args[3] in {"true", "false"}
            self.values["adaptive_power_saver"] = args[3]
            return CommandResult(command, 0, "", "", 1)

        if args[:3] == ("cmd", "deviceidle", "whitelist"):
            wl = set(self.values.get("deviceidle_whitelist", set()))
            if len(args) == 3:
                out = "\n".join(f"user,{p},10000" for p in sorted(wl))
                return CommandResult(command, 0, out + ("\n" if out else ""), "", 1)
            assert len(args) == 4 and args[3][0] in {"+", "-"}
            if args[3].startswith("+"):
                wl.add(args[3][1:])
            else:
                wl.discard(args[3][1:])
            self.values["deviceidle_whitelist"] = wl
            return CommandResult(command, 0, "", "", 1)

        if args[:2] == ("am", "get-standby-bucket"):
            assert len(args) == 3
            bucket = self.values.get(("bucket", args[2]), "10")
            return CommandResult(command, 0, f"{bucket}\n", "", 1)

        if args[:2] == ("am", "set-standby-bucket"):
            assert len(args) == 4 and args[3] in VALID_STANDBY_BUCKETS
            self.values[("bucket", args[2])] = VALID_STANDBY_BUCKETS[args[3]]
            return CommandResult(command, 0, "", "", 1)

        if args[:2] == ("am", "force-stop"):
            assert len(args) == 3
            self.values.setdefault("force_stopped", []).append(args[2])
            return CommandResult(command, 0, "", "", 1)

        if args[0] == "device_config":
            subcmd, namespace, key = args[1], args[2], args[3]
            if subcmd == "get":
                assert len(args) == 4
                lookup = ("dc", namespace, key)
                if lookup in self.override_reads:
                    override = self.override_reads[lookup]
                    stdout = override.pop(0) if isinstance(override, list) else override
                else:
                    stdout = self.values.get(lookup, "null")
                return CommandResult(command, 0, stdout, "", 1)
            if subcmd == "put":
                assert len(args) == 5
                self.values[("dc", namespace, key)] = args[4]
                return CommandResult(command, 0, "", "", 1)
            if subcmd == "delete":
                assert len(args) == 4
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

    def test_every_registered_action_has_callable_hooks_and_valid_restore_kind(self):
        sample_prior = {
            "animation_scales": {
                "window_animation_scale": "1",
                "transition_animation_scale": "1",
                "animator_duration_scale": "1",
            },
            "appop_mode": {"run_any": "allow", "run_in": "allow", "bucket": "10"},
            "single_setting": "0",
            "single_setting_system": "com.example.a",
            "refresh_pair": {"min_refresh_rate": "60", "peak_refresh_rate": "60"},
            "speed_mode_pair": {"speed_mode": "0", "speed_mode_enable": "0"},
            "art_compile": "verify",
            "activity_manager_config": {"proactive_kills_enabled": "false"},
            "system_tracing": {
                "activity_starts_logging_enabled": "1",
                "binder_calls_stats": "1",
                "jank_monitor_enabled": "true",
                "looper_stats": "enabled",
            },
            "background_scans": {
                "wifi_scan_always_enabled": "1",
                "ble_scan_always_enabled": "1",
            },
            "call_path_protection": {"packages": {}},
            "hyperos_privacy": {"personalized_ad_enabled": "1"},
            "ad_bloat_containment": {"packages": ["com.miui.msa.global"], "run_any": {"com.miui.msa.global": "allow"}},
        }
        self.assertGreater(len(ACTION_REGISTRY), 0)
        for action_id, action in ACTION_REGISTRY.items():
            with self.subTest(action_id=action_id):
                self.assertEqual(action.action_id, action_id)
                self.assertTrue(callable(action.precondition))
                self.assertTrue(callable(action.read_current))
                self.assertTrue(callable(action.apply))
                self.assertTrue(callable(action.restore))
                self.assertTrue(callable(action.verify))
                self.assertTrue(action.warning)
                self.assertIn(action.restore_kind, sample_prior)
                meta = _restore_data(action, sample_prior[action.restore_kind])
                self.assertIn("kind", meta)
                # Ensure no action metadata or setting points at a forbidden command.
                tokens = {tok.lower() for tok in action.setting.replace(",", " ").split()}
                self.assertEqual(tokens & FORBIDDEN_COMMANDS, set())

    def test_animation_action_applies_and_restores_exact_snapshot(self):
        keys = (
            "window_animation_scale",
            "transition_animation_scale",
            "animator_duration_scale",
        )
        adb = FakeAdb(
            values={
                ("global", "window_animation_scale"): "1.0",
                ("global", "transition_animation_scale"): "0.75",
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
            self.assertEqual(adb.values.get(("global", key)), "0.5")

        restored = restore_action(adb, self.journal, self.journal.records()[0])
        self.assertTrue(restored.verified)
        self.assertEqual(adb.values[("global", "window_animation_scale")], "1.0")
        self.assertEqual(adb.values[("global", "transition_animation_scale")], "0.75")
        self.assertNotIn(("global", "animator_duration_scale"), adb.values)
        self.assertEqual(self.journal.pending(), [])

    def test_declined_confirmation_does_not_mutate_or_leave_pending_record(self):
        adb = FakeAdb(values={("global", "window_animation_scale"): "1"})
        pending_seen_during_confirmation = []

        def decline_after_inspecting(details):
            pending_seen_during_confirmation.extend(self.journal.pending())
            self.assertEqual(details["old_value"]["window_animation_scale"], "1")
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
        self.assertEqual(adb.values[("global", "window_animation_scale")], "1")
        self.assertEqual(self.journal.pending(), [])
        self.assertFalse(any(call[:2] == ("settings", "put") for call in adb.calls))

    def test_failed_write_rolls_back_and_keeps_journal_recoverable_if_rollback_fails(self):
        # First key mutates to "0.5", second key write fails, AND restore of first key fails:
        # device state genuinely changed from old_value, so journal MUST remain pending.
        failed_write = ("settings", "put", "global", "transition_animation_scale", "0.5")
        failed_restore = ("settings", "put", "global", "window_animation_scale", "1")
        adb = FakeAdb(
            values={
                ("global", "window_animation_scale"): "1",
                ("global", "transition_animation_scale"): "1",
            },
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
        self.assertEqual(adb.values[("global", "window_animation_scale")], "0.5")
        self.assertEqual(len(self.journal.pending()), 1)
        self.assertIn(failed_restore, adb.calls)

    def test_settings_put_exit_255_clears_pending_journal_and_explains_security_settings(self):
        adb = FakeAdb(
            values={("global", "window_animation_scale"): "1.0"},
            fail_settings_put_255=True,
        )
        result = apply_action(
            "animation_scale",
            adb,
            self.context,
            self.journal,
            value="0.5",
            confirm=lambda _details: True,
        )
        self.assertFalse(result.applied)
        self.assertFalse(result.verified)
        self.assertIn("USB debugging (Security settings)", result.message)
        self.assertEqual(self.journal.pending(), [])
        self.assertEqual(adb.values[("global", "window_animation_scale")], "1.0")

    def test_failed_write_is_rolled_back_when_restore_succeeds(self):
        failed_write = ("settings", "put", "global", "window_animation_scale", "0.5")
        adb = FakeAdb(
            values={("global", "window_animation_scale"): "1"},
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
        self.assertEqual(adb.values[("global", "window_animation_scale")], "1")
        self.assertEqual(self.journal.pending(), [])

    def test_readback_mismatch_triggers_restore(self):
        adb = FakeAdb(
            values={("global", "window_animation_scale"): "1"},
            override_reads={("global", "window_animation_scale"): ["1", "0.25", "1"]},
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
        self.assertEqual(adb.values[("global", "window_animation_scale")], "1")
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
        adb = FakeAdb(
            values={
                ("global", key): "0.5"
                for key in (
                    "window_animation_scale",
                    "transition_animation_scale",
                    "animator_duration_scale",
                )
            }
        )
        record = self.journal.pending()[0]

        outcomes = recover_pending(
            adb,
            self.journal,
            device_key=record.device_key,
            confirm=lambda pending: pending.record_id == record.record_id,
        )

        self.assertEqual(len(outcomes), 1)
        self.assertTrue(outcomes[0].verified)
        self.assertEqual(adb.values[("global", "window_animation_scale")], "1")
        self.assertNotIn(("global", "transition_animation_scale"), adb.values)
        self.assertEqual(self.journal.pending(), [])

    def test_background_restriction_applies_three_layers_and_restores_exact_prior_state(self):
        package = "com.example.reader"
        context = device_context(
            run_any_in_background=True,
            launchable_packages=(package,),
        )
        adb = FakeAdb(
            values={
                (package, "RUN_ANY_IN_BACKGROUND"): "foreground",
                (package, "RUN_IN_BACKGROUND"): "allow",
                ("bucket", package): "20",  # working_set
            }
        )

        result = apply_action(
            "background_restriction",
            adb,
            context,
            self.journal,
            package=package,
            confirm=lambda _details: True,
        )

        self.assertTrue(result.verified)
        self.assertEqual(adb.values[(package, "RUN_ANY_IN_BACKGROUND")], "ignore")
        self.assertEqual(adb.values[(package, "RUN_IN_BACKGROUND")], "ignore")
        self.assertEqual(adb.values[("bucket", package)], "45")  # restricted

        restored = restore_action(adb, self.journal, self.journal.records()[0])
        self.assertTrue(restored.verified)
        self.assertEqual(adb.values[(package, "RUN_ANY_IN_BACKGROUND")], "foreground")
        self.assertEqual(adb.values[(package, "RUN_IN_BACKGROUND")], "allow")
        self.assertEqual(adb.values[("bucket", package)], "20")

    def test_cli_facing_action_functions_return_action_results(self):
        journal = ActionJournal(root=Path(self.temporary_directory.name) / "cli")
        adb = FakeAdb(values={("global", "window_animation_scale"): "1"})

        result = apply_animation_scale(
            adb,
            journal,
            "0.5",
            lambda details: details["new_value"] == "0.5",
        )

        self.assertTrue(result.verified)
        self.assertEqual(journal.pending()[0].action_id, "animation_scale")

        app_package = "com.example.reader"
        adb.values[(app_package, "RUN_ANY_IN_BACKGROUND")] = "default"
        restricted = restrict_background(
            adb,
            journal,
            app_package,
            lambda details: details["package"] == app_package,
        )
        self.assertTrue(restricted.verified)
        self.assertEqual(adb.values[(app_package, "RUN_ANY_IN_BACKGROUND")], "ignore")

    def test_blank_settings_read_is_not_treated_as_an_absent_key(self):
        adb = FakeAdb(
            values={("global", "window_animation_scale"): "1"},
            override_reads={("global", "window_animation_scale"): ""},
        )

        result = apply_animation_scale(adb, self.journal, "0.5", lambda _details: True)

        self.assertFalse(result.applied)
        self.assertEqual(adb.values[("global", "window_animation_scale")], "1")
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

    def test_miui_refresh_rate_writes_all_system_and_secure_keys_plus_match_content_fps(self):
        ctx = device_context(miui_refresh_rate=True, supported_refresh_rates=(60, 90))
        adb = FakeAdb(
            values={
                ("secure", "miui_refresh_rate"): "60",
                ("system", "min_refresh_rate"): "60",
                ("system", "peak_refresh_rate"): "60",
                # user_refresh_rate intentionally absent before apply
                "match_content_frame_rate": "1",
            }
        )

        res = apply_action("miui_refresh_rate", adb, ctx, self.journal, value="90", confirm=lambda _d: True)
        self.assertTrue(res.applied and res.verified)
        self.assertEqual(adb.values[("secure", "miui_refresh_rate")], "90")
        self.assertEqual(adb.values[("system", "min_refresh_rate")], "90")
        self.assertEqual(adb.values[("system", "peak_refresh_rate")], "90")
        self.assertEqual(adb.values[("system", "user_refresh_rate")], "90")
        self.assertEqual(adb.values["match_content_frame_rate"], "0")

        restored = restore_action(adb, self.journal, self.journal.pending()[0])
        self.assertTrue(restored.verified)
        self.assertEqual(adb.values[("secure", "miui_refresh_rate")], "60")
        self.assertEqual(adb.values[("system", "min_refresh_rate")], "60")
        self.assertEqual(adb.values[("system", "peak_refresh_rate")], "60")
        self.assertNotIn(("system", "user_refresh_rate"), adb.values)
        self.assertEqual(adb.values["match_content_frame_rate"], "1")

    def test_miui_refresh_rate_mismatch_rolls_back_user_refresh_rate_and_match_content(self):
        ctx = device_context(miui_refresh_rate=True, supported_refresh_rates=(60, 90))
        adb = FakeAdb(
            values={
                ("secure", "miui_refresh_rate"): "60",
                ("system", "min_refresh_rate"): "60",
                ("system", "peak_refresh_rate"): "60",
                "match_content_frame_rate": "1",
            },
            override_reads={
                ("secure", "miui_refresh_rate"): ["60", "60", "60"],
            },
        )
        res = apply_action("miui_refresh_rate", adb, ctx, self.journal, value="90", confirm=lambda _d: True)
        self.assertFalse(res.verified)
        self.assertEqual(adb.values["match_content_frame_rate"], "1")
        self.assertNotIn(("system", "user_refresh_rate"), adb.values)
        self.assertEqual(self.journal.pending(), [])

        # If cmd display set-match-content-frame-rate-pref 0 fails silently, verify() MUST fail & roll back.
        fail_match_adb = FakeAdb(
            values={
                ("secure", "miui_refresh_rate"): "60",
                ("system", "min_refresh_rate"): "60",
                ("system", "peak_refresh_rate"): "60",
                "match_content_frame_rate": "1",
            },
            fail_on={("cmd", "display", "set-match-content-frame-rate-pref", "0")},
        )
        res_match = apply_action(
            "miui_refresh_rate", fail_match_adb, ctx, self.journal, value="90", confirm=lambda _d: True
        )
        self.assertFalse(res_match.verified)
        self.assertEqual(fail_match_adb.values[("secure", "miui_refresh_rate")], "60")
        self.assertEqual(self.journal.pending(), [])

    def test_appop_parses_no_operations_default_mode_allow(self):
        pkg = "com.example.reader"
        adb = FakeAdb(
            override_reads={(pkg, "RUN_ANY_IN_BACKGROUND"): "No operations.\nDefault mode: allow\n"}
        )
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
                ("secure", "miui_refresh_rate"): "60",
                ("system", "min_refresh_rate"): "60",
                ("system", "peak_refresh_rate"): "60",
                ("system", "speed_mode"): "0",
                ("secure", "speed_mode_enable"): "0",
            }
        )

        with self.assertRaises(ValueError):
            apply_action("miui_refresh_rate", adb, ctx, self.journal, value="144", confirm=lambda _d: True)

        hz_res = apply_action("miui_refresh_rate", adb, ctx, self.journal, value="120", confirm=lambda _d: True)
        self.assertTrue(hz_res.verified)
        self.assertEqual(adb.values[("secure", "miui_refresh_rate")], "120")

        aosp_hz = apply_action("display_refresh_rate", adb, ctx, self.journal, value="120", confirm=lambda _d: True)
        self.assertTrue(aosp_hz.verified)
        self.assertEqual(adb.values[("system", "peak_refresh_rate")], "120")

        spd_res = apply_action("hyperos_speed_mode", adb, ctx, self.journal, value="1", confirm=lambda _d: True)
        self.assertTrue(spd_res.verified)
        self.assertEqual(adb.values[("system", "speed_mode")], "1")
        self.assertEqual(adb.values[("secure", "speed_mode_enable")], "1")

        for record in reversed(list(self.journal.pending())):
            self.assertTrue(restore_action(adb, self.journal, record).verified)

        self.assertEqual(adb.values[("secure", "miui_refresh_rate")], "60")
        self.assertEqual(adb.values[("system", "peak_refresh_rate")], "60")
        self.assertEqual(adb.values[("system", "speed_mode")], "0")
        self.assertEqual(adb.values[("secure", "speed_mode_enable")], "0")

    def test_action_commands_never_contain_forbidden_command_roots(self):
        adb = FakeAdb(values={("global", "window_animation_scale"): "1"})
        apply_action(
            "animation_scale",
            adb,
            self.context,
            self.journal,
            value="0.5",
            confirm=lambda _details: True,
        )

        roots_sent = {call[0] for call in adb.calls}
        self.assertEqual(roots_sent & set(FORBIDDEN_COMMANDS), set())
        self.assertEqual(roots_sent, {"settings"})

    def test_forbidden_command_prefixes_are_rejected_before_adb(self):
        adb = FakeAdb()
        forbidden_commands = (
            (),
            ("pm", "uninstall", "com.example.reader"),
            ("pm", "clear", "com.example.reader"),
            ("pm", "disable-user", "--user", "0", "com.example.reader"),
            ("pm", "suspend", "--user", "0", "com.example.reader"),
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
            ("cmd", "display", "set-user-preferred-display-mode", "0"),
        )
        for command in disallowed:
            with self.subTest(command=command):
                with self.assertRaises(ValueError):
                    _checked_shell(adb, *command)
        self.assertEqual(adb.calls, [])

    def test_memory_oom_tuning_adapts_to_ram_and_restores_exact_prior_state(self):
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

        high_ram_adb = FakeAdb()
        high_ram_ctx = device_context(memory_oom_tuning=True, total_ram_gib=8.0)
        res_hi = apply_action("memory_oom_tuning", high_ram_adb, high_ram_ctx, self.journal, confirm=lambda _d: True)
        self.assertTrue(res_hi.verified)
        self.assertNotIn(("dc", "activity_manager", "max_cached_processes"), high_ram_adb.values)
        self.assertEqual(high_ram_adb.values[("dc", "activity_manager", "proactive_kills_enabled")], "true")

    def test_cached_apps_freezer_validation_rollback_and_undo(self):
        ctx = device_context(cached_apps_freezer=True)
        adb = FakeAdb()  # key unset initially -> restores via settings delete

        with self.assertRaises(ValueError):
            apply_action("cached_apps_freezer", adb, ctx, self.journal, value="banana", confirm=lambda _d: True)

        res = apply_action("cached_apps_freezer", adb, ctx, self.journal, value="enabled", confirm=lambda _d: True)
        self.assertTrue(res.applied and res.verified)
        self.assertEqual(adb.values[("global", "cached_apps_freezer")], "enabled")

        restored = restore_action(adb, self.journal, self.journal.pending()[0])
        self.assertTrue(restored.verified)
        self.assertNotIn(("global", "cached_apps_freezer"), adb.values)

        # Rollback when device silently ignores write.
        bad_adb = FakeAdb(
            values={("global", "cached_apps_freezer"): "disabled"},
            override_reads={("global", "cached_apps_freezer"): ["disabled", "disabled", "disabled"]},
        )
        failed = apply_action("cached_apps_freezer", bad_adb, ctx, self.journal, value="enabled", confirm=lambda _d: True)
        self.assertFalse(failed.verified)
        self.assertEqual(bad_adb.values[("global", "cached_apps_freezer")], "disabled")

    def test_system_tracing_off_and_background_scans_off_apply_rollback_and_undo(self):
        ctx = device_context(system_tracing_off=True, background_scans_off=True)
        adb = FakeAdb(
            values={
                ("global", "activity_starts_logging_enabled"): "1",
                ("global", "binder_calls_stats"): "latency_observer_sharding_modulo=100",
                ("dc", "interaction_jank_monitor", "enabled"): "true",
                ("global", "wifi_scan_always_enabled"): "1",
                ("global", "ble_scan_always_enabled"): "1",
            }
        )

        tr_res = apply_action("system_tracing_off", adb, ctx, self.journal, confirm=lambda _d: True)
        self.assertTrue(tr_res.verified)
        self.assertEqual(adb.values[("global", "activity_starts_logging_enabled")], "0")
        self.assertEqual(adb.values[("global", "binder_calls_stats")], "enabled=false")
        self.assertEqual(adb.values[("dc", "interaction_jank_monitor", "enabled")], "false")
        self.assertEqual(adb.values["looper_stats"], "reset")
        self.assertEqual(adb.values["adaptive_power_saver"], "false")

        sc_res = apply_action("background_scans_off", adb, ctx, self.journal, confirm=lambda _d: True)
        self.assertTrue(sc_res.verified)
        self.assertEqual(adb.values[("global", "wifi_scan_always_enabled")], "0")
        self.assertEqual(adb.values[("global", "ble_scan_always_enabled")], "0")

        for record in reversed(list(self.journal.pending())):
            self.assertTrue(restore_action(adb, self.journal, record).verified)

        self.assertEqual(adb.values[("global", "activity_starts_logging_enabled")], "1")
        self.assertEqual(adb.values[("global", "binder_calls_stats")], "latency_observer_sharding_modulo=100")
        self.assertEqual(adb.values[("dc", "interaction_jank_monitor", "enabled")], "true")
        self.assertEqual(adb.values["looper_stats"], "enable")
        self.assertEqual(adb.values["adaptive_power_saver"], "true")
        self.assertEqual(adb.values[("global", "wifi_scan_always_enabled")], "1")
        self.assertEqual(adb.values[("global", "ble_scan_always_enabled")], "1")

        fail_adb = FakeAdb(
            values={
                ("global", "wifi_scan_always_enabled"): "1",
                ("global", "ble_scan_always_enabled"): "1",
            },
            override_reads={("global", "wifi_scan_always_enabled"): ["1", "1", "1"]},
        )
        failed = apply_action("background_scans_off", fail_adb, ctx, self.journal, confirm=lambda _d: True)
        self.assertFalse(failed.verified)
        self.assertEqual(fail_adb.values[("global", "ble_scan_always_enabled")], "1")
        self.assertEqual(self.journal.pending(), [])

    def test_art_compile_handles_slow_so_and_best_effort_secondary_dex_and_preserves_prior_mode(self):
        pkg = "com.google.android.dialer"
        ctx = device_context(art_compile=True)
        # Reproduces real MT6769 behavior: anything < 60s timeout raises AdbTimeoutError.
        adb = FakeAdb(
            values={("dexopt", pkg): "speed-profile"},
            fail_on={("cmd", "package", "compile", "-m", "speed", "--secondary-dex", "-f", pkg)},
            min_compile_timeout=60,
        )

        res = apply_action(
            "art_compile", adb, ctx, self.journal, value="speed", package=pkg, confirm=lambda _d: True
        )
        self.assertTrue(res.applied and res.verified)
        compile_calls = [call for call in adb.calls if call[:3] == ("cmd", "package", "compile")]
        compile_timeouts = [
            t for call, t in zip(adb.calls, adb.timeouts)
            if call[:3] == ("cmd", "package", "compile")
        ]
        self.assertTrue(all(t >= 300 for t in compile_timeouts))
        self.assertTrue(any("--secondary-dex" in call for call in compile_calls))
        # Must restore by recompiling back to 'speed-profile', never wiping with --reset.
        restored = restore_action(adb, self.journal, self.journal.pending()[0])
        self.assertTrue(restored.verified)
        self.assertEqual(adb.values[("dexopt", pkg)], "speed-profile")
        self.assertFalse(any("--reset" in call for call in adb.calls))

    def test_hyperos_privacy_trim_rejects_empty_non_xiaomi_device_and_handles_partial_keys(self):
        ctx = device_context(hyperos_privacy_trim=True)
        empty_adb = FakeAdb()  # all keys return "null"
        no_op = apply_action("hyperos_privacy_trim", empty_adb, ctx, self.journal, confirm=lambda _d: True)
        self.assertFalse(no_op.applied)
        self.assertEqual(self.journal.pending(), [])

        partial_adb = FakeAdb(
            values={
                ("global", "personalized_ad_enabled"): "3",
                ("secure", "upload_debug_log_pref"): "1",
            }
        )
        ok = apply_action("hyperos_privacy_trim", partial_adb, ctx, self.journal, confirm=lambda _d: True)
        self.assertTrue(ok.applied and ok.verified)
        # Missing keys on non-matching builds must not be invented.
        self.assertNotIn(("global", "OFFLINE_FIND_SCAN"), partial_adb.values)
        self.assertEqual(partial_adb.values[("global", "personalized_ad_enabled")], "0")
        self.assertEqual(partial_adb.values[("secure", "upload_debug_log_pref")], "0")

    def test_call_path_protection_rt_scheduler_and_privacy_trim_exact_namespaces_and_errors(self):
        ctx = device_context(
            call_path_protection=True,
            call_path_packages=("com.google.android.dialer", "com.android.phone"),
            hyperos_rt_scheduler=True,
            core_packages=(
                "com.miui.home",
                "com.android.systemui",
                "com.google.android.gms",
                "com.android.vending",
                "com.google.android.webview",
            ),
            hyperos_privacy_trim=True,
        )
        adb = FakeAdb(
            values={
                "deviceidle_whitelist": {"com.android.phone"},
                ("bucket", "com.google.android.dialer"): "20",
                ("bucket", "com.android.phone"): "5",  # EXEMPTED must not be overwritten
                ("system", "rt_pkg_white_list"): "com.whatsapp,com.miui.home",
                ("global", "personalized_ad_enabled"): "3",
                ("secure", "lock_screen_magazine_status"): "1",
                ("secure", "upload_log_pref"): "1",
                ("secure", "upload_debug_log_pref"): "1",
                ("global", "OFFLINE_FIND_SCAN"): "1",
                ("global", "bluetooth_support_xiao_ai_scan"): "1",
            }
        )

        cp = apply_action("call_path_protection", adb, ctx, self.journal, confirm=lambda _d: True)
        self.assertTrue(cp.verified)
        self.assertIn("com.google.android.dialer", adb.values["deviceidle_whitelist"])
        self.assertEqual(adb.values[("bucket", "com.google.android.dialer")], "10")
        self.assertEqual(adb.values[("bucket", "com.android.phone")], "5")
        self.assertNotIn(("am", "set-standby-bucket", "com.android.phone", "active"), adb.calls)

        rt = apply_action("hyperos_rt_scheduler", adb, ctx, self.journal, confirm=lambda _d: True)
        self.assertTrue(rt.verified)
        # Must not duplicate com.miui.home or add heavy shared runtimes (gms/vending/webview).
        self.assertEqual(
            adb.values[("system", "rt_pkg_white_list")],
            "com.whatsapp,com.miui.home,com.android.systemui",
        )

        priv = apply_action("hyperos_privacy_trim", adb, ctx, self.journal, confirm=lambda _d: True)
        self.assertTrue(priv.verified)
        self.assertEqual(adb.values[("global", "OFFLINE_FIND_SCAN")], "0")
        self.assertEqual(adb.values[("global", "bluetooth_support_xiao_ai_scan")], "0")

        for record in reversed(list(self.journal.pending())):
            self.assertTrue(restore_action(adb, self.journal, record).verified)

        self.assertNotIn("com.google.android.dialer", adb.values["deviceidle_whitelist"])
        self.assertIn("com.android.phone", adb.values["deviceidle_whitelist"])
        self.assertEqual(adb.values[("bucket", "com.google.android.dialer")], "20")
        self.assertEqual(adb.values[("system", "rt_pkg_white_list")], "com.whatsapp,com.miui.home")
        self.assertEqual(adb.values[("global", "personalized_ad_enabled")], "3")
        self.assertEqual(adb.values[("secure", "upload_debug_log_pref")], "1")
        self.assertEqual(adb.values[("global", "OFFLINE_FIND_SCAN")], "1")

        # Simulate command failure on call_path_protection write.
        bad_cp_adb = FakeAdb(
            values={
                "deviceidle_whitelist": set(),
                ("bucket", "com.google.android.dialer"): "20",
                ("bucket", "com.android.phone"): "10",
            },
            fail_on={("cmd", "deviceidle", "whitelist", "+com.google.android.dialer")},
        )
        failed_cp = apply_action("call_path_protection", bad_cp_adb, ctx, self.journal, confirm=lambda _d: True)
        self.assertFalse(failed_cp.verified)
        self.assertEqual(self.journal.pending(), [])

    def test_is_action_already_applied_and_ad_bloat_containment_round_trip(self):
        bloat_pkgs = ("com.miui.msa.global", "com.miui.android.fashiongallery")
        ctx = device_context(
            animation_scales=True,
            ad_bloat_containment=True,
            ad_bloat_packages=bloat_pkgs,
        )
        adb = FakeAdb(
            values={
                ("global", "window_animation_scale"): "0.5",
                ("global", "transition_animation_scale"): "0.5",
                ("global", "animator_duration_scale"): "0.5",
                ("com.miui.msa.global", "RUN_ANY_IN_BACKGROUND"): "allow",
                ("com.miui.msa.global", "RUN_IN_BACKGROUND"): "allow",
                ("bucket", "com.miui.msa.global"): "10",
                ("com.miui.android.fashiongallery", "RUN_ANY_IN_BACKGROUND"): "default",
                ("com.miui.android.fashiongallery", "RUN_IN_BACKGROUND"): "default",
                ("bucket", "com.miui.android.fashiongallery"): "20",
            }
        )
        # animation_scale=0.5 already matches; 0.0 does not; no journal entry created by probe.
        self.assertTrue(is_action_already_applied("animation_scale", adb, ctx, value="0.5"))
        self.assertFalse(is_action_already_applied("animation_scale", adb, ctx, value="0.0"))
        self.assertFalse(is_action_already_applied("ad_bloat_containment", adb, ctx))
        self.assertEqual(self.journal.pending(), [])

        applied = apply_action("ad_bloat_containment", adb, ctx, self.journal, confirm=lambda _d: True)
        self.assertTrue(applied.applied and applied.verified)
        self.assertEqual(adb.values[("com.miui.msa.global", "RUN_ANY_IN_BACKGROUND")], "ignore")
        self.assertEqual(adb.values[("bucket", "com.miui.msa.global")], "45")
        self.assertEqual(adb.values[("com.miui.android.fashiongallery", "RUN_ANY_IN_BACKGROUND")], "ignore")
        self.assertEqual(set(adb.values["force_stopped"]), set(bloat_pkgs))
        self.assertTrue(is_action_already_applied("ad_bloat_containment", adb, ctx))

        restored = restore_action(adb, self.journal, self.journal.pending()[0])
        self.assertTrue(restored.verified)
        self.assertEqual(adb.values[("com.miui.msa.global", "RUN_ANY_IN_BACKGROUND")], "allow")
        self.assertEqual(adb.values[("bucket", "com.miui.msa.global")], "10")
        self.assertEqual(adb.values[("com.miui.android.fashiongallery", "RUN_ANY_IN_BACKGROUND")], "default")
        self.assertEqual(adb.values[("bucket", "com.miui.android.fashiongallery")], "20")
        self.assertEqual(self.journal.pending(), [])


if __name__ == "__main__":
    unittest.main()
