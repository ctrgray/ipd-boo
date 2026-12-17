"""Exercise ClaudeBackend against a synthetic Agent SDK, so no model or network is involved."""

import asyncio
import json
from pathlib import Path
import sys
import types
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from claude_backend import BUILTIN_TOOLS, MAX_INSPECTIONS, ClaudeBackend
from codex_backend import BackendError
from debugger import resolve_backend


CONTEXT = json.dumps({"phase": "paused", "locals": {"subtotal": {"type": "builtins.int", "summary": "5"}}})


class Block:
    def __init__(self, **fields):
        self.__dict__.update(fields)


class TextBlock(Block):
    pass


class ToolUseBlock(Block):
    pass


class AssistantMessage(Block):
    pass


class StreamEvent(Block):
    pass


class ResultMessage(Block):
    pass


def fake_sdk(script):
    """Build a module-like SDK whose client replays script(client, prompt) -> messages (or raises)."""
    sdk = types.SimpleNamespace(
        TextBlock=TextBlock, ToolUseBlock=ToolUseBlock, AssistantMessage=AssistantMessage, StreamEvent=StreamEvent,
        ResultMessage=ResultMessage, calls=[], clients=[],
    )
    sdk.tool = lambda name, description, schema: (lambda handler: types.SimpleNamespace(name=name, schema=schema, handler=handler))
    sdk.create_sdk_mcp_server = lambda name, tools: types.SimpleNamespace(name=name, tools={tool.name: tool for tool in tools})
    sdk.ClaudeAgentOptions = lambda **fields: types.SimpleNamespace(**fields)

    class Client:
        def __init__(self, options):
            self.options, self.prompts, self.disconnected = options, [], False
            sdk.clients.append(self)

        async def connect(self):
            pass

        async def query(self, prompt):
            self.prompts.append(prompt)

        async def receive_response(self):
            for message in await script(self, self.prompts[-1]):
                yield message

        async def disconnect(self):
            self.disconnected = True

    sdk.ClaudeSDKClient = Client
    return sdk


def delta(text):
    return StreamEvent(event={"type": "content_block_delta", "delta": {"type": "text_delta", "text": text}})


def done(**fields):
    return ResultMessage(is_error=False, subtype="success", result="", **fields)


class ClaudeBackendTests(unittest.TestCase):
    def backend(self, script, timeout=5):
        sdk = fake_sdk(script)
        backend = ClaudeBackend(timeout=timeout, sdk=sdk)
        self.addCleanup(backend.close)
        return backend, sdk

    def test_streams_text_and_dedupes_final_message(self):
        async def script(client, prompt):
            return [delta("Subtotal "), delta("is 5."), AssistantMessage(content=[TextBlock(text="Subtotal is 5.")]), done()]

        backend, sdk = self.backend(script)
        self.assertEqual("".join(backend.ask("value?", CONTEXT)), "Subtotal is 5.")
        self.assertIn("CURRENT DEBUGGER SNAPSHOT", sdk.clients[0].prompts[0])
        self.assertIn("QUESTION:\nvalue?", sdk.clients[0].prompts[0])

    def test_uses_final_text_when_nothing_streamed(self):
        async def script(client, prompt):
            return [AssistantMessage(content=[TextBlock(text="Whole answer.")]), done()]

        backend, _ = self.backend(script)
        self.assertEqual("".join(backend.ask("value?", CONTEXT)), "Whole answer.")

    def test_conversation_is_reused_then_cleared(self):
        async def script(client, prompt):
            return [AssistantMessage(content=[TextBlock(text=f"turn {len(client.prompts)}")]), done()]

        backend, sdk = self.backend(script)
        self.assertEqual("".join(backend.ask("one", CONTEXT)), "turn 1")
        self.assertEqual("".join(backend.ask("two", CONTEXT)), "turn 2")
        self.assertEqual(len(sdk.clients), 1)
        backend.clear()
        self.assertTrue(sdk.clients[0].disconnected)
        self.assertEqual("".join(backend.ask("three", CONTEXT)), "turn 1")
        self.assertEqual(len(sdk.clients), 2)

    def test_locks_down_options(self):
        async def script(client, prompt):
            return [done()]

        backend, sdk = self.backend(script)
        list(backend.ask("value?", CONTEXT))
        options = sdk.clients[0].options
        self.assertEqual(options.tools, [])
        self.assertEqual(options.disallowed_tools, BUILTIN_TOOLS)
        self.assertEqual(options.allowed_tools, ["mcp__debugger__debugger_inspect", "mcp__debugger__debugger_partition"])
        self.assertEqual(options.permission_mode, "dontAsk")
        self.assertEqual(options.setting_sources, [])
        self.assertTrue(options.strict_mcp_config)
        self.assertEqual(options.effort, "low")
        self.assertEqual(options.model, "claude-haiku-5-5")
        self.assertNotIn(".", str(options.cwd)[-1:])  # an empty scratch directory, not the project

    def test_inspection_tools_call_the_live_inspector_and_report_errors(self):
        seen = []

        def inspector(tool, arguments):
            seen.append((tool, arguments))
            return {"error": "no such path"} if arguments.get("path") == "bad" else {"mece": True}

        async def script(client, prompt):
            tools = client.options.mcp_servers["debugger"].tools
            good = await tools["debugger_partition"].handler({"parts": ["a", "b"], "universe_size": 4})
            bad = await tools["debugger_inspect"].handler({"path": "bad"})
            return [AssistantMessage(content=[TextBlock(text=good["content"][0]["text"] + str(bad["is_error"]))]), done()]

        backend, _ = self.backend(script)
        answer = "".join(backend.ask("MECE?", CONTEXT, inspector=inspector))
        self.assertIn('"mece": true', answer)
        self.assertTrue(answer.endswith("True"))
        self.assertEqual(seen[0], ("debugger_partition", {"parts": ["a", "b"], "universe_size": 4}))

    def test_inspection_limit_stops_the_question(self):
        async def script(client, prompt):
            tool = client.options.mcp_servers["debugger"].tools["debugger_inspect"]
            for _ in range(MAX_INSPECTIONS + 1):
                await tool.handler({"path": ""})
            return [AssistantMessage(content=[TextBlock(text="never shown")]), done()]

        backend, _ = self.backend(script)
        with self.assertRaisesRegex(BackendError, "live inspections"):
            list(backend.ask("loop?", CONTEXT, inspector=lambda tool, arguments: {}))
        self.assertIsNone(backend._client)

    def test_blocks_unexpected_tool_use_and_failed_turns_and_sdk_errors(self):
        async def tool_use(client, prompt):
            return [AssistantMessage(content=[ToolUseBlock(name="Bash", input={})]), done()]

        async def failed(client, prompt):
            return [ResultMessage(is_error=True, subtype="error_during_execution", result="boom")]

        async def crashes(client, prompt):
            raise RuntimeError("secret detail")

        for script in (tool_use, failed, crashes):
            with self.subTest(script=script.__name__):
                backend, _ = self.backend(script)
                with self.assertRaises(BackendError) as caught:
                    list(backend.ask("value?", CONTEXT))
                self.assertNotIn("secret detail", str(caught.exception))
                self.assertIsNone(backend._client)

    def test_timeout_closes_the_connection(self):
        async def script(client, prompt):
            await asyncio.sleep(30)

        backend, sdk = self.backend(script, timeout=0.3)
        with self.assertRaisesRegex(BackendError, "timed out"):
            list(backend.ask("value?", CONTEXT))
        self.assertIsNone(backend._loop)

    def test_missing_sdk_is_a_clear_error(self):
        backend = ClaudeBackend(sdk=None)
        original = sys.modules.get("claude_agent_sdk")
        sys.modules["claude_agent_sdk"] = None  # makes the import fail
        self.addCleanup(lambda: sys.modules.pop("claude_agent_sdk", None) if original is None else sys.modules.__setitem__("claude_agent_sdk", original))
        with self.assertRaisesRegex(BackendError, "pip install claude-agent-sdk"):
            list(backend.ask("value?", CONTEXT))


class ResolveBackendTests(unittest.TestCase):
    def test_explicit_choice_wins(self):
        self.assertEqual(resolve_backend("claude", ("definitely-not-installed",)), "claude")
        self.assertEqual(resolve_backend("codex", ("definitely-not-installed",)), "codex")

    def test_auto_keeps_codex_unless_only_claude_is_installed(self):
        has_sdk = __import__("importlib.util").util.find_spec("claude_agent_sdk") is not None
        self.assertEqual(resolve_backend("auto", ("sh",)), "codex")  # an installed command stands in for codex
        self.assertEqual(resolve_backend("auto", ("definitely-not-installed",)), "claude" if has_sdk else "codex")


if __name__ == "__main__":
    unittest.main()
