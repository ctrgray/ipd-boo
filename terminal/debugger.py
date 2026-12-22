"""An IPython terminal debugger with snapshot-based agent questions (Codex or Claude)."""

import argparse
import ast
import dis
import importlib.util
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
import linecache
from pathlib import Path
import re
import reprlib
import shlex
import shutil
import sys
import threading
import time
import traceback
import tokenize
import types

try:
    from IPython.terminal.debugger import TerminalPdb
    from prompt_toolkit.history import InMemoryHistory
    from prompt_toolkit.utils import get_cwidth
except ImportError as error:
    raise SystemExit("Use a Python environment with IPython installed (version 8 or newer).") from error

from claude_backend import DEFAULT_MODEL as CLAUDE_DEFAULT_MODEL, ClaudeBackend
from codex_backend import DEFAULT_MODEL, BackendError, CodexBackend
from live_inspection import LiveInspector
from presentation import LocalChanges, TerminalStyle, TerminalText
from walkthrough_todos import RunTodos, managed_folder
from walkthrough_context import project_briefing, script_context, snapshot


SHORTCUTS = "n next | s into | r return | l . location | unt LINE | ask QUESTION | todo CHANGE | h help | q quit"
HEADER = (
    ("     .-.", "", "agent"),
    ("    (o o)    ", "IPD-BOO", "pending"),
    ("    | O \\    ", "A ghost in your shell", "agent"),
    ("     \\   \\", "", "agent"),
    ("      '~~~'", "", "agent"),
)


def main(argv=None):
    """Run a script once with normal script arguments and import behavior."""
    parser = DebuggerArgumentParser(description=__doc__)
    parser.add_argument("--demo", action="store_true", help="Debug the bundled synthetic example.")
    parser.add_argument("--backend", choices=BACKENDS, default=os.environ.get("IPD_BOO_BACKEND", "auto"),
                        help="Agent that answers questions (default: auto, or $IPD_BOO_BACKEND). auto uses Codex when its CLI is "
                             "installed, otherwise Claude when the Agent SDK is installed.")
    parser.add_argument("--model", default=None,
                        help=f"Question model (defaults: {DEFAULT_MODEL} for Codex, {CLAUDE_DEFAULT_MODEL} for Claude; low reasoning effort).")
    parser.add_argument("--check-debugger-skip", action=argparse.BooleanOptionalAction, default=False,
                        help="Honor __debuggerskip__ markers in decorator/helper frames (default: off for faster imports).")
    starting_point = parser.add_mutually_exclusive_group()
    starting_point.add_argument("--start-at", metavar="MARKER", help="Run setup, then stop before the statement following a standalone # MARKER comment.")
    starting_point.add_argument("--break-at", type=int, metavar="LINE", help="Stop before an executable line in the target script, without editing it.")
    parser.add_argument("--walkthrough-dir", type=managed_folder, help="Managed scratch folder for this launch.")
    parser.add_argument("--project-context", metavar="PATH", help="Attach a UTF-8 Markdown project briefing to questions (read once at launch).")
    parser.add_argument("--timeout", type=float, default=120, help="Question timeout in seconds (default: 120).")
    parser.add_argument("--codex-command", default="codex app-server --listen stdio://", help="App-server command, split as arguments without a shell.")
    parser.add_argument("script", nargs="?", help="Python script to debug.")
    parser.add_argument("script_args", nargs=argparse.REMAINDER)
    options = parser.parse_args(argv)
    if options.demo == bool(options.script):
        parser.error("Provide a script or --demo.")
    if options.timeout <= 0:
        parser.error("--timeout must be positive.")
    script = Path(__file__).with_name("demo.py") if options.demo else Path(options.script).resolve()
    if not script.is_file():
        parser.error("Script not found: " + str(script))

    # Capture the optional briefing before any target code or backend can run.
    briefing = None
    if options.project_context is not None:
        briefing_path = Path(options.project_context).resolve()
        try:
            briefing = project_briefing(briefing_path, briefing_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError) as error:
            parser.error("Cannot read project context: " + str(error))

    # Older launchers identify their managed folder via the briefing or driver.
    folder = options.walkthrough_dir
    if folder is None:
        for candidate in ([briefing_path.parent, script.parent] if briefing else [script.parent]):
            if (candidate / ".walkthrough").is_file():
                try:
                    folder = managed_folder(candidate)
                except ValueError:
                    continue
                break
    # Read and compile before changing argv or entering the interactive debugger.
    try:
        source = script.read_bytes()
        code = compile(source, str(script), "exec")
    except (OSError, SyntaxError):
        _print_exception()
        return 1
    try:
        start_line = _marker_line(source, options.start_at, str(script)) if options.start_at else None
        if options.break_at is not None:
            if options.break_at not in _executable_lines(code):
                raise ValueError(f"Not an executable line in {script}: {options.break_at}")
            start_line = options.break_at
    except ValueError as error:
        parser.error(str(error))
    old_argv, old_path, old_main = sys.argv, list(sys.path), sys.modules["__main__"]
    sys.argv = [str(script), *options.script_args]
    sys.path.insert(0, str(script.parent))
    module = types.ModuleType("__main__")
    namespace = module.__dict__
    namespace.update({"__file__": str(script), "__package__": None, "__cached__": None})
    codex_command = shlex.split(options.codex_command)
    backend_name = resolve_backend(options.backend, codex_command)
    if backend_name == "claude":
        label, model = "Claude", options.model or CLAUDE_DEFAULT_MODEL
        backend = ClaudeBackend(model=options.model, timeout=options.timeout)
    else:
        label, model = "Codex", options.model or DEFAULT_MODEL
        backend = CodexBackend(command=codex_command, model=options.model, timeout=options.timeout)
    _print_intro(model, label, check_debugger_skip=options.check_debugger_skip)
    try:
        with _StartupLoading(script) as loading, WalkthroughPdb(
            backend=backend, backend_label=label,
            entry_script=script_context(script, source), todos=RunTodos(folder, script, Path.cwd()),
            project_context=briefing, startup_loading=loading, check_debugger_skip=options.check_debugger_skip,
        ) as debugger:
            sys.modules["__main__"] = module
            if start_line is not None:
                debugger.start_at(str(script), start_line)
            try:
                # End the status line before target output, including import-time logs.
                with redirect_stdout(_LoadingOutput(sys.stdout, loading)), redirect_stderr(_LoadingOutput(sys.stderr, loading)):
                    if options.demo:
                        from demo import main as demo_main
                        debugger.runcall(demo_main)
                    else:
                        debugger.runctx(code, namespace, namespace)
            except SystemExit as error:
                return error.code if isinstance(error.code, int) else (0 if error.code is None else 1)
            except Exception:
                loading.stop()
                _print_exception()
                debugger.reset()
                debugger.phase = "post-mortem: computation unwound; inspection only"
                debugger.interaction(None, sys.exc_info()[2])
                return 1
    finally:
        sys.argv, sys.path[:] = old_argv, old_path
        sys.modules["__main__"] = old_main
    print("Debugger session ended. The script will not restart automatically.")
    return 0


BACKENDS = ("auto", "codex", "claude")


def resolve_backend(choice, codex_command=("codex",)):
    """Turn --backend into "codex" or "claude". auto keeps Codex unless only the Claude Agent SDK is installed."""
    if choice != "auto":
        return choice
    codex_installed = bool(codex_command) and shutil.which(codex_command[0]) is not None
    claude_installed = importlib.util.find_spec("claude_agent_sdk") is not None
    return "claude" if claude_installed and not codex_installed else "codex"


def _executable_lines(code):
    """Include nested functions, but exclude the artificial module-entry line."""
    lines = {line for _, line in dis.findlinestarts(code) if line is not None and line > 0}
    for constant in code.co_consts:
        if isinstance(constant, types.CodeType):
            lines.update(_executable_lines(constant))
    return lines


HYPHENATED = {"show-todos": "todos", "chat-clear": "chat_clear", "show-context": "show_context", "show-briefing": "show_briefing"}
CONTEXT_SECTIONS = ("location", "source", "stack", "locals", "script", "briefing")


def _context_outline(payload):
    frame = payload.get("selected_frame") or {}
    script, briefing = payload.get("entry_script"), payload.get("project_context")
    locals_shown = len(payload.get("locals") or {})
    return [
        f"location   {frame.get('file', '?')}:{frame.get('line', '?')} in {frame.get('function', '?')} ({payload.get('phase', '?')})",
        f"source     {len(payload.get('source') or [])} lines around the stop",
        f"stack      {len(payload.get('stack_selected_to_outer') or [])} frames",
        f"locals     {locals_shown} shown, {payload.get('omitted_locals', 0)} omitted",
        "script     " + (f"{script['file']}, {len(script['source'])} of {script['total_characters']} characters" if script else "none"),
        "briefing   " + (f"{briefing['file']}, {len(briefing['text'])} of {briefing['total_characters']} characters" if briefing else "none"),
    ]


def _context_section(payload, section):
    frame = payload.get("selected_frame") or {}
    if section == "location":
        return [f"{frame.get('file', '?')}:{frame.get('line', '?')} in {frame.get('function', '?')} ({payload.get('phase', '?')})"]
    if section == "source":
        rows = [f"{'->' if item['line'] == frame.get('line') else '  '} {item['line']:>4}  {item['text']}" for item in payload.get("source") or []]
        return rows or ["No source lines."]
    if section == "stack":
        return [f"{index}  {item['file']}:{item['line']} in {item['function']}" for index, item in enumerate(payload.get("stack_selected_to_outer") or [])] or ["No stack."]
    if section == "locals":
        rows = [f"{name}: {item['summary']}   [{item['type']}]" for name, item in (payload.get("locals") or {}).items()]
        if payload.get("omitted_locals"):
            rows.append(f"... {payload['omitted_locals']} more not shown")
        return rows or ["No locals."]
    if section == "script":
        script = payload.get("entry_script")
        if script is None:
            return ["No entry script in this context."]
        rows = ["Entry script: " + script["file"], ""] + script["source"].splitlines()
        if script["truncated"]:
            rows.append(f"[Truncated: showing {len(script['source'])} of {script['total_characters']} characters.]")
        return rows
    return _briefing_rows(payload.get("project_context"))


def _briefing_rows(briefing):
    if briefing is None:
        return ["No briefing loaded. Launch with --project-context PATH."]
    rows = ["Briefing: " + briefing["file"], ""] + briefing["text"].splitlines()
    if briefing["truncated"]:
        rows.append(f"[Truncated: showing {len(briefing['text'])} of {briefing['total_characters']} characters.]")
    return rows


class WalkthroughPdb(TerminalPdb):
    """Keep ordinary ipdb interaction local; add explicit question commands."""

    def __init__(self, *, backend=None, backend_label="Codex", model=None, timeout=120, command=None, entry_script=None,
                 project_context=None, todos=None, startup_loading=None, check_debugger_skip=False, **kwargs):
        self.todos = todos if todos is not None else RunTodos(None, "<programmatic>", Path.cwd())
        self._confirm_clear = False
        self._startup_loading = startup_loading
        self._backend_label = backend_label
        self._codex_backend = backend if backend is not None else CodexBackend(command=command, model=model, timeout=timeout)
        self.entry_script = entry_script
        if isinstance(project_context, str):
            project_context = project_briefing("<programmatic>", project_context)
        self.project_context = dict(project_context) if project_context is not None else None
        self.phase = "paused"
        self._start_at = None
        self._line_stops = {}
        self._previous_lines = {}
        self._active_stop = None
        self._local_changes = LocalChanges()
        self._locals_pending = None
        self._stack_details = False
        self._error_notice_pending = False
        # Show four surrounding lines on either side of the current statement.
        kwargs.setdefault("context", 9)
        super().__init__(pt_session_options={"history": InMemoryHistory()}, **kwargs)
        # Avoid expensive parent-frame scans without changing other IPython sessions.
        self._predicates = {**self._predicates, "debuggerskip": check_debugger_skip}
        self._style = TerminalStyle(self.stdout)
        self._use_color = self._style.enabled
        if not self._use_color:
            self.set_colors("nocolor")

    def pt_init(self, pt_session_options=None):
        # Recent IPython versions initialize history before applying session options.
        # Keep debugger history in memory even when the home directory is read-only.
        if not hasattr(self.shell, "debugger_history"):
            return super().pt_init(pt_session_options)
        original_history = self.shell.debugger_history
        self.shell.debugger_history = InMemoryHistory()
        try:
            return super().pt_init(pt_session_options)
        finally:
            self.shell.debugger_history = original_history

    def interaction(self, *args, **kwargs):
        # Finish startup feedback before pdb prints source or accepts commands.
        self._finish_startup()
        return super().interaction(*args, **kwargs)

    def reset(self):
        # New runs and post-mortem inspection must not inherit live stop markers.
        self._line_stops.clear()
        self._previous_lines.clear()
        self._active_stop = None
        self._local_changes.clear()
        self._locals_pending = None
        return super().reset()

    def start_at(self, filename, line):
        """Skip the initial prompt and stop once at the chosen script statement."""
        error = self.set_break(filename, line, temporary=True)
        if error:
            raise ValueError(error)
        self._start_at = (self.canonic(filename), line)

    def do_ask(self, question):
        """ask QUESTION: explain this stop with a snapshot and read-only live inspection."""
        self.lastcmd = ""
        if not question.strip():
            self.error("Usage: ask QUESTION. Use show-context to preview what will be sent.")
            return
        context = snapshot(self.curframe, self.phase, entry_script=self.entry_script, project_context=self.project_context)
        self.message(self._styled(f"Asking {self._backend_label} (Ctrl-C cancels)...", "agent"))
        answer_text = TerminalText()
        try:
            for chunk in self._codex_backend.ask(question, context, inspector=LiveInspector(self.curframe)):
                self.stdout.write(self._styled(answer_text.feed(chunk), "agent"))
                self.stdout.flush()
        except KeyboardInterrupt:
            self._codex_backend.close()
            self.message(self._styled("\nQuestion cancelled. Target remains paused.", "agent"))
        except (BackendError, OSError) as error:
            self._codex_backend.close()
            self.message("")
            self.error("Question unavailable: " + _terminal_text(str(error)))
        except Exception as error:
            self._codex_backend.close()
            self.message("")
            self.error("Question unavailable (" + type(error).__name__ + "). Target remains paused.")
        finally:
            self.message("")

    def _todo_message(self, text, number=None):
        prefix = "" if number is None else self._style.paint(f"#{number} ", "todo", bold=True)
        self.message(prefix + self._styled(_terminal_text(text), "todo"))

    def do_todos(self, arg):
        """todos: list the changes recorded during this run."""
        self.lastcmd = ""
        if arg.strip():
            self.error("Usage: todos")
        elif not self.todos.items:
            self._todo_message("No todos in this run.")
        else:
            for item in self.todos.items.values():
                self._todo_message(f"{item.request} ({item.location})", item.number)
                if item.description:
                    self._todo_message("   " + item.description)

    def do_todo(self, arg):
        """todo CHANGE: save a request and ask for a summary. Also: todo remove N, todo clear."""
        self.lastcmd = ""
        request = arg.strip()
        if not request:
            self.error("Usage: todo CHANGE | todo remove N | todo clear | todos")
            return
        try:
            remove = re.fullmatch(r"remove\s+#?([0-9]+)", request)
            if remove:
                number = int(remove[1])
                self.todos.remove(number)
                self._todo_message("Removed.", number)
                return
            if request in ("clear", "clear yes"):
                if not self.todos.items:
                    self._todo_message("No todos in this run.")
                elif request == "clear yes" and self._confirm_clear:
                    self.todos.clear()
                    self._confirm_clear = False
                    self._todo_message("Cleared this run's todos.")
                else:
                    self._confirm_clear = True
                    self._todo_message("Type 'todo clear yes' next to clear this run's todos.")
                return
            item = self.todos.add(request, self.curframe, self.curframe.f_lineno)
        except (ValueError, OSError) as error:
            self.error(f"Could not update todos: {error}")
            return

        self._todo_message(f"Saved at {item.location}. Summarizing (Ctrl-C cancels)...", item.number)
        prompt = (
            "Write one short, actionable sentence describing this requested change for a developer "
            "to implement later. Use the selected frame to resolve references. Preserve intent, "
            "omit runtime values and secrets, and avoid inventing requirements or claiming edits. "
            "Return only the description in plain text.\nRequest: " + request
        )
        try:
            context = snapshot(self.curframe, self.phase, entry_script=self.entry_script,
                               project_context=self.project_context)
            chunks = self._codex_backend.ask(prompt, context, inspector=LiveInspector(self.curframe))
            description = " ".join(_terminal_text("".join(chunks)).split())
            if not description:
                raise BackendError("Empty response")
            self.todos.describe(item, description)
            self._todo_message(description)
        except KeyboardInterrupt:
            self._codex_backend.close()
            self._todo_message("Summary cancelled. Request saved.", item.number)
        except Exception as error:
            self._codex_backend.close()
            self.error(f"Request saved. Summary unavailable ({type(error).__name__}).")

    def do_context(self, arg):
        """context N: set the number of source lines shown around a stop (IPython's own command)."""
        # A variable named context is more likely what was meant than IPython's setting.
        frame = self.curframe
        if frame is not None and ("context" in frame.f_locals or "context" in frame.f_globals):
            self.default(("context " + arg).strip())
            return
        return super().do_context(arg)

    def do_show_context(self, arg):
        """show-context [SECTION]: outline what ask receives, or show one section (all = full JSON)."""
        section = arg.strip()
        payload = json.loads(snapshot(self.curframe, self.phase, entry_script=self.entry_script, project_context=self.project_context))
        if section == "all":
            self.message(json.dumps(payload, ensure_ascii=True, indent=2))
        elif section == "":
            for row in _context_outline(payload):
                self.message(_terminal_text(row))
            self.message("Use show-context SECTION to read one, or show-context all for the full JSON.")
        elif section in CONTEXT_SECTIONS:
            for row in _context_section(payload, section):
                self.message(_terminal_text(row))
        else:
            self.error("Usage: show-context [" + " | ".join(CONTEXT_SECTIONS + ("all",)) + "] (no expression is evaluated).")

    def do_show_briefing(self, arg):
        """show-briefing: show the launch-time project briefing shared with questions."""
        if arg.strip():
            self.error("Usage: show-briefing (no arguments).")
            return
        for row in _briefing_rows(self.project_context):
            self.message(self._styled(_terminal_text(row), "agent") if row else "")

    def do_chat_clear(self, arg):
        """chat-clear: forget question history without restarting the target."""
        self.lastcmd = ""
        self._codex_backend.clear()
        self.message(self._styled("Question history cleared. Target remains paused.", "agent"))

    def message(self, text):
        self._finish_startup()
        # Color the exception notice while delegating exception bookkeeping to pdb.
        if self._error_notice_pending:
            self._error_notice_pending = False
            text = self._styled(_terminal_text(text), "error")
        return super().message(text)

    def error(self, text):
        self.message(self._styled("*** " + _terminal_text(str(text)), "error"))

    def precmd(self, line):
        # Questions and todo requests are prose: preserve '?' and ';;' instead of IPython help or pdb chaining.
        if line.strip() != "todo clear yes":
            self._confirm_clear = False
        if re.match(r"(?:ask|todo|todos)\s", line.lstrip()):
            return line.lstrip()
        # cmd.Cmd command names cannot contain a hyphen; hyphenated names also cannot
        # collide with a variable in the program being debugged.
        words = line.split(None, 2)
        if words and words[0] in HYPHENATED:
            line = HYPHENATED[words[0]] + line.strip()[len(words[0]):]
        elif len(words) == 2 and words[0] == "help" and words[1] in HYPHENATED:
            line = "help " + HYPHENATED[words[1]]
        elif match := re.match(r"(ask|todos?)(?:$|[^\s\w])", line.strip()):
            name = match[1]
            frame = self.curframe
            if frame is not None and (name in frame.f_locals or name in frame.f_globals):
                if name == "ask":
                    self.message(self._styled("(ask is also a variable here, so showing it; type ask QUESTION to ask.)", "agent"))
                elif name == "todos":
                    self._todo_message("Showing the variable. Type show-todos for the checklist.")
                line = "p " + line.strip()
        return super().precmd(line)

    def print_stack_entry(self, frame_lineno, *args, **kwargs):
        self.message("\n" + self._styled(SHORTCUTS, "shortcuts"))
        result = super().print_stack_entry(frame_lineno, *args, **kwargs)
        frame, _ = frame_lineno
        if self._locals_pending is frame:
            self._locals_pending = None
            for row in self._local_changes.capture(frame, self._get_frame_locals(frame)):
                self.message(self._styled(_terminal_text(row), "locals"))
        return result

    def print_stack_trace(self, context=None):
        # Full stack requests retain function context without cluttering stops.
        self._stack_details = True
        try:
            return super().print_stack_trace(context)
        finally:
            self._stack_details = False

    def format_stack_entry(self, frame_lineno, lprefix=": "):
        # Share one source renderer across stops, stack navigation, and listings.
        frame, lineno = frame_lineno
        filename = self.canonic(frame.f_code.co_filename)
        local_values = self._get_frame_locals(frame)
        returned = reprlib.repr(local_values["__return__"]) + "\n" if "__return__" in local_values else ""
        selected = "> " if frame is self.curframe else "  "
        location = self._styled(f"{filename}:{lineno}", "filename")
        header = f"{returned}{selected}{location}\n"
        if self._stack_details:
            header += f"  Function: {frame.f_code.co_name}\n"
        count = int(self.context)
        lines = linecache.getlines(filename)
        start = max(0, min(lineno - 1 - count // 2, len(lines) - count))
        return header + "".join(
            self._source_line(frame, filename, number, line, lineno)
            for number, line in enumerate(lines[start:start + count], start + 1)
        )

    def print_list_lines(self, filename, first, last):
        # Keep IPython's list pagination and editor synchronization behavior.
        self.message("\n" + self._styled(SHORTCUTS, "shortcuts"))
        if filename == "<string>" and hasattr(self, "_exec_filename"):
            filename = self._exec_filename
        filename = self.canonic(filename)
        self.message("> " + self._styled(f"{filename}:{self.curframe.f_lineno}", "filename"))
        try:
            for number in range(first, last + 1):
                line = linecache.getline(filename, number)
                if not line:
                    break
                self.stdout.write(self._source_line(self.curframe, filename, number, line, self.curframe.f_lineno))
                self.lineno = number
        except KeyboardInterrupt:
            pass

    def user_line(self, frame):
        # Preparation runs normally; the first interactive stop is the marked statement.
        if self._start_at is not None:
            location = (self.canonic(frame.f_code.co_filename), frame.f_lineno)
            if location != self._start_at:
                self.set_continue()
                return
            self._start_at = None
        self.phase = "live line stop: statement has not executed"
        self._record_stop(frame, "line")
        return super().user_line(frame)

    def user_call(self, frame, argument_list):
        self.phase = "live call entry"
        self._record_stop(frame, "call")
        return super().user_call(frame, argument_list)

    def user_return(self, frame, return_value):
        self.phase = "live return event: inspect __return__"
        self._record_stop(frame, "return")
        try:
            return super().user_return(frame, return_value)
        finally:
            self._line_stops.pop(frame, None)
            self._previous_lines.pop(frame, None)
            self._local_changes.forget(frame)

    def user_exception(self, frame, exc_info):
        self.phase = "live exception event: may still be handled by the target"
        self._record_stop(frame, "exception")
        self._error_notice_pending = True
        try:
            return super().user_exception(frame, exc_info)
        finally:
            self._error_notice_pending = False

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        self._codex_backend.close()
        self.thread_executor.shutdown(wait=False)
        if self.todos.items:
            count = len(self.todos.items)
            self._todo_message(f"{count} todo{'s' if count != 1 else ''} recorded in {self.todos.path}")
            self._todo_message('Return to the original chat and say “Apply the walkthrough todos.”')
        self._line_stops.clear()
        self._previous_lines.clear()
        self._active_stop = None
        self._local_changes.clear()
        self._locals_pending = None

    def _source_line(self, frame, filename, number, source, selected_line):
        # State colors cover the whole row, overriding syntax-token colors.
        pending = self._active_stop in ((frame, "line"), (frame, "call")) and number == frame.f_lineno
        previous = number < selected_line or number == self._previous_lines.get(frame)
        marker = _output_marker(self.stdout, "▶") if pending else ("->" if number == selected_line else "  ")
        breaks = self.get_breaks(filename, number)
        breakpoint = ("B" if breaks[-1].enabled else "b") + str(breaks[-1].number) if breaks else ""
        prefix = f"{breakpoint:>3} {marker:>2} {number:4} "
        source = _terminal_text(source).rstrip("\n")
        if pending or previous:
            return self._styled(prefix + source, "pending" if pending else "history") + "\n"
        if self._use_color:
            highlighted, error = self.parser.format2(source, "str")
            if not error:
                source = highlighted
        return prefix + source.rstrip("\n") + ("\x1b[0m" if self._use_color else "") + "\n"

    def _styled(self, text, role):
        return self._style.paint(text, role)

    def _record_stop(self, frame, event):
        # Inspection and frame navigation do not change execution history.
        self._active_stop = (frame, event)
        self._locals_pending = frame
        if event in ("line", "return"):
            previous = self._line_stops.get(frame)
            if previous is not None:
                self._previous_lines[frame] = previous
            if event == "line":
                self._line_stops[frame] = frame.f_lineno

    def _finish_startup(self):
        if self._startup_loading is not None:
            self._startup_loading.stop()
            self._startup_loading = None


class _StartupLoading:
    """Sample source during silent startup without adding execution trace hooks."""

    def __init__(self, script):
        self.script = str(script)

    def __enter__(self):
        self.stream = sys.stdout
        self.style = TerminalStyle(self.stream)
        self.finished = threading.Event()
        self.thread = None
        self.owner = threading.get_ident()
        self._last_preview = None
        self.rows = min(5, max(1, (shutil.get_terminal_size().lines or 24) - 1))
        animate = self.style.enabled and sys.stdin.isatty()
        if animate:
            self._render(None, 0)
            self.thread = threading.Thread(target=self._preview, daemon=True)
            self.thread.start()
        else:
            print("Loading...", file=self.stream, flush=True)
        return self

    def stop(self):
        self.finished.set()
        # Restore the real streams before interactive stepping can enter the proxy.
        for name in ("stdout", "stderr"):
            stream = getattr(sys, name)
            if isinstance(stream, _LoadingOutput) and stream.loading is self:
                setattr(sys, name, stream.stream)
        thread, self.thread = self.thread, None
        if thread is not None:
            # Event.wait wakes immediately; clear the panel before other output.
            thread.join()
            self._draw([""] * self.rows)

    def __exit__(self, *exc_info):
        self.stop()

    def _preview(self):
        tick = 0
        while not self.finished.wait(0.25):
            tick += 1
            self._render(self._location(), tick)

    def _location(self):
        # Stay at the entry script's module body or main(), above helper calls.
        frame = sys._current_frames().get(self.owner)
        while frame is not None:
            filename = frame.f_code.co_filename
            if filename == self.script and frame.f_code.co_name in ("<module>", "main"):
                return filename, frame.f_lineno
            frame = frame.f_back
        return None

    def _render(self, location, tick):
        width = max(1, (shutil.get_terminal_size().columns or 80) - 1)
        status = self._row("Loading" + "." * (3 + (tick // 2) % 4), "agent", width)
        preview = (location, width)
        if preview == self._last_preview:
            # Keep the source stable during slow calls; animate only the status row.
            self.stream.write("\r\x1b[2K" + status + "\r")
            self.stream.flush()
            return
        self._last_preview = preview
        label = self.script if location is None else f"{self.script}:{location[1]}"
        if len(label) > width:
            label = "..." + label[-max(1, width - 3):]
        rows = [status, self._row(label, "filename", width)]
        if location is None:
            rows.append(self._row("Initializing debugger...", "history", width))
        else:
            filename, lineno = location
            for number in range(max(1, lineno - 1), max(1, lineno - 1) + 3):
                source = linecache.getline(filename, number).rstrip("\n")
                marker = ">" if number == lineno else " "
                rows.append(self._row(f"{marker} {number:4} |{source}", "history", width))
        self._draw((rows + [""] * self.rows)[:self.rows])

    def _row(self, text, role, width):
        # Bound display width so wrapping cannot move the panel into program output.
        text = _terminal_text(text).expandtabs(4)[:width]
        while get_cwidth(text) > width:
            text = text[:-1]
        return self.style.paint(text, role)

    def _draw(self, rows):
        # Leave the cursor at the panel's first row for updates and final clearing.
        rewind = f"\x1b[{self.rows - 1}A" if self.rows > 1 else ""
        self.stream.write("\r" + "\n".join("\x1b[2K" + row for row in rows) + rewind + "\r")
        self.stream.flush()


class _LoadingOutput:
    """Preserve script output by finishing startup feedback before its first write."""

    def __init__(self, stream, loading):
        self.stream = stream
        self.loading = loading

    def write(self, text):
        if text and not self.loading.finished.is_set():
            self.loading.stop()
        return self.stream.write(text)

    def __getattr__(self, name):
        return getattr(self.stream, name)


class DebuggerArgumentParser(argparse.ArgumentParser):
    """Color validation errors while retaining argparse's usage and exit status."""

    def error(self, message):
        self.print_usage(sys.stderr)
        text = f"{self.prog}: error: {message}\n"
        self.exit(2, TerminalStyle(sys.stderr).paint(text, "error"))


def _print_intro(model, label="Codex", *, check_debugger_skip=False):
    # Frame the identity so a new session stands out from terminal history.
    style = TerminalStyle(sys.stdout)
    lines = ["", style.paint("/" * 64, "agent"), ""]
    for ghost, caption, role in HEADER:
        lines.append(style.paint(ghost, "agent", bold=True) + style.paint(caption, role))
    lines.extend([
        "", style.paint("Step through Python. Inspect values. Ask your coding agent.", "agent"),
        "", style.paint("/" * 64, "agent"), "",
    ])

    # Keep the essentials in short groups, with space between different actions.
    command_groups = (
        (
            ("n / s / r / c", "Next / step in / return / continue"),
            ("l . / ll", "Current location / whole function"),
            ("w / u / d", "Stack / older frame / newer frame"),
        ),
        (
            ("ask QUESTION", "Ask about this stop"),
            ("todo CHANGE", "Save a change with an agent summary"),
            ("todos", "List changes for this run"),
            ("show-context", "Outline what the agent sees"),
            ("show-briefing", "Show the saved project briefing"),
            ("Ctrl-C", "Cancel a question"),
        ),
        (
            ("h COMMAND", "Command help"),
            ("q", "Quit"),
        ),
    )
    for commands in command_groups:
        for keys, explanation in commands:
            lines.append("  " + style.paint(f"{keys:<16}", "shortcuts") + explanation)
        lines.append("")
    lines.extend([
        style.paint("  Enter repeats  |  Tab completes  |  arrows recall", "history"),
        style.paint("  Teal summaries show what changed since the previous stop.", "locals"), "",
        style.paint(
            "Debugger skip checks: on; --no-check-debugger-skip restores default (off)."
            if check_debugger_skip else
            "Debugger skip checks: off (default); --check-debugger-skip enables them.", "history",
        ),
        style.paint(f"Questions: {model} | low reasoning effort | existing {label} login", "history"), "",
    ])
    _reveal_intro("\n".join(lines) + "\n", animate=style.enabled and sys.stdin.isatty())


def _reveal_intro(text, *, animate):
    # Keep color sequences intact and pace visible characters across the whole intro.
    if not animate:
        sys.stdout.write(text)
        sys.stdout.flush()
        return
    tokens = re.findall(r"\x1b\[[0-9;]*m|[\s\S]", text)
    total = sum(len(token) == 1 for token in tokens)
    chunk_size = max(1, (total + 99) // 100)
    started = time.monotonic()
    pending = []
    shown = 0
    count = 0
    for index, token in enumerate(tokens):
        pending.append(token)
        count += len(token) == 1
        if count >= chunk_size or index == len(tokens) - 1:
            shown += count
            # Absolute deadlines prevent terminal writes from extending the animation.
            time.sleep(max(0, started + 2 * shown / max(1, total) - time.monotonic()))
            sys.stdout.write("".join(pending))
            sys.stdout.flush()
            pending.clear()
            count = 0


def _print_exception():
    # Color only debugger-owned tracebacks, leaving target stdout/stderr alone.
    text = traceback.format_exc()
    sys.stderr.write(TerminalStyle(sys.stderr).paint(text, "error"))


def _output_marker(stream, marker):
    try:
        marker.encode(getattr(stream, "encoding", None) or "utf-8")
    except (UnicodeEncodeError, LookupError):
        return ">"
    return marker


def _terminal_text(text):
    # Answers are displayed as text, never interpreted as terminal control codes.
    return TerminalText().feed(text)


def _marker_line(source, marker, filename):
    """Resolve a real standalone comment to the next statement, ignoring strings."""
    matches = [
        token.start[0]
        for token in tokenize.tokenize(io.BytesIO(source).readline)
        if token.type == tokenize.COMMENT
        and token.string == "# " + marker
        and not token.line[:token.start[1]].strip()
    ]
    if len(matches) != 1:
        raise ValueError(f"Expected exactly one standalone '# {marker}' comment; found {len(matches)}.")
    statements = [
        node.lineno
        for node in ast.walk(ast.parse(source, filename=filename))
        if isinstance(node, ast.stmt) and node.lineno > matches[0]
        and not (isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant))
    ]
    if not statements:
        raise ValueError(f"No executable statement follows '# {marker}'.")
    return min(statements)


if __name__ == "__main__":
    raise SystemExit(main())
