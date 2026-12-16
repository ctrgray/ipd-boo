"""Check bounded context and objects whose introspection would execute code."""

import inspect
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from walkthrough_context import project_briefing, script_context, snapshot, summarize


class ContextTests(unittest.TestCase):
    def test_briefing_has_its_own_budget_and_preserves_live_context(self):
        source = ("# caller setup\n" * 1000).encode()
        entry = script_context("example.py", source)
        frame = SimpleNamespace(f_locals={"subtotal": 5}, f_code=inspect.currentframe().f_code, f_lineno=1, f_back=None)
        plain = json.loads(snapshot(frame, entry_script=entry))
        briefing = project_briefing("project_context.md", "Project intent: \u03bb\U0001f680\n" * 10000)
        saved = dict(briefing)
        combined = snapshot(frame, entry_script=entry, project_context=briefing)
        parsed = json.loads(combined)
        attached = parsed.pop("project_context")
        self.assertEqual(parsed, plain)
        self.assertEqual(parsed["locals"]["subtotal"]["summary"], "5")
        self.assertEqual(attached, saved)
        self.assertTrue(attached["text"])
        self.assertTrue(attached["truncated"])
        self.assertEqual(attached["total_characters"], len("Project intent: \u03bb\U0001f680\n" * 10000))
        self.assertLessEqual(len(json.dumps({"project_context": attached}, ensure_ascii=True, indent=2)), 4000)
        self.assertLessEqual(len(json.dumps(plain, ensure_ascii=True, indent=2)), 16000)
        self.assertLessEqual(len(combined), 20000)
        self.assertEqual(briefing, saved)

    def test_short_and_empty_briefings_preserve_unicode_without_truncation(self):
        for text in ("", "Why we estimate lift: \u03bb\U0001f680"):
            with self.subTest(text=text):
                briefing = project_briefing("project_context.md", text)
                self.assertEqual(briefing["text"], text)
                self.assertFalse(briefing["truncated"])
                self.assertEqual(briefing["total_characters"], len(text))

    def test_unknown_object_never_calls_repr_or_properties(self):
        class Hostile:
            def __repr__(self):
                raise AssertionError("repr called")

            @property
            def shape(self):
                raise AssertionError("property called")

        self.assertIn("Hostile", summarize(Hostile()))

    def test_metaclass_and_numpy_object_array_do_not_call_repr(self):
        class HostileMeta(type):
            def __getattribute__(cls, name):
                raise AssertionError("metaclass called")

        class Hostile(metaclass=HostileMeta):
            def __repr__(self):
                raise AssertionError("repr called")

        self.assertIn("Hostile", summarize(Hostile()))
        try:
            import numpy as np
        except ImportError:
            self.skipTest("NumPy not installed")
        self.assertIn("Hostile", summarize(np.array([Hostile()], dtype=object)))

    def test_cycles_and_large_values_are_bounded(self):
        cyclic = []
        cyclic.append(cyclic)
        self.assertIn("cycle", summarize(cyclic))
        self.assertLess(len(summarize("x" * 100000)), 250)
        self.assertEqual(summarize(10**1000), "<large integer>")

    def test_snapshot_types_redaction_and_budget(self):
        subtotal = 5
        api_token = "do-not-share-this"
        huge = ["x" * 1000] * 10000
        result = snapshot(inspect.currentframe())
        parsed = json.loads(result)
        self.assertNotIn(api_token, json.dumps(parsed["locals"]))
        self.assertIn("subtotal", parsed["locals"])
        self.assertEqual(parsed["locals"]["subtotal"], {"type": "builtins.int", "summary": "5"})
        bounded = snapshot(inspect.currentframe(), max_chars=2500)
        self.assertLessEqual(len(bounded), 2500)
        json.loads(bounded)
        self.assertTrue(huge)

    def test_entry_script_preserves_python_source_encoding(self):
        source = "# coding: latin-1\nlabel = 'caf\xe9'\n"
        entry = script_context("example.py", source.encode("latin-1"))
        parsed = json.loads(snapshot(inspect.currentframe(), entry_script=entry))
        self.assertEqual(parsed["entry_script"]["source"], source)
        self.assertEqual(parsed["entry_script"]["file"], "example.py")
        self.assertFalse(parsed["entry_script"]["truncated"])

    def test_large_entry_script_keeps_live_locals_and_obeys_snapshot_budget(self):
        subtotal = 5
        source = ("# \u03bb\U0001f680\n" * 10000).encode()
        entry = script_context("example.py", source)
        saved = dict(entry)
        self.assertTrue(entry["truncated"])
        self.assertLessEqual(len(json.dumps(entry, ensure_ascii=True, indent=2)), 8000)
        default = json.loads(snapshot(inspect.currentframe(), entry_script=entry))
        self.assertEqual(default["locals"]["subtotal"]["summary"], str(subtotal))

        bounded = snapshot(inspect.currentframe(), max_chars=2500, entry_script=entry)
        parsed = json.loads(bounded)
        self.assertLessEqual(len(bounded), 2500)
        self.assertTrue(parsed["entry_script"]["source"])
        self.assertTrue(parsed["entry_script"]["truncated"])
        self.assertEqual(entry, saved)

    def test_arrays_and_dataframes_show_small_previews(self):
        try:
            import numpy as np
            import pandas as pd
        except ImportError:
            self.skipTest("Optional array/dataframe packages not installed")
        self.assertIn("shape=(100,)", summarize(np.arange(100)))
        frame = pd.DataFrame({"number": range(100), "objects": [object()] * 100})
        result = summarize(frame)
        self.assertIn("shape=(100, 2)", result)
        self.assertIn("values omitted", result)
        self.assertNotIn("object at", result)


if __name__ == "__main__":
    unittest.main()
