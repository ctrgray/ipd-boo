"""Check terminal colors, safe previews, and variable history without a model."""

import io
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
import weakref

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from presentation import LocalChanges, TerminalStyle, TerminalText


class PresentationTests(unittest.TestCase):
    def test_requested_palette_in_truecolor_and_256_modes(self):
        expected = {
            "history": ("2;38;2;107;114;128", "2;38;5;244"),
            "pending": ("1;38;2;251;191;36", "1;38;5;214"),
            "agent": ("38;2;167;139;250", "38;5;141"),
            "locals": ("38;2;94;234;212", "38;5;80"),
            "error": ("38;2;248;113;113", "38;5;203"),
        }
        for environment, column in (({"COLORTERM": "truecolor"}, 0), ({"COLORTERM": "24bit"}, 0), ({"TERM": "xterm-direct"}, 0), ({}, 1)):
            with self.subTest(environment=environment), patch.dict(os.environ, {"TERM": "xterm-256color", **environment}, clear=True):
                style = TerminalStyle(Tty())
                for role, codes in expected.items():
                    self.assertEqual(style.paint("hello", role), f"\x1b[{codes[column]}mhello\x1b[0m")
                self.assertEqual(style.paint("file.py:4", "filename"), "\x1b[32mfile.py:4\x1b[0m")
                self.assertEqual(style.paint("n next", "shortcuts"), "\x1b[34mn next\x1b[0m")

    def test_no_color_for_redirected_disabled_and_dumb_outputs(self):
        for stream, environment in ((io.StringIO(), {}), (Tty(), {"NO_COLOR": ""}), (Tty(), {"TERM": "dumb"})):
            with self.subTest(environment=environment), patch.dict(os.environ, environment, clear=True):
                self.assertEqual(TerminalStyle(stream).paint("hello", "error"), "hello")

    def test_local_add_change_delete_mutation_and_redaction(self):
        changes, frame = LocalChanges(), object()
        values = {"total": 4, "items": [1], "temporary": 8, "api_token": "secret-before", "__return__": 9}
        self.assertEqual(changes.capture(frame, values), [])
        values.update(total=5, fresh="ok", api_token="secret-after")
        values["items"].append(2)
        del values["temporary"]
        rows = changes.capture(frame, values)
        self.assertIn("Changed: total = 5 (was 4)", rows)
        self.assertIn("Added: fresh = 'ok'", rows)
        self.assertIn("Deleted: temporary (was 8)", rows)
        self.assertTrue(any(row.startswith("Changed: items =") for row in rows))
        self.assertTrue(any("api_token" in row and "<redacted by variable name>" in row for row in rows))
        self.assertNotIn("secret-before", str(rows))
        self.assertNotIn("secret-after", str(rows))
        self.assertNotIn("__return__", str(rows))
        self.assertEqual(changes.capture(frame, values), [])

    def test_frame_isolation_limits_and_cleanup(self):
        changes, first, second = LocalChanges(), object(), object()
        changes.capture(first, {"total": 1})
        self.assertEqual(changes.capture(second, {"total": 8}), [])
        self.assertEqual(changes.capture(first, {"total": 2}), ["Changed: total = 2 (was 1)"])
        changes.capture(first, {})
        rows = changes.capture(first, {f"value_{number}": "x" * 10000 for number in range(9)})
        self.assertEqual(len(rows), 7)
        self.assertEqual(rows[-1], "... 3 more variable changes")
        self.assertTrue(all(len(row.split(" = ")[1]) <= 120 for row in rows[:-1]))
        changes.forget(first)
        self.assertEqual(changes.capture(first, {"total": 9}), [])
        changes.clear()
        self.assertEqual(changes.capture(second, {"total": 10}), [])

    def test_custom_representation_equality_and_properties_are_not_called(self):
        calls = []

        class HostileMeta(type):
            def __eq__(cls, other):
                calls.append("metaclass equality")
                raise AssertionError("metaclass equality called")

        class Hostile(metaclass=HostileMeta):
            def __repr__(self):
                calls.append("repr")
                raise AssertionError("repr called")

            def __eq__(self, other):
                calls.append("equality")
                raise AssertionError("equality called")

            @property
            def shape(self):
                calls.append("property")
                raise AssertionError("property called")

        changes, frame = LocalChanges(), object()
        original, replacement = Hostile(), Hostile()
        changes.capture(frame, {"value": original, "items": [original]})
        rows = changes.capture(frame, {"value": replacement, "items": [replacement]})
        self.assertTrue(any(row.startswith("Changed: value =") for row in rows))
        self.assertEqual(calls, [])

    def test_preview_history_does_not_retain_target_objects(self):
        class Value:
            pass

        changes, frame = LocalChanges(), object()
        value = Value()
        reference = weakref.ref(value)
        changes.capture(frame, {"value": value})
        del value
        self.assertIsNone(reference())

    def test_array_previews_detect_visible_in_place_changes(self):
        try:
            import numpy as np
        except ImportError:
            self.skipTest("NumPy not installed")
        changes, frame = LocalChanges(), object()
        values = np.arange(100)
        changes.capture(frame, {"values": values})
        values[0] = 91
        self.assertTrue(changes.capture(frame, {"values": values})[0].startswith("Changed: values ="))

    def test_streamed_controls_are_removed_across_chunk_boundaries(self):
        cleaner = TerminalText()
        chunks = ["Hello \x1b[", "31mviolet", "\x1b[0", "m\x1b]8;;https://example.com", "\x1b", "\\ link\x1b]8;;\x07", "\x9b2J\x00!\n"]
        self.assertEqual("".join(cleaner.feed(chunk) for chunk in chunks), "Hello violet link!\n")


class Tty(io.StringIO):
    def isatty(self):
        return True


if __name__ == "__main__":
    unittest.main()
