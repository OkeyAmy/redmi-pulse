"""Terminal UX tests grounded in the approved CLI visual design."""

import io
import unittest

from redmipulse.models import Device
from redmipulse.ui import choose_index, confirm, render_device_list, render_header, use_color


class UiTests(unittest.TestCase):
    def test_header_contains_identity_and_safety_promise(self):
        header = render_header(color=False)
        self.assertIn("REDMI PULSE", header)
        self.assertIn("I ask before changing anything", header)
        self.assertIn("No apps uninstalled", header)
        self.assertNotIn("\033[", header)

    def test_device_list_masks_serial_and_labels_unauthorized(self):
        devices = [
            Device("ABCDEF1234567890", "device", model="Redmi A3 Pro", transport="usb"),
            Device("SECOND123456789", "unauthorized", model="Redmi Note 13", transport="tcpip"),
        ]
        rendered = render_device_list(devices)
        self.assertIn("Redmi A3 Pro — connected", rendered)
        self.assertIn("Redmi Note 13 — needs permission", rendered)
        self.assertNotIn("ABCDEF1234567890", rendered)
        self.assertIn(devices[0].masked_serial, rendered)

    def test_choose_index_retries_invalid_then_returns_zero_based(self):
        responses = ["x", "3", "2"]
        answers = iter(responses)
        messages = []
        choice = choose_index(2, input_fn=lambda _prompt: next(answers), output_fn=messages.append)
        self.assertEqual(choice, 1)
        # blindfold: spec — exactly the two rejected responses need correction messages.
        self.assertEqual(len(messages), len(responses) - 1)

    def test_choose_index_quit_is_no_selection(self):
        # blindfold: spec — q cancels selection; no item may be selected.
        self.assertEqual(choose_index(1, input_fn=lambda _prompt: "q"), None)

    def test_confirm_defaults_to_no(self):
        # blindfold: spec — confirmation fails closed; only explicit yes applies.
        self.assertEqual(confirm("Apply setting?", input_fn=lambda _prompt: ""), False)
        self.assertEqual(confirm("Apply setting?", input_fn=lambda _prompt: "yes"), True)

    def test_color_is_disabled_for_non_tty_and_no_color(self):
        stream = io.StringIO()
        self.assertEqual(use_color(stream=stream, environ={}), False)
        self.assertEqual(use_color(stream=io.StringIO(), environ={"NO_COLOR": ""}), False)


if __name__ == "__main__":
    unittest.main()
