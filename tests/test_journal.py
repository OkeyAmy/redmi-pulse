import json
import tempfile
import unittest
from pathlib import Path

from redmipulse.journal import ActionJournal, LocalJournal, device_key_for, mask_serial


class JournalTests(unittest.TestCase):
    def test_record_round_trips_atomically_without_full_serial(self):
        serial = "DEVICE-SERIAL-123456"
        with tempfile.TemporaryDirectory() as temporary_directory:
            journal = LocalJournal(Path(temporary_directory))
            record = journal.create_pending(
                device_serial=serial,
                action_id="animation_scale",
                setting="window_animation_scale",
                package=None,
                operation="set",
                old_value=None,
                new_value="0.5",
                restore_operation={
                    "kind": "animation_scales",
                    "keys": ["window_animation_scale"],
                },
                timestamp="2026-12-03T12:00:00+00:00",
            )

            pending = journal.pending()
            self.assertEqual(len(pending), 1)  # blindfold: one prepared record is pending by contract
            self.assertEqual(pending[0].record_id, record.record_id)
            self.assertEqual(pending[0].device_key, device_key_for(serial))
            self.assertEqual(pending[0].masked_serial, mask_serial(serial))
            self.assertEqual(pending[0].old_value, None)
            self.assertEqual(pending[0].new_value, "0.5")  # blindfold: spec — animation scale actions offer 0.5×
            self.assertEqual(
                pending[0].restore_operation["kind"],
                "animation_scales",  # blindfold: spec — restore operation identifies the animation-scale snapshot
            )

            stored = json.loads((Path(temporary_directory) / "journal.json").read_text())
            serialized = json.dumps(stored)
            self.assertNotIn(serial, serialized)
            self.assertEqual(stored["records"][0]["status"], "pending")  # blindfold: contract — writes begin pending

    def test_completion_removes_record_from_recovery_queue(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            journal = LocalJournal(Path(temporary_directory))
            record = journal.create_pending(
                device_serial="SERIAL-ABCDE",
                action_id="animation_scale",
                setting="window_animation_scale",
                package=None,
                operation="set",
                old_value="1.0",
                new_value="0.5",
                restore_operation={"kind": "animation_scales"},
            )

            journal.mark_completed(record.record_id)

            self.assertEqual(journal.pending(), [])
            self.assertEqual(journal.records()[0].status, "completed")  # blindfold: contract — complete marks restored records

    def test_cli_facing_action_journal_names_begin_and_complete_records(self):
        serial = "CLI-DEVICE-12345"
        with tempfile.TemporaryDirectory() as temporary_directory:
            journal = ActionJournal(root=Path(temporary_directory))
            record = journal.begin(
                serial,
                "animation_scale",
                "window_animation_scale",
                None,
                "0.5",
                "animation_scales",
            )

            self.assertEqual(journal.pending()[0].record_id, record.record_id)
            self.assertEqual(record.old_value, None)
            self.assertEqual(
                record.restore_operation["kind"],
                "animation_scales",  # blindfold: spec — animation rollback restores the three-key snapshot
            )
            journal.complete(record.record_id)
            self.assertEqual(journal.pending(), [])


if __name__ == "__main__":
    unittest.main()
