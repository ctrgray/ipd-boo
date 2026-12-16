"""Exercise the real JSONL client against a synthetic subprocess."""

import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from codex_backend import BackendError, CodexBackend


CONTEXT = json.dumps({"phase": "paused", "locals": {"subtotal": {"type": "builtins.int", "summary": "5"}}})


class BackendTests(unittest.TestCase):
    def backend(self, mode="normal", timeout=5):
        peer = Path(__file__).with_name("fake_server.py")
        backend = CodexBackend(command=[sys.executable, "-B", str(peer), mode], timeout=timeout)
        self.addCleanup(backend.close)
        return backend

    def test_streaming_reuse_fresh_state_and_clear(self):
        backend = self.backend()
        self.assertEqual("".join(backend.ask("value?", CONTEXT)), "Synthetic answer 1: subtotal=5")
        process = backend.process
        updated = CONTEXT.replace('"5"', '"9"')
        self.assertEqual("".join(backend.ask("now?", updated)), "Synthetic answer 2: subtotal=9")
        self.assertIs(process, backend.process)
        backend.clear()
        self.assertIsNotNone(process.poll())
        self.assertEqual("".join(backend.ask("new conversation?", CONTEXT)), "Synthetic answer 1: subtotal=5")

    def test_rejects_tools_approvals_and_incompatible_configuration(self):
        for mode in ("tool", "request", "unsafe", "bad-sandbox", "disabled-host", "inspect-unknown", "inspect-wrong-turn", "inspect"):
            with self.subTest(mode=mode):
                backend = self.backend(mode)
                with self.assertRaises(BackendError):
                    list(backend.ask("value?", CONTEXT))
                self.assertIsNone(backend.process)

    def test_dispatches_only_registered_inspection_and_resumes_model_turn(self):
        backend = self.backend('inspect')
        calls = []

        def inspector(tool, arguments):
            calls.append((tool, arguments))
            return {'mece': True, 'checked_all_elements': True}

        answer = ''.join(backend.ask('Are they MECE?', CONTEXT, inspector=inspector))
        self.assertIn('"mece": true', answer)
        self.assertEqual(calls, [('debugger_partition', {'parts': ['left', 'right'], 'universe_size': 80})])
        process = backend.process
        ''.join(backend.ask('Check again', CONTEXT, inspector=inspector))
        self.assertIs(backend.process, process)

    def test_timeout_crash_and_failed_turn_close_connection(self):
        for mode in ("timeout", "crash", "fail"):
            with self.subTest(mode=mode):
                backend = self.backend(mode, timeout=0.5)
                with self.assertRaises(BackendError):
                    list(backend.ask("value?", CONTEXT))
                self.assertIsNone(backend.process)


if __name__ == "__main__":
    unittest.main()
