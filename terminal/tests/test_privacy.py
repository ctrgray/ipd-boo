"""Only synthetic values. Never interpolate sensitive samples into failure messages."""

import inspect
import io
import json
from pathlib import Path
import sys
import tempfile
import tracemalloc
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from claude_backend import ClaudeBackend
from codex_backend import CodexBackend
from debugger import WalkthroughPdb
from live_inspection import LiveInspector, _bounded_page
from test_claude_backend import fake_sdk, done, delta
from walkthrough_context import snapshot, script_context, project_briefing
from walkthrough_privacy import MASK, scrub, prompt, tool_response, ScreeningError
from walkthrough_todos import RunTodos

SAMPLE = "gh" + "p_" + "X" * 36
CANARY = "synthetic" + "-marker"


def frame(**values):
    code = inspect.currentframe().f_code.replace(co_filename="<synthetic>")
    return SimpleNamespace(f_code=code, f_locals=values, f_lineno=1, f_back=None)


class PrivacyTests(unittest.TestCase):
    def test_formats_and_benign_text(self):
        for sample in (SAMPLE, "sk-" + "proj-" + "Z" * 30, "github_" + "pat_" + "z" * 40,
                       "AK" + "IA" + "Y" * 16, "eyJ" + "abcd.abcd.efgh",
                       "-----BEGIN " + "RSA PRIVATE KEY-----\n" + CANARY + "\n-----END RSA PRIVATE KEY-----",
                       "postgres://demo:" + CANARY + "@localhost/db", "Bearer " + CANARY):
            result = scrub("before " + sample + " and " + sample + " after")
            self.assertTrue(sample not in result and CANARY not in result and result.count(MASK) == 2)
            self.assertTrue(scrub(result) == result)
        for text in ("customer-000125", "https://example.org/path", "a" * 100000,
                     "token count is 35", "score = 12345", MASK):
            self.assertTrue(scrub(text) == text)
        self.assertLess(len(scrub("x" * 1000001)), 100)

    def test_snapshot_attachments_and_question(self):
        line = "client_password = '" + CANARY + "'"
        source = line + "\nscore = 42\n"
        with patch("linecache.getlines", return_value=source.splitlines(keepends=True)):
            context = snapshot(frame(password=CANARY, score=42, x=SAMPLE, nested=[{"api_key": CANARY}]),
                               entry_script=script_context("demo.py", source.encode()),
                               project_context=project_briefing("demo.md", source))
        text = prompt("why " + SAMPLE, context)
        self.assertTrue(CANARY not in text and SAMPLE not in text)
        self.assertIn("score = 42", text)
        self.assertEqual(json.loads(context), json.loads(text.split("\n", 1)[1].split("\nQUESTION:")[0]))
        clipped = script_context("demo.py", ("a" * 240 + SAMPLE).encode(), max_chars=500)
        self.assertTrue(SAMPLE[:10] not in clipped["source"])

    def test_stored_fields_dicts_callers_and_partitions(self):
        mapping = {"password": CANARY, "count": 42}
        caller = frame(d=mapping, obj=SimpleNamespace(api_key=CANARY), left=[SAMPLE], right=[SAMPLE])
        current = frame()
        current.f_back = caller
        read = LiveInspector(current)
        for path in ("d", "d.values()", "d.values()[0]", "d.keys()", 'd["password"]', "obj.api_key"):
            result = read("debugger_inspect", {"path": path, "frame": 1})
            self.assertTrue(CANARY not in json.dumps(result))
        view = read("debugger_inspect", {"path": "d.values()", "frame": 1})
        self.assertFalse(view["complete"])
        self.assertEqual(view["items"][1]["value"], 42)
        part = read("debugger_partition", {"parts": ["left", "right"], "frame": 1})
        self.assertEqual(part["overlap"]["sample"], [MASK])
        self.assertIn("error", read("debugger_partition", {"parts": ["d.values()", "left"], "frame": 1}))
        self.assertTrue(mapping["password"] == CANARY)

    def test_frame_projections(self):
        try:
            import pandas as pd
        except ImportError:
            self.skipTest("pandas not installed")
        table = pd.DataFrame({"score": [3], "api_token": [873651]})
        stop = frame(df=table, col=table["api_token"])
        self.assertTrue("873651" not in snapshot(stop))
        for path in ("df", "df.iloc[0]", "df.iloc[:,1]", "df.iloc[0,-1]", "df.head()", "col", "col[0]"):
            result = LiveInspector(stop)("debugger_inspect", {"path": path})
            self.assertTrue("873651" not in json.dumps(result))
        self.assertEqual(LiveInspector(stop)("debugger_inspect", {"path": "df.iloc[0,0]"})["value"], 3)

    def test_tool_mapping_and_source_block_across_window(self):
        text, failed = tool_response({"fields": {"password": CANARY, "count": 7}})
        self.assertFalse(failed)
        self.assertEqual(json.loads(text)["fields"]["count"], 7)
        self.assertTrue(CANARY not in text)
        lines = ["-----BEGIN " + "PRIVATE KEY-----\n"] + [CANARY + "\n"] * 30
        stop = frame()
        stop.f_lineno = 22
        with patch("linecache.getlines", return_value=lines):
            self.assertTrue(CANARY not in snapshot(stop))

    def test_screening_failures_withhold_data(self):
        with self.assertRaises(ScreeningError):
            prompt(SAMPLE, "{")
        text, failed = tool_response({"result": object(), "name": SAMPLE})
        self.assertTrue(failed and SAMPLE not in text)

    def test_both_transports_and_unmodified_local_todos(self):
        peer = Path(__file__).with_name("fake_server.py")
        codex = CodexBackend(command=[sys.executable, "-B", str(peer), "inspect"], timeout=5)
        captured = []
        send = codex._send

        def record(message):
            if message.get("method") == "turn/start":
                captured.append(message["params"]["input"][0]["text"])
            elif "result" in message:
                captured.append(message["result"]["contentItems"][0]["text"])
            send(message)

        codex._send = record

        async def replay(client, text):
            captured.append(text)
            tool = client.options.mcp_servers["debugger"].tools["debugger_inspect"]
            result = await tool.handler({"path": "x"})
            captured.append(result["content"][0]["text"])
            return [delta("ok"), done()]

        for backend in (codex, ClaudeBackend(sdk=fake_sdk(replay), timeout=5)):
            captured.clear()
            with tempfile.TemporaryDirectory() as tmp, patch("walkthrough_todos.SCRATCH", Path(tmp)):
                folder = Path(tmp) / "example"
                folder.mkdir()
                (folder / ".walkthrough").touch()
                todos = RunTodos(folder, Path("demo.py"), Path(tmp))
                out = io.StringIO()
                with WalkthroughPdb(backend=backend, todos=todos, stdout=out) as debugger:
                    debugger.curframe = frame(x=SAMPLE, score=42)
                    with patch("debugger.LiveInspector", return_value=lambda *args: {"error": SAMPLE, "count": 7}):
                        debugger.do_ask("check score " + SAMPLE)
                        debugger.do_todo("fix score " + SAMPLE)
                    self.assertTrue(SAMPLE in todos.path.read_text())
                self.assertEqual(len(captured), 4)
                self.assertTrue(all(SAMPLE not in item and MASK in item for item in captured))
                self.assertTrue(all("score" in item for item in captured[::2]))
                self.assertTrue(all(json.loads(item)["count"] == 7 for item in captured[1::2]))


class PagingTests(unittest.TestCase):
    def test_small_page_uses_bounded_memory(self):
        data = dict.fromkeys(range(150000), 1)
        read = LiveInspector(frame(data=data, rows=range(5)))
        tracemalloc.start()
        try:
            for path in ("data.keys()", "data.values()"):
                page = read("debugger_inspect", {"path": path, "offset": 149999, "limit": 2})
                self.assertEqual(page["returned"], 1)
                self.assertIsNone(page["next_offset"])
            self.assertLess(tracemalloc.get_traced_memory()[1], 500000)
        finally:
            tracemalloc.stop()
        read = LiveInspector(frame(rows=[0] * 200001))
        self.assertIn("error", read("debugger_inspect", {"path": "rows[:]"}))

    def test_empty_and_oversized(self):
        empty = _bounded_page({"offset": 0, "size": 0, "items": []})
        self.assertTrue(empty["complete"])
        huge = _bounded_page({"offset": 0, "size": 1, "items": ["x" * 11000]})
        self.assertIsNone(huge["next_offset"])
        self.assertFalse(huge["complete"])
        self.assertIn("note", huge)

    def test_wide_columns(self):
        try:
            import pandas as pd
        except ImportError:
            self.skipTest("pandas not installed")
        read = LiveInspector(frame(df=pd.DataFrame(columns=range(230))))
        page = read("debugger_inspect", {"path": "df.columns", "limit": 3})
        self.assertEqual(page["column_count"], 230)
        self.assertEqual(page["omitted_columns"], 227)
        self.assertFalse(page["complete"])
        self.assertEqual(page["next_offset"], 3)
