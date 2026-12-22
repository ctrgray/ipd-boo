"""Debugger command reference, shown on a temporary terminal screen."""

import select
import shutil
import textwrap

from prompt_toolkit.keys import Keys

from presentation import temporary_screen


SECTIONS = (
    ("Navigation", "pending", (
        ("n", "Next executable line, stepping over calls"),
        ("s", "Step into a call"),
        ("r", "Run until this function returns"),
        ("c", "Continue to a breakpoint or the end"),
        ("unt 42", "Run to line 42 or later in this frame, or its return"),
    )),
    ("Source", "filename", (
        ("l .", "Show the current location"),
        ("ll", "List the entire function"),
        ("l 20,40", "List lines 20 through 40"),
        ("context 15", "Show 15 lines of source at each stop"),
    )),
    ("Stack", "locals", (
        ("w", "Show the call stack"),
        ("u", "Select the caller"),
        ("d", "Select the next frame toward the current stop"),
    )),
    ("Inspection", "locals", (
        ("data.shape", "Evaluate a Python expression in the selected frame"),
        ("p x", "Print a value, even if its name is a command"),
        ("pp x", "Pretty-print a value"),
        ("args", "Show this function's arguments"),
    )),
    ("Breakpoints", "pending", (
        ("b 42", "Set a breakpoint on line 42"),
        ("b", "List breakpoints with their numbers"),
        ("cl 1", "Delete breakpoint 1"),
        ("disable 1", "Disable breakpoint 1"),
        ("enable 1", "Enable breakpoint 1"),
    )),
    ("Agent", "agent", (
        ("ask QUESTION", "Ask about this stop using live inspection"),
        ("show-context", "Preview the snapshot the agent receives"),
        ("show-briefing", "Read the project briefing"),
        ("chat-clear", "Clear the agent conversation"),
        ("Ctrl-C", "Cancel a question or todo summary"),
    )),
    ("Todos", "todo", (
        ("todo CHANGE", "Save a change here and request an agent summary"),
        ("todo list", "List this run's changes"),
        ("todo remove 2", "Delete item 2 and renumber the rest"),
        ("todo clear", "Clear this run after confirmation"),
    )),
    ("General", "agent", (
        ("Enter", "Repeat the previous repeatable command"),
        ("Tab", "Complete a name or command"),
        ("Up / Down", "Recall previous commands at the prompt"),
        ("h COMMAND", "Explain one command, e.g. h unt"),
        ("help", "Show the full ipdb command index"),
        ("q", "Quit the debugger at the prompt"),
    )),
)


def reference_lines(style, width):
    lines = []
    for heading, role, commands in SECTIONS:
        if lines:
            lines.append("")
        lines.append(style.paint(heading.upper(), role, bold=True))
        for key, description in commands:
            indent = 18 if width >= 44 else 4
            label = style.paint("  " + key, role)
            parts = textwrap.wrap(description, max(1, width - indent))
            if indent == 18:
                lines.append(label + " " * (indent - len(key) - 2) + parts.pop(0))
            else:
                lines.append(label)
            lines.extend(" " * indent + part for part in parts)
    return lines


def show_reference(stdin, stdout, style):
    """Use the alternate screen on interactive POSIX terminals and plain text elsewhere."""
    with temporary_screen(stdin, stdout) as keyboard:
        if keyboard is None:
            print("\n".join(reference_lines(style, 80)), file=stdout)
        else:
            _browse(keyboard, stdout, style)


def _browse(keyboard, stdout, style):
    top = 0
    previous = None
    while True:
        width, height = shutil.get_terminal_size()
        page = max(1, height - 2)
        if previous != (top, width, height):
            lines = reference_lines(style, width - 1)
            top = min(max(top, 0), max(0, len(lines) - page))
            previous = top, width, height
            title = f"IPD-BOO   Command cheat sheet   {top + 1}-{min(top + page, len(lines))}/{len(lines)}"
            footer = "q / Esc  Close    Up / Down  Scroll    PgUp / PgDn  Page    Home / End"
            rows = [style.paint(title[:width-1], "agent", bold=True), *lines[top:top + page]]
            rows.append(style.paint(footer[:width-1], "pending"))
            stdout.write("\x1b[H\x1b[2J" + "\r\n".join(rows))
            stdout.flush()

        if not select.select([keyboard], [], [], 0.2)[0]:
            continue
        keys = keyboard.read_keys()
        if keyboard.closed:
            return
        if not keys and not select.select([keyboard], [], [], 0.08)[0]:
            keys = keyboard.flush_keys()
        for press in keys:
            key = press.key
            if key in ("q", Keys.Escape, Keys.ControlC, Keys.ControlD):
                return
            if key in (Keys.Down, "j", Keys.ControlM):
                top += 1
            elif key in (Keys.Up, "k"):
                top -= 1
            elif key in (Keys.PageDown, " "):
                top += page
            elif key in (Keys.PageUp, "b"):
                top -= page
            elif key in (Keys.Home, "g"):
                top = 0
            elif key in (Keys.End, "G"):
                top = len(lines)
