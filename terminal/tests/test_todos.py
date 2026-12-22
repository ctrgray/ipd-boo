"""Exercise per-run persistence and agent handoff without touching user walkthroughs."""
import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from claude_backend import ClaudeBackend
from debugger import WalkthroughPdb
from test_claude_backend import fake_sdk, delta, done
from walkthrough_todos import RunTodos


class TodoTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.folder = self.root / "test"
        self.folder.mkdir()
        (self.folder / ".walkthrough").touch()
        scratch = patch("walkthrough_todos.SCRATCH", self.root)
        scratch.start()
        self.addCleanup(scratch.stop)
        self.todos = RunTodos(self.folder, Path("demo.py"), self.root)

    def test_claude_reads_stop_after_saving_and_returns_plain_text(self):
        async def script(client, prompt):
            self.assertIn("Request: improve this", self.todos.path.read_text())
            self.assertNotIn("Agent summary:", self.todos.path.read_text())
            self.assertIn("CURRENT DEBUGGER SNAPSHOT", prompt)
            self.assertIn("Request: improve this", prompt)
            return [delta("\x1b[31mImprove\n"), delta("this.\x1b[0m"), done()]

        backend = ClaudeBackend(sdk=fake_sdk(script), timeout=3)
        with WalkthroughPdb(backend=backend, todos=self.todos, stdout=io.StringIO()) as debugger:
            debugger.curframe = sys._getframe()
            debugger.do_todo("improve this")
        self.assertIn("Agent summary: Improve this.", self.todos.path.read_text())

    def test_cancel_and_error_keep_request_and_pause(self):
        for error in (KeyboardInterrupt(), RuntimeError()):
            backend = Mock()
            backend.ask.side_effect = error
            with WalkthroughPdb(backend=backend, todos=self.todos, stdout=io.StringIO()) as debugger:
                debugger.curframe = sys._getframe()
                debugger.do_todo("keep this")
                self.assertEqual(debugger.lastcmd, "")
        self.assertEqual(self.todos.path.read_text().count("Request: keep this"), 2)
        self.assertNotIn("Agent summary:", self.todos.path.read_text())

    def test_reject_symlink_and_expired_folder(self):
        folder = self.todos.path.parent
        folder.symlink_to(self.root)
        with self.assertRaises(ValueError):
            self.todos.add("unsafe", sys._getframe(), 1)
        folder.unlink()
        (self.folder / ".walkthrough").unlink()
        with self.assertRaises(ValueError):
            self.todos.add("expired", sys._getframe(), 1)
        self.assertFalse(self.todos.items)

    def test_removal_closes_gap_and_resets_counter(self):
        for request in ("first", "middle", "last"):
            self.todos.add(request, sys._getframe(), 1)
        self.todos.describe(self.todos.items[3], "Keep this summary")
        self.todos.remove(2)
        self.assertEqual(self.todos.items[2].request, "last")
        self.assertEqual(self.todos.items[2].description, "Keep this summary")
        self.assertEqual(self.todos.add("next", sys._getframe(), 1).number, 3)
        text = self.todos.path.read_text()
        self.assertNotIn("middle", text)
        self.assertEqual(text.count("**#2**"), 1)
        self.todos.clear()
        self.assertEqual(self.todos.add("restart", sys._getframe(), 1).number, 1)

    def test_failed_replace_preserves_old_contents(self):
        item = self.todos.add("keep this", sys._getframe(), 1)
        with patch.object(Path, "replace", side_effect=OSError):
            with self.assertRaises(OSError):
                self.todos.remove(item.number)
        self.assertIn("keep this", self.todos.path.read_text())
        self.assertIn(item.number, self.todos.items)
