"""Drive the debugger in a real POSIX pseudo-terminal using synthetic code only."""

import ast
import errno
import json
import os
from pathlib import Path
import re
import select
import shlex
import subprocess
import sys
import tempfile
import time
import unittest

if os.name == "posix":
    import fcntl
    import pty
    import termios


ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(os.name == "posix", "PTY tests require POSIX")
class TerminalTests(unittest.TestCase):
    def launch(self, *arguments, timeout=12, environment=None):
        terminal = Terminal(arguments, timeout, environment)
        self.addCleanup(terminal.close)
        terminal.startup = ""
        if (environment or {}).get("TERM") != "dumb":
            terminal.startup = terminal.until("Press any key to begin.")
            os.write(terminal.master, b" ")
        terminal.startup += terminal.until_prompt()
        return terminal

    def test_local_prints_stay_available_while_agent_snapshot_is_screened(self):
        with tempfile.TemporaryDirectory(dir=ROOT / "tests") as directory:
            target = Path(directory) / "example.py"
            target.write_text("password = 'local-only-fixture'\n# DEBUG_START\npass\n")
            terminal = self.launch("--start-at", "DEBUG_START", str(target))
            for command in ("p password", "pp password"):
                self.assertTrue("local-only-fixture" in terminal.command(command))
            self.assertTrue("local-only-fixture" not in terminal.command("show-context all"))

    def test_debugger_skip_default_and_launch_toggle_change_stepping(self):
        with tempfile.TemporaryDirectory(dir=ROOT / "tests") as directory:
            target = Path(directory) / "wrapper.py"
            target.write_text(
                "def helper():\n"
                "    return 42\n"
                "def wrapper():\n"
                "    __debuggerskip__ = True\n"
                "    value = helper()\n"
                "    __debuggerskip__ = False\n"
                "    return value\n"
                "# DEBUG_START\n"
                "result = wrapper()\n"
                "print(result)\n"
            )
            for flags, skipping in (([], False), (["--check-debugger-skip"], True),
                                    (["--check-debugger-skip", "--no-check-debugger-skip"], False)):
                with self.subTest(flags=flags):
                    terminal = self.launch(*flags, "--start-at", "DEBUG_START", str(target),
                                           environment={"NO_COLOR": "1"})
                    self.assertIn("skip checks on" if skipping else "skip checks off", terminal.startup)
                    # Instance settings must not mutate IPython's shared defaults.
                    upstream = terminal.command(
                        "p __import__('IPython.core.debugger', fromlist=['Pdb']).Pdb.default_predicates['debuggerskip']"
                    )
                    self.assertIn("\nTrue\n", upstream)
                    terminal.command("s")
                    frame = selected_frame(terminal.command("show-context all"))
                    self.assertEqual(frame["function"], "<module>" if skipping else "wrapper")
                    if skipping:
                        self.assertIn("\n42\n", terminal.command("p result"))
                    terminal.send("q")
                    terminal.finish()

    def test_explicit_breakpoints_still_stop_inside_skipped_helpers(self):
        with tempfile.TemporaryDirectory(dir=ROOT / "tests") as directory:
            target = Path(directory) / "helper.py"
            target.write_text(
                "def helper():\n"
                "    __debuggerskip__ = True\n"
                "    value = 42\n"
                "    return value\n"
                "# DEBUG_START\n"
                "result = helper()\n"
                "print(result)\n"
            )
            for flags in ([], ["--check-debugger-skip"]):
                with self.subTest(flags=flags):
                    terminal = self.launch(*flags, "--start-at", "DEBUG_START", str(target),
                                           environment={"NO_COLOR": "1"})
                    terminal.command("b 3")
                    terminal.command("c")
                    self.assertEqual(selected_frame(terminal.command("show-context all"))["function"], "helper")
                    self.assertIn("False", terminal.command("p 'value' in locals()"))
                    terminal.send("q")
                    terminal.finish()

    def test_existing_file_stops_at_entry_or_nested_line_without_edits(self):
        with tempfile.TemporaryDirectory(dir=ROOT / "tests") as directory:
            target = Path(directory) / "original.py"
            source = (
                "import sys\n"
                "def main():\n"
                "    prepared = 42\n"
                "    result = prepared + 1\n"
                "    print('RESULT', result, sys.argv[1:])\n"
                "main()\n"
            )
            target.write_text(source)
            terminal = self.launch(str(target))
            self.assertIn("original.py:1", terminal.startup)
            self.assertIn("False", terminal.command("p 'sys' in globals()"))
            terminal.send("q")
            terminal.finish()

            terminal = self.launch("--break-at", "4", str(target), "--example", "two words")
            self.assertIn("original.py:4", terminal.startup)
            self.assertIn("42", terminal.command("p prepared"))
            self.assertIn("False", terminal.command("p 'result' in locals()"))
            terminal.command("n")
            self.assertIn("43", terminal.command("p result"))
            terminal.send("c")
            self.assertIn("RESULT 43 ['--example', 'two words']", terminal.finish())
            self.assertEqual(target.read_text(), source)

    def test_invalid_line_breakpoints_fail_before_running_target(self):
        with tempfile.TemporaryDirectory(dir=ROOT / "tests") as directory:
            target = Path(directory) / "original.py"
            sentinel = Path(directory) / "executed"
            target.write_text(f"open({str(sentinel)!r}, 'w').close()\n# comment\n\nvalue = 1\n")
            for arguments in (
                ["--break-at", "0"], ["--break-at", "-1"],
                ["--break-at", "2"], ["--break-at", "3"], ["--break-at", "99"],
                ["--break-at", "4", "--start-at", "DEBUG_START"],
            ):
                with self.subTest(arguments=arguments):
                    result = subprocess.run(
                        [sys.executable, "-B", str(ROOT / "debugger.py"), *arguments, str(target)],
                        capture_output=True, text=True,
                    )
                    self.assertNotEqual(result.returncode, 0)
                    self.assertFalse(sentinel.exists())

    def test_loading_preview_stops_before_the_prompt_or_target_output(self):
        for stream in (None, "stdout", "stderr"):
            with self.subTest(stream=stream), tempfile.TemporaryDirectory(dir=ROOT / "tests") as directory:
                target = Path(directory) / "example.py"
                output = f"print('SETUP OUTPUT', file=sys.{stream})\n" if stream else ""
                target.write_text(
                    "import sys, time\n"
                    "time.sleep(0.8)\n"
                    + output
                    + "time.sleep(0.8)\n"
                    "# DEBUG_START\n"
                    "value = 1\n"
                )
                terminal = self.launch("--start-at", "DEBUG_START", str(target))
                # IPython's invisible title sequence can appear during initialization.
                startup = re.sub(r"\x1b\][^\x07]*\x07", "", terminal.startup)
                self.assertRegex(startup, r"Loading\.{4,}\n")
                if stream:
                    self.assertRegex(startup, r"(?m)^SETUP OUTPUT\n")

                # A paused debugger must not keep writing animation dots.
                time.sleep(0.6)
                self.assertNotIn(".", terminal.command("p 123"))
                self.assertNotIn("_LoadingOutput", terminal.command("p (type(sys.stdout).__name__, type(sys.stderr).__name__)"))
                terminal.send("q")
                terminal.finish()

    def test_loading_preview_stays_in_the_entry_script_above_helpers(self):
        with tempfile.TemporaryDirectory(dir=ROOT / "tests") as directory:
            (Path(directory) / "slow_setup.py").write_text(
                "import time\n"
                "time.sleep(0.8)\n"
                "def prepare():\n"
                "    time.sleep(0.8)\n"
            )
            target = Path(directory) / "example.py"
            target.write_text(
                "import slow_setup\n"
                "def prepare():\n"
                "    slow_setup.prepare()\n"
                "def main():\n"
                "    prepare()  # phase one\n"
                "    prepare()  # phase two\n"
                "    # DEBUG_START\n"
                "    value = 1\n"
                "main()\n"
            )
            terminal = self.launch("--start-at", "DEBUG_START", str(target))
            self.assertIn("example.py\x1b[0m", terminal.raw_output)
            self.assertIn("example.py:1\x1b[0m", terminal.raw_output)
            self.assertNotIn("slow_setup.py:", terminal.raw_output)
            self.assertNotIn("example.py:3\x1b[0m", terminal.raw_output)
            for lineno, phase in ((5, "one"), (6, "two")):
                self.assertIn(f"example.py:{lineno}\x1b[0m", terminal.raw_output)
                updates = re.findall(
                    rf"\x1b\[2;38;5;244m>\s+{lineno} \|    prepare\(\)  # phase {phase}\x1b\[0m",
                    terminal.raw_output,
                )
                self.assertEqual(len(updates), 1, "The preview should redraw only when the script location changes.")
            terminal.send("q")
            terminal.finish()

    def test_intro_consumes_key_and_erases_only_prompt_before_running(self):
        for key in (b"q", b"\x1b[A"):
            terminal = Terminal(("--demo", "--start-at", "DEBUG_START"), 12)
            self.addCleanup(terminal.close)
            terminal.until("Press any key to begin.  ")
            if key == b"\x1b[A":
                terminal.until("\b\b\b.. \b\b\b...\b\b\b.  ")
                self.assertEqual(terminal.raw_output.count("Press any key"), 1)
            self.assertNotIn("ipdb>", terminal.raw_output)
            os.write(terminal.master, key)
            terminal.until_prompt()
            self.assertNotIn("\x1b[?1049", terminal.raw_output)
            self.assertNotIn("\x1b[2J", terminal.raw_output)
            self.assertEqual(terminal.raw_output.count("IPD-BOO"), 1)
            prompt = terminal.raw_output.index("Press any key")
            erased = terminal.raw_output.index("\x1b[2K", prompt)
            self.assertLess(erased, terminal.raw_output.index("n next"))
            self.assertIn("alpha", terminal.command("p records"))
            terminal.send("q")
            terminal.finish()

    def test_header_reminder_and_source_styles_follow_stepping(self):
        with tempfile.TemporaryDirectory(dir=ROOT / "tests") as directory:
            target = Path(directory) / "example.py"
            target.write_text("# DEBUG_START\nvalue = 1\n# A comment passed while stepping\nvalue += 1\nprint(value)\n")
            terminal = self.launch("--start-at", "DEBUG_START", *fake_backend_options(), str(target))
            self.assertIn("(o o)", terminal.startup)
            self.assertIn("IPD-BOO", terminal.startup)
            self.assertIn("A ghost in your shell", terminal.startup)
            self.assertIn("Type h for the command cheat sheet", terminal.startup)
            self.assertIn("Step through Python, inspect live values", terminal.startup)
            self.assertIn("ask Why is this list empty?", terminal.startup)
            self.assertIn("todo handle empty lists here", terminal.startup)
            self.assertNotIn("todo remove 2", terminal.startup)
            self.assertEqual(terminal.startup.count("/" * 64), 2)
            self.assertGreater(terminal.startup.rindex("/" * 64), terminal.startup.index("debugger skip checks"))
            self.assertRegex(terminal.raw_output, r"\x1b\[34mn next \|[^\n]+\x1b\[0m")
            self.assertRegex(source_row(terminal.raw_output, "value = 1"), r"^\x1b\[1;38;5;214m.*▶.*value = 1\x1b\[0m$")
            self.assertNotIn("\x1b[2;38;5;244m", source_row(terminal.raw_output, "value += 1"))
            self.assertIn(f"\x1b[32m{target}:2\x1b[0m\n", terminal.raw_output)
            self.assertIn("r return | l . location | unt LINE | ask QUESTION | todo CHANGE", terminal.startup)
            self.assertNotIn("show-briefing", terminal.startup)
            self.assertNotIn("p / pp EXPR", terminal.startup)
            self.assertNotIn("p/pp inspect", terminal.startup)

            # One step changes the pending line; syntax colors cannot override it.
            output = terminal.raw_command("n")
            self.assertRegex(source_row(output, "value = 1"), r"^\x1b\[2;38;5;244m[^\x1b]+\x1b\[0m$")
            self.assertRegex(source_row(output, "# A comment passed while stepping"), r"^\x1b\[2;38;5;244m[^\x1b]+\x1b\[0m$")
            self.assertRegex(source_row(output, "value += 1"), r"^\x1b\[1;38;5;214m[^\x1b]+\x1b\[0m$")
            future = source_row(output, "print(value)")
            self.assertNotIn("\x1b[1;38;5;214m", future)
            self.assertNotIn("\x1b[2;38;5;244m", future)

            # Listing, questions, and previews do not advance source history.
            terminal.command("show-context all")
            terminal.command("ask Explain value")
            self.assertRegex(terminal.raw_command("l"), r"\x1b\[34mn next \|[^\n]+\x1b\[0m")
            for command in ("l .", "ll"):
                output = terminal.raw_command(command)
                self.assertRegex(output, r"\x1b\[34mn next \|[^\n]+\x1b\[0m")
                self.assertIn(f"> \x1b[32m{target}:4\x1b[0m\n", output)
                self.assertIn("\x1b[2;38;5;244m", source_row(output, "value = 1"))
                self.assertIn("\x1b[1;38;5;214m", source_row(output, "value += 1"))
            output = terminal.raw_command("n")
            self.assertIn("\x1b[2;38;5;244m", source_row(output, "value = 1"))
            self.assertIn("\x1b[2;38;5;244m", source_row(output, "# A comment passed while stepping"))
            self.assertIn("\x1b[2;38;5;244m", source_row(output, "value += 1"))
            self.assertIn("\x1b[1;38;5;214m", source_row(output, "print(value)"))
            self.assertEqual(terminal.raw_output.count("IPD-BOO"), 1)
            terminal.send("q")
            terminal.finish()

    def test_stepping_shows_four_source_lines_on_each_side(self):
        with tempfile.TemporaryDirectory(dir=ROOT / "tests") as directory:
            target = Path(directory) / "example.py"
            lines = [f"value = {number}\n" for number in range(1, 21)]
            lines.insert(9, "# DEBUG_START\n")
            target.write_text("".join(lines))
            terminal = self.launch("--start-at", "DEBUG_START", str(target))
            self.assertIn("value = 7\n", terminal.startup)
            self.assertIn("value = 14\n", terminal.startup)
            self.assertNotIn("value = 6\n", terminal.startup)
            self.assertNotIn("value = 15\n", terminal.startup)
            output = terminal.command("n")
            self.assertIn("value = 8\n", output)
            self.assertIn("value = 15\n", output)
            self.assertNotIn("value = 7\n", output)
            self.assertNotIn("value = 16\n", output)
            terminal.send("q")
            terminal.finish()

    def test_loop_pending_color_takes_precedence_over_previous_line(self):
        with tempfile.TemporaryDirectory(dir=ROOT / "tests") as directory:
            target = Path(directory) / "example.py"
            target.write_text("# DEBUG_START\nfor item in range(2): pass\nprint('done')\n")
            terminal = self.launch("--start-at", "DEBUG_START", str(target))
            output = terminal.raw_command("n")
            loop_row = source_row(output, "for item in range(2): pass")
            following_row = source_row(output, "print('done')")
            pending = "\x1b[1;38;5;214m"
            history = "\x1b[2;38;5;244m"
            # Python versions can report different stops for a one-line loop.
            if "▶" in loop_row:
                self.assertIn(pending, loop_row)
                self.assertNotIn(history, loop_row)
                self.assertNotIn(pending, following_row)
            else:
                self.assertIn("▶", following_row)
                self.assertIn(pending, following_row)
                self.assertIn(history, loop_row)
                self.assertNotIn(pending, loop_row)
            terminal.send("q")
            terminal.finish()

    def test_local_summaries_follow_steps_without_advancing_during_inspection(self):
        with tempfile.TemporaryDirectory(dir=ROOT / "tests") as directory:
            target = Path(directory) / "example.py"
            target.write_text(
                "def main():\n"
                "    total = 4\n"
                "    items = [1]\n"
                "    temporary = 8\n"
                "    # DEBUG_START\n"
                "    total += 1\n"
                "    items.append(2)\n"
                "    del temporary\n"
                "    fresh = 'ok'\n"
                "    print('TARGET-OUTPUT', fresh)\n\n"
                "if __name__ == '__main__':\n"
                "    main()\n"
            )
            terminal = self.launch("--start-at", "DEBUG_START", *fake_backend_options(), str(target))
            self.assertIn(f"> {target}:6\n", terminal.startup)
            self.assertNotIn(f"{target}(6)main()", terminal.startup)
            self.assertNotRegex(terminal.startup, r"(?m)^(Added|Changed|Deleted):")
            output = terminal.raw_command("n")
            self.assertIn("\x1b[38;5;80mChanged: total = 5 (was 4)\x1b[0m", output)

            # Enter repeats next, advancing to the deletion without a new alias.
            self.assertIn("Changed: items =", terminal.command(""))
            for command in ("show-context all", "w", "u", "d", "total", "p total", "ask Explain total", ""):
                output = terminal.command(command)
                self.assertNotRegex(output, r"(?m)^(Added|Changed|Deleted):")
                if command == "":
                    self.assertNotIn("Asking Codex", output)
            self.assertIn("Deleted: temporary (was 8)", terminal.command("n"))
            self.assertIn("Added: fresh = 'ok'", terminal.command("n"))
            self.assertIn("\nTARGET-OUTPUT ok\n", terminal.raw_command("n"))
            terminal.send("q")
            terminal.finish()

    def test_truecolor_agent_replies_and_command_errors(self):
        with tempfile.TemporaryDirectory(dir=ROOT / "tests") as directory:
            target = Path(directory) / "example.py"
            target.write_text("# DEBUG_START\nvalue = 1\nvalue += 1\nprint(value)\n")
            terminal = self.launch(
                "--start-at", "DEBUG_START", *fake_backend_options("ansi"), str(target),
                environment={"COLORTERM": "truecolor"},
            )
            self.assertIn("\x1b[1;38;2;251;191;36m", source_row(terminal.raw_output, "value = 1"))
            output = terminal.raw_command("n")
            self.assertIn("\x1b[2;38;2;107;114;128m", source_row(output, "value = 1"))
            self.assertIn("\x1b[38;2;94;234;212mAdded: value = 1\x1b[0m", output)
            output = terminal.raw_command("ask Explain value")
            self.assertIn("\x1b[38;2;167;139;250mAsking Codex", output)
            self.assertIn("\x1b[38;2;167;139;250mSynthetic ", output)
            self.assertNotIn("\x1b[31m", output)
            self.assertNotIn("\x1b[0m31m", output)
            self.assertTrue(output.endswith("\x1b[0m\nipdb> "))
            self.assertIn("\x1b[38;2;248;113;113m*** ", terminal.raw_command("p undefined_name"))
            terminal.send("q")
            terminal.finish()

    def test_frame_navigation_and_return_keep_execution_markers_truthful(self):
        with tempfile.TemporaryDirectory(dir=ROOT / "tests") as directory:
            target = Path(directory) / "example.py"
            target.write_text(
                "def child():\n"
                "    value = 1\n"
                "    return value\n\n"
                "# DEBUG_START\n"
                "result = child()\n"
                "print(result)\n"
            )
            terminal = self.launch("--start-at", "DEBUG_START", str(target))
            # Call entry highlights the definition before the body starts executing.
            for output in (terminal.raw_command("s"), terminal.raw_command("l .")):
                self.assertRegex(source_row(output, "def child():"), r"^\x1b\[1;38;5;214m.*▶.*def child\(\):\x1b\[0m$")
            self.assertNotIn("\x1b[1;38;5;214m", terminal.raw_command("u"))
            self.assertIn("\x1b[1;38;5;214m", source_row(terminal.raw_command("d"), "def child():"))
            self.assertIn("\x1b[1;38;5;214m", source_row(terminal.raw_command("s"), "    value = 1"))
            self.assertIn("Function: child", terminal.command("w"))
            self.assertNotIn("\x1b[1;38;5;214m", terminal.raw_command("u"))
            self.assertIn("\x1b[1;38;5;214m", source_row(terminal.raw_command("d"), "    value = 1"))
            output = terminal.raw_command("n")
            self.assertIn("\x1b[2;38;5;244m", source_row(output, "    value = 1"))
            self.assertIn("\x1b[1;38;5;214m", source_row(output, "    return value"))
            output = terminal.raw_command("r")
            self.assertNotIn("\x1b[1;38;5;214m", output)
            self.assertIn("\x1b[2;38;5;244m", source_row(output, "    return value"))
            output = terminal.raw_command("n")
            self.assertIn("\x1b[2;38;5;244m", source_row(output, "result = child()"))
            self.assertIn("\x1b[1;38;5;214m", source_row(output, "print(result)"))
            terminal.send("q")
            terminal.finish()

    def test_exception_and_post_mortem_do_not_show_a_pending_statement(self):
        with tempfile.TemporaryDirectory(dir=ROOT / "tests") as directory:
            target = Path(directory) / "example.py"
            target.write_text("# DEBUG_START\nraise ValueError('expected')\n")
            terminal = self.launch("--start-at", "DEBUG_START", str(target))
            output = terminal.raw_command("n")
            self.assertNotIn("\x1b[1;38;5;214m", output)
            self.assertIn("\x1b[38;5;203mValueError: expected\x1b[0m", output)
            output = terminal.raw_command("c")
            self.assertIn("Traceback", output)
            self.assertNotIn("\x1b[1;38;5;214m", output)
            self.assertIn("\x1b[2;38;5;244m", source_row(output, "# DEBUG_START"))
            self.assertIn("\x1b[38;5;203mTraceback", output)
            terminal.send("q")
            terminal.finish()

    def test_no_color_and_dumb_terminals_keep_plain_source_markers(self):
        for environment in ({"NO_COLOR": "1"}, {"TERM": "dumb"}):
            with self.subTest(environment=environment):
                terminal = self.launch("--demo", "--start-at", "DEBUG_START", environment=environment)
                # IPython may set the terminal title; NO_COLOR disables SGR styling.
                self.assertNotRegex(terminal.raw_output, r"\x1b\[[0-9;]*m")
                # Only the interactive start prompt needs a line erase.
                self.assertEqual(terminal.raw_output.count("\x1b[2K"), int("NO_COLOR" in environment))
                self.assertIn("▶", terminal.startup)
                output = terminal.raw_command("n")
                self.assertNotRegex(output, r"\x1b\[[0-9;]*m")
                self.assertIn("Added: result =", output)
                terminal.send("q")
                terminal.finish()

    def test_redirected_output_and_ascii_terminal(self):
        # Redirected output must stay plain even when TERM normally enables color.
        environment = dict(os.environ, IPY_TEST_SIMPLE_PROMPT="1", TERM="xterm-256color")
        environment.pop("NO_COLOR", None)
        result = subprocess.run(
            [sys.executable, "-B", str(ROOT / "debugger.py"), "--demo"],
            input="q\n", capture_output=True, text=True, env=environment, timeout=12,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("IPD-BOO", result.stdout)
        self.assertNotIn("\x1b[", result.stdout)

        # The marker must remain usable under a genuine ASCII output encoding.
        terminal = self.launch(
            "--demo", "--start-at", "DEBUG_START", environment={"PYTHONIOENCODING": "ascii"},
        )
        self.assertRegex(terminal.startup, r"(?m)^\s*>\s+\d+\s+result = summarize")
        terminal.send("q")
        terminal.finish()

    def test_question_checks_complete_live_arrays_and_stays_paused(self):
        with tempfile.TemporaryDirectory(dir=ROOT / 'tests') as directory:
            target = Path(directory) / 'example.py'
            target.write_text(
                'try:\n'
                '    import numpy as np\n'
                'except ImportError:\n'
                '    left, right = list(range(40)), list(range(40, 80))\n'
                'else:\n'
                '    left, right = np.arange(40), np.arange(40, 80)\n'
                '# DEBUG_START\n'
                'result = len(left) + len(right)\n'
            )
            terminal = self.launch('--start-at', 'DEBUG_START', *fake_backend_options('inspect'), str(target))
            before = selected_frame(terminal.command("show-context all"))
            self.assertIn('"mece": true', terminal.command('ask Are left and right MECE over indices 0 through 79?'))
            terminal.command('!right[-1] = 39')
            answer = terminal.command('ask Are they still MECE?')
            self.assertIn('"mece": false', answer)
            self.assertIn('"sample": [39]', answer)
            self.assertIn('"sample": [79]', answer)
            self.assertEqual(before, selected_frame(terminal.command("show-context all")))
            self.assertIn('\nFalse\n', terminal.command("p 'result' in locals()"))
            terminal.send('q')
            terminal.finish()

    def test_questions_include_entry_script_inside_an_imported_function(self):
        with tempfile.TemporaryDirectory(dir=ROOT / "tests") as directory:
            folder = Path(directory)
            (folder / "consumer.py").write_text(
                "def consume(settings):\n    return settings['scale'] * 2\n"
            )
            target = folder / "example.py"
            source = (
                "from consumer import consume\n\n"
                "def main():\n"
                "    settings = {'scale': 7}\n"
                "    # DEBUG_START\n"
                "    result = consume(settings)\n"
                "    print(result)\n\n"
                "if __name__ == '__main__':\n"
                "    main()\n"
            )
            target.write_text(source)
            terminal = self.launch("--start-at", "DEBUG_START", *fake_backend_options("entry-script"), str(target))
            terminal.command("s")
            preview = context_payload(terminal.command("show-context all"))
            self.assertEqual(preview["selected_frame"]["function"], "consume")
            entry = preview["entry_script"]
            self.assertEqual(entry["file"], str(target))
            self.assertEqual(entry["source"], source)
            self.assertFalse(entry["truncated"])

            # The question receives exactly the script previewed locally.
            answer = terminal.command("ask How was the caller configured?")
            supplied, _ = json.JSONDecoder().raw_decode(answer.split("entry_script=", 1)[1])
            self.assertEqual(supplied, entry)

            # Editing the file or clearing chat must not replace the launch-time source.
            target.write_text("raise AssertionError('edited after launch')\n")
            terminal.command("chat-clear")
            answer = terminal.command("ask Show the caller again")
            supplied, _ = json.JSONDecoder().raw_decode(answer.split("entry_script=", 1)[1])
            self.assertEqual(supplied, entry)
            self.assertEqual(selected_frame(terminal.command("show-context all")), preview["selected_frame"])
            terminal.send("q")
            terminal.finish()

    def test_briefing_matches_preview_inside_imported_code_and_after_clear(self):
        with tempfile.TemporaryDirectory(dir=ROOT / "tests") as directory:
            folder = Path(directory)
            (folder / "consumer.py").write_text("def consume(value):\n    return value * 2\n")
            target = folder / "example.py"
            target.write_text("from consumer import consume\nvalue = 7\n# DEBUG_START\nresult = consume(value)\n")
            briefing = folder / "project_context.md"
            text = "# Project purpose\nEstimate a synthetic effect: \u03bb\U0001f680.\n"
            briefing.write_text(text, encoding="utf-8")
            terminal = self.launch(
                "--start-at", "DEBUG_START", "--project-context", str(briefing),
                *fake_backend_options("project-context"), str(target),
            )
            terminal.command("s")
            preview = context_payload(terminal.command("show-context all"))
            self.assertEqual(preview["selected_frame"]["function"], "consume")
            attached = preview["project_context"]
            self.assertEqual(attached["file"], str(briefing))
            self.assertEqual(attached["text"], text)
            self.assertFalse(attached["truncated"])
            for attempt in range(2):
                if attempt:
                    briefing.write_text("Changed after launch", encoding="utf-8")
                    terminal.command("chat-clear")
                displayed = terminal.command("show-briefing")
                self.assertIn(text, displayed)
                self.assertIn(str(briefing), displayed)
                self.assertNotIn("Changed after launch", displayed)
                answer = terminal.command("ask What does this function do for the project?")
                supplied, _ = json.JSONDecoder().raw_decode(answer.split("project_context=", 1)[1])
                self.assertEqual(supplied, attached)
                self.assertEqual(context_payload(terminal.command("show-context all")), preview)
            terminal.send("q")
            terminal.finish()

    def test_briefing_preview_and_stepping_do_not_start_backend(self):
        with tempfile.TemporaryDirectory(dir=ROOT / "tests") as directory:
            folder = Path(directory)
            target = folder / "example.py"
            target.write_text("# DEBUG_START\nvalue = 1\nvalue += 1\n")
            briefing = folder / "project_context.md"
            briefing.write_text("A local-only walkthrough", encoding="utf-8")
            sentinel = folder / "backend-started"
            peer = folder / "backend.py"
            peer.write_text(f"from pathlib import Path\nPath({str(sentinel)!r}).touch()\n")
            command = shlex.join([sys.executable, "-B", str(peer)])
            terminal = self.launch(
                "--start-at", "DEBUG_START", "--project-context", str(briefing),
                "--codex-command", command, str(target),
            )
            terminal.command("show-context all")
            self.assertIn("A local-only walkthrough", terminal.command("show-briefing"))
            self.assertIn("Usage: show-briefing", terminal.command("show-briefing unexpected"))
            terminal.command("n")
            terminal.command("show-context all")
            self.assertFalse(sentinel.exists())
            terminal.send("q")
            terminal.finish()

    def test_show_context_outline_sections_and_clash_free_names(self):
        with tempfile.TemporaryDirectory(dir=ROOT / "tests") as directory:
            target = Path(directory) / "clash.py"
            target.write_text(
                "def main():\n"
                "    context = {'k': 1}\n"
                "    briefing = 'mine'\n"
                "    ask = [10, 20]\n"
                "    # DEBUG_START\n"
                "    return context\n"
                "main()\n"
            )
            note = Path(directory) / "project_context.md"
            note.write_text("Synthetic briefing text.\n", encoding="utf-8")
            terminal = self.launch("--start-at", "DEBUG_START", "--project-context", str(note), *fake_backend_options("clash"), str(target))
            # Plain names stay readable as the program's own variables.
            self.assertIn("{'k': 1}", terminal.command("context"))
            self.assertIn("mine", terminal.command("briefing"))
            outline = terminal.command("show-context")
            for label in ("location", "source", "stack", "locals", "script", "briefing"):
                self.assertIn(label, outline)
            self.assertIn("3 shown", outline)
            self.assertIn("context: builtins.dict(len=1)", terminal.command("show-context locals"))
            self.assertRegex(terminal.command("show-context source"), r"->\s+\d+\s+return context")
            self.assertIn("clash.py", terminal.command("show-context stack"))
            self.assertIn("Synthetic briefing text.", terminal.command("show-context briefing"))
            self.assertIn("Synthetic briefing text.", terminal.command("show-briefing"))
            self.assertIn("return context", terminal.command("show-context script"))
            self.assertIn("Usage: show-context", terminal.command("show-context nonsense"))
            self.assertIn("show-context SECTION", terminal.command("help show-context") + "show-context SECTION")
            self.assertIn("outline", terminal.command("help show-context"))
            # A variable named ask is shown, not run as the command; real questions still work.
            self.assertIn("[10, 20]", terminal.command("ask"))
            self.assertIn("10", terminal.command("ask[0]"))
            self.assertIn("Synthetic answer 1", terminal.command("ask Explain this"))
            terminal.send("q")
            terminal.finish()

    def test_briefing_command_reports_missing_or_truncated_briefing(self):
        terminal = self.launch("--demo", "--start-at", "DEBUG_START")
        before = selected_frame(terminal.command("show-context all"))
        self.assertIn("No briefing loaded", terminal.command("show-briefing"))
        self.assertEqual(before, selected_frame(terminal.command("show-context all")))
        terminal.send("q")
        terminal.finish()

        with tempfile.TemporaryDirectory(dir=ROOT / "tests") as directory:
            briefing = Path(directory) / "project_context.md"
            briefing.write_text("Synthetic project background.\n" * 1000, encoding="utf-8")
            terminal = self.launch("--demo", "--start-at", "DEBUG_START", "--project-context", str(briefing))
            preview = context_payload(terminal.command("show-context all"))
            attached = preview["project_context"]
            displayed = terminal.command("show-briefing")
            self.assertIn(attached["text"], displayed)
            self.assertIn(f"[Truncated: showing {len(attached['text'])} of {attached['total_characters']} characters.]", displayed)
            self.assertEqual(preview, context_payload(terminal.command("show-context all")))
            terminal.send("q")
            terminal.finish()

    def test_invalid_briefing_is_rejected_before_target_runs(self):
        with tempfile.TemporaryDirectory(dir=ROOT / "tests") as directory:
            folder = Path(directory)
            target = folder / "example.py"
            target.write_text("print('TARGET_EXECUTED')\n")
            invalid = folder / "invalid.md"
            invalid.write_bytes(b"\xff")
            for briefing in (folder / "missing.md", folder, invalid):
                with self.subTest(briefing=briefing):
                    result = subprocess.run(
                        [sys.executable, "-B", str(ROOT / "debugger.py"), "--project-context", str(briefing), str(target)],
                        capture_output=True, text=True, timeout=12,
                    )
                    self.assertEqual(result.returncode, 2, result.stderr)
                    self.assertIn("Cannot read project context", result.stderr)
                    self.assertNotIn("TARGET_EXECUTED", result.stdout)
                    self.assertNotIn("ipdb>", result.stdout)

    def test_marker_prepares_inputs_then_steps_into_call_only_once(self):
        with tempfile.TemporaryDirectory(dir=ROOT / "tests") as directory:
            target = Path(directory) / "example.py"
            source = (
                '"""This marker is only a string:\n# DEBUG_START\n"""\n'
                "def main():\n"
                "    inputs = [2, 3]\n"
                "    for attempt in range(2):\n"
                "        # DEBUG_START\n"
                "        result = combine(inputs)\n"
                "    print('RESULT', result)\n\n"
                "def combine(inputs):\n"
                "    return sum(inputs)\n\n"
                "if __name__ == '__main__':\n"
                "    main()\n"
            )
            # Resolve the comment again after a user adds lines above it.
            for prefix in ("", "# Added while inspecting the driver.\n\n"):
                with self.subTest(edited=bool(prefix)):
                    edited = prefix + source
                    target.write_text(edited)
                    terminal = self.launch("--start-at", "DEBUG_START", str(target))
                    frame = selected_frame(terminal.command("show-context all"))
                    self.assertEqual(frame["function"], "main")
                    self.assertEqual(frame["line"], edited.splitlines().index("        result = combine(inputs)") + 1)
                    self.assertIn("[2, 3]", terminal.command("p inputs"))
                    self.assertIn("\nFalse\n", terminal.command("p 'result' in locals()"))
                    terminal.command("s")
                    self.assertEqual(selected_frame(terminal.command("show-context all"))["function"], "combine")
                    self.assertIn("[2, 3]", terminal.command("p inputs"))
                    terminal.send("c")
                    # The second iteration must not hit the starting breakpoint again.
                    self.assertIn("RESULT 5", terminal.finish())
                    self.assertEqual(terminal.process.returncode, 0)

    def test_invalid_marker_is_rejected_before_target_runs(self):
        with tempfile.TemporaryDirectory(dir=ROOT / "tests") as directory:
            target = Path(directory) / "example.py"
            cases = {
                "missing": "print('TARGET_EXECUTED')\n",
                "duplicate": "print('TARGET_EXECUTED')\n# DEBUG_START\npass\n# DEBUG_START\npass\n",
                "no following statement": "print('TARGET_EXECUTED')\n# DEBUG_START\n",
            }
            for name, source in cases.items():
                with self.subTest(name=name):
                    target.write_text(source)
                    result = subprocess.run(
                        [sys.executable, "-B", str(ROOT / "debugger.py"), "--start-at", "DEBUG_START", str(target)],
                        capture_output=True, text=True, timeout=12,
                    )
                    self.assertEqual(result.returncode, 2, result.stderr)
                    self.assertNotIn("TARGET_EXECUTED", result.stdout)
                    self.assertNotIn("ipdb>", result.stdout)

    def test_launch_errors_use_coral_without_entering_the_debugger(self):
        with tempfile.TemporaryDirectory(dir=ROOT / "tests") as directory:
            target = Path(directory) / "invalid.py"
            target.write_text("def broken(:\n")
            for arguments, message, code in (
                (("--demo", "--timeout", "0"), "error: --timeout must be positive", 2),
                ((str(target),), "SyntaxError", 1),
            ):
                with self.subTest(arguments=arguments):
                    terminal = Terminal(arguments, 12)
                    self.addCleanup(terminal.close)
                    output = terminal.finish()
                    self.assertIn(message, output)
                    self.assertIn("\x1b[38;5;203m", terminal.raw_output)
                    self.assertNotIn("ipdb>", output)
                    self.assertEqual(terminal.process.returncode, code)

    def test_setup_error_before_marker_enters_post_mortem(self):
        with tempfile.TemporaryDirectory(dir=ROOT / "tests") as directory:
            target = Path(directory) / "example.py"
            briefing = Path(directory) / "project_context.md"
            briefing.write_text("Synthetic setup and its expected inputs", encoding="utf-8")
            target.write_text(
                "inputs = [2, 3]\n"
                "raise ValueError('setup failed')\n"
                "# DEBUG_START\n"
                "result = sum(inputs)\n"
            )
            terminal = self.launch("--start-at", "DEBUG_START", "--project-context", str(briefing), str(target))
            preview = context_payload(terminal.command("show-context all"))
            self.assertIn("post-mortem", preview["phase"])
            self.assertEqual(preview["entry_script"]["source"], target.read_text())
            self.assertEqual(preview["project_context"]["text"], briefing.read_text(encoding="utf-8"))
            self.assertIn("[2, 3]", terminal.command("p inputs"))
            terminal.send("q")
            terminal.finish()
            self.assertEqual(terminal.process.returncode, 1)

    def test_help_screen_scroll_and_resume(self):
        terminal = self.launch("--demo", "--start-at", "DEBUG_START")
        before = selected_frame(terminal.command("show-context all"))
        for close_key in (b"q", b"\x1b"):
            terminal.send("h")
            first = terminal.until("q / Esc")
            self.assertIn("NAVIGATION", first)
            self.assertIn("unt 42", first)
            os.write(terminal.master, b"\x1b[6~")
            last = terminal.until("q / Esc")
            self.assertIn("todo list", last)
            self.assertIn("todo remove 2", last)
            os.write(terminal.master, b"G")
            self.assertIn("h COMMAND", terminal.until("q / Esc"))
            os.write(terminal.master, close_key)
            terminal.until_prompt()
            self.assertEqual(before, selected_frame(terminal.command("show-context all")))
        self.assertIn("\x1b[?1049l", terminal.raw_output)
        self.assertIn("todo list", terminal.command("h todo"))
        self.assertIn("show-briefing", terminal.command("h show-briefing"))
        self.assertIn("Documented commands", terminal.command("help"))
        terminal.send("q")
        terminal.finish()

    def test_dumb_terminal_prints_help_inline(self):
        terminal = self.launch("--demo", environment={"TERM": "dumb"})
        output = terminal.raw_command("h")
        self.assertIn("NAVIGATION", output)
        self.assertIn("todo remove 2", output)
        self.assertNotIn("\x1b[?1049", output)
        terminal.send("q")
        terminal.finish()

    def test_todo_runs_and_colors(self):
        scratch = ROOT.parent / ".scratch"
        scratch.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=scratch) as directory:
            folder = Path(directory)
            (folder / ".walkthrough").touch()
            args = ("--walkthrough-dir", directory, "--demo", "--start-at", "DEBUG_START",
                    *fake_backend_options())
            for env, color in [({}, "38;5;117"), ({"COLORTERM": "truecolor"}, "38;2;125;211;252"),
                               ({"NO_COLOR": "1"}, None)]:
                terminal = self.launch(*args, environment=env)
                self.assertIn("No todos", terminal.command("todo list"))
                before = selected_frame(terminal.command("show-context all"))
                response = terminal.raw_command("todo use a helper? ;; c")
                self.assertIn("Synthetic answer 1", response)
                if color:
                    self.assertIn(f"\x1b[1;{color}m#1", response)
                    self.assertIn(f"\x1b[{color}mSynthetic", response)
                else:
                    self.assertNotIn("\x1b[38;", response)
                self.assertNotIn("Saved at", terminal.command(""))
                self.assertIn("use a helper? ;; c", terminal.command("todo list"))
                self.assertEqual(before, selected_frame(terminal.command("show-context all")))
                terminal.command("!todo = [42]")
                terminal.command("!todos = 43")
                self.assertIn("[42]", terminal.command("todo"))
                self.assertIn("42", terminal.command("todo[0]"))
                self.assertIn("43", terminal.command("todos"))
                self.assertIn("use a helper", terminal.command("show-todos"))
                terminal.command("todo second")
                terminal.command("!del todo, todos")
                terminal.command("todo remove 1")
                self.assertNotIn("use a helper", terminal.command("todo list"))
                terminal.command("todo clear")
                self.assertIn("second", terminal.command("todo list"))
                terminal.command("todo clear")
                terminal.command("todo clear yes")
                self.assertIn("No todos", terminal.command("todo list"))
                terminal.command("todo keep this")
                terminal.send("q")
                self.assertIn("Apply the walkthrough todos", terminal.finish())
            notes = list((folder / "todos").glob("*.md"))
            self.assertEqual(len(notes), 3)
            for note in notes:
                self.assertIn("**#1**", note.read_text())
                self.assertIn("in main", note.read_text())
                self.assertNotIn("second", note.read_text())

    def test_marked_demo_stops_after_setup(self):
        terminal = self.launch("--demo", "--start-at", "DEBUG_START")
        self.assertEqual(selected_frame(terminal.command("show-context all"))["function"], "main")
        self.assertIn("'alpha'", terminal.command("p records"))
        self.assertIn("\nFalse\n", terminal.command("p 'result' in locals()"))
        terminal.send("q")
        terminal.finish()

    def test_live_changes_questions_and_frame_navigation(self):
        terminal = self.launch("--demo", *fake_backend_options())
        target = first_statement("summarize")
        terminal.command(f"tbreak {ROOT / 'demo.py'}:{target}")
        terminal.command("c")
        terminal.command('!records.append({"name": "gamma", "value": 4})')
        terminal.command("n")
        terminal.command("n")
        self.assertIn("\n9\n", terminal.command("p subtotal"))
        before = selected_frame(terminal.command("show-context all"))
        answer = terminal.command("ask What is subtotal?")
        self.assertIn("Synthetic answer 1: subtotal=9", answer)
        self.assertIn("Synthetic answer 2: subtotal=9", terminal.command("ask What changed? ;; c"))
        after = selected_frame(terminal.command("show-context all"))
        self.assertEqual(before, after)
        self.assertIn("multiply", terminal.command("s"))
        self.assertIn("(9, 2)", terminal.command("p (value, factor)"))
        terminal.command("u")
        self.assertIn("\n9\n", terminal.command("p subtotal"))
        terminal.command("d")
        terminal.command("r")
        self.assertIn("\n18\n", terminal.command("p __return__"))
        terminal.command("n")
        terminal.command("r")
        self.assertIn("'total': 18", terminal.command("p __return__"))
        terminal.send("c")
        output = terminal.finish()
        self.assertIn("'total': 18", output)
        self.assertEqual(terminal.process.returncode, 0)

    def test_question_failure_and_clear_preserve_the_pause(self):
        terminal = self.launch("--demo", *fake_backend_options("crash"))
        before = selected_frame(terminal.command("show-context all"))
        output = terminal.raw_command("ask Explain this")
        self.assertIn("Question unavailable", output)
        self.assertIn("\x1b[38;5;203m*** Question unavailable", output)
        self.assertIn("history cleared", terminal.command("chat-clear"))
        self.assertEqual(before, selected_frame(terminal.command("show-context all")))
        terminal.send("q")
        self.assertIn("session ended", terminal.finish())

    def test_cancel_question_then_keep_debugging(self):
        terminal = self.launch("--demo", *fake_backend_options())
        terminal.send("ask slow")
        terminal.until("Asking Codex")
        terminal.until("Waiting for cancellation")
        os.write(terminal.master, b"\x03")
        output = terminal.until_prompt()
        self.assertIn("cancelled", output)
        self.assertIn("demo.py", terminal.command("show-context all"))
        self.assertIn("Synthetic answer 1", terminal.command("ask Explain this"))
        terminal.send("q")
        terminal.finish()

    def test_post_mortem_retains_exception_locals(self):
        terminal = self.launch(str(ROOT / "demo.py"), "--fail")
        output = terminal.command("c")
        self.assertIn("TypeError", output)
        self.assertIn("[2, 'invalid']", terminal.command("p values"))
        self.assertIn("post-mortem", terminal.command("show-context all"))
        terminal.send("q")
        terminal.finish()
        self.assertEqual(terminal.process.returncode, 1)

    def test_script_arguments_sibling_imports_and_main_module(self):
        with tempfile.TemporaryDirectory(dir=ROOT / "tests") as directory:
            folder = Path(directory)
            (folder / "sibling.py").write_text("VALUE = 17\n")
            (folder / "context.py").write_text("VALUE = 23\n")
            target = folder / "target.py"
            target.write_text(
                "import sys\nfrom sibling import VALUE\nfrom context import VALUE as CONTEXT_VALUE\nfrom dataclasses import dataclass\n"
                "@dataclass\nclass Item:\n    value: int\n"
                "assert sys.modules['__main__'].__dict__ is globals()\n"
                "print('RESULT', Item(VALUE).value, CONTEXT_VALUE, sys.argv[1:])\n"
            )
            terminal = self.launch(str(target), "hello", "--flag")
            terminal.send("c")
            self.assertIn("RESULT 17 23 ['hello', '--flag']", terminal.finish())
            self.assertEqual(terminal.process.returncode, 0)


class Terminal:
    def __init__(self, arguments, timeout, environment=None):
        self.timeout = timeout
        self.master, slave = pty.openpty()
        env = dict(os.environ, IPY_TEST_SIMPLE_PROMPT="1", PROMPT_TOOLKIT_NO_CPR="1", PYTHONDONTWRITEBYTECODE="1", TERM="xterm-256color", COLORTERM="")
        env.pop("NO_COLOR", None)
        env.update(environment or {})
        self.process = subprocess.Popen(
            [sys.executable, "-B", "-u", str(ROOT / "debugger.py"), *arguments],
            stdin=slave, stdout=slave, stderr=slave, env=env,
            preexec_fn=control_terminal,
        )
        os.close(slave)
        self.buffer = ""
        self.raw_output = ""

    def command(self, line):
        self.send(line)
        return self.until_prompt()

    def raw_command(self, line):
        start = len(self.raw_output)
        self.command(line)
        return self.raw_output[start:]

    def send(self, line):
        os.write(self.master, (line + "\n").encode())

    def until_prompt(self):
        return self.until("ipdb> ")

    def until(self, marker):
        deadline = time.monotonic() + self.timeout
        while marker not in self.buffer:
            if time.monotonic() >= deadline or not self.read():
                raise AssertionError("Expected " + repr(marker) + "; output:\n" + self.buffer[-6000:])
        end = self.buffer.index(marker) + len(marker)
        result, self.buffer = self.buffer[:end], self.buffer[end:]
        return result

    def read(self):
        if not select.select([self.master], [], [], 0.1)[0]:
            return self.process.poll() is None
        try:
            chunk = os.read(self.master, 65536)
        except OSError as error:
            if error.errno == errno.EIO:
                return False
            raise
        text = chunk.decode(errors="replace").replace("\r", "")
        self.raw_output += text
        self.buffer += re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", text)
        return bool(chunk)

    def finish(self):
        deadline = time.monotonic() + self.timeout
        while self.read():
            if time.monotonic() >= deadline:
                raise AssertionError("Debugger did not exit:\n" + self.buffer[-3000:])
        self.process.wait(timeout=3)
        result, self.buffer = self.buffer, ""
        return result

    def close(self):
        if self.process.poll() is None:
            self.process.kill()
        self.process.wait(timeout=3)
        os.close(self.master)


def fake_backend_options(mode="normal"):
    command = shlex.join([sys.executable, "-B", str(ROOT / "tests" / "fake_server.py"), mode])
    return ("--codex-command", command)


def source_row(output, source):
    # Match rendered source rather than command echoes or syntax escape sequences.
    for row in output.splitlines():
        plain = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", row)
        if plain.endswith(" " + source):
            return row
    raise AssertionError("Source row missing: " + repr(source) + "\n" + output)


def control_terminal():
    os.setsid()
    fcntl.ioctl(0, termios.TIOCSCTTY, 0)


def first_statement(function):
    tree = ast.parse((ROOT / "demo.py").read_text())
    node = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == function)
    return node.body[1].lineno


def selected_frame(output):
    return context_payload(output)["selected_frame"]


def context_payload(output):
    start = output.index("{\n")
    payload, _ = json.JSONDecoder().raw_decode(output[start:])
    return payload


if __name__ == "__main__":
    unittest.main()
