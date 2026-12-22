"""Terminal styles and bounded local-variable changes, independent of tracing."""

from contextlib import contextmanager
import os

from walkthrough_context import _named_summary


PALETTE = {
    "history": ("6B7280", 244, "2"),
    "pending": ("FBBF24", 214, "1"),
    "todo": ("7DD3FC", 117, ""),
    "agent": ("A78BFA", 141, ""),
    "locals": ("5EEAD4", 80, ""),
    "error": ("F87171", 203, ""),
}
BASIC_STYLES = {"filename": "32", "shortcuts": "34"}


@contextmanager
def temporary_screen(stdin, stdout, *, inline=False):
    """Restore input and cursor, erasing just the prompt line in inline mode."""
    if (os.name != "posix" or os.environ.get("TERM") == "dumb"
            or not stdin.isatty() or not stdout.isatty()):
        yield None
        return

    from prompt_toolkit.input.vt100 import Vt100Input
    keyboard = Vt100Input(stdin)
    try:
        with keyboard.raw_mode():
            if not inline:
                stdout.write("\x1b[?1049h\x1b[H\x1b[2J")
            stdout.write("\x1b[?25l")
            stdout.flush()
            yield keyboard
    finally:
        if "NO_COLOR" not in os.environ:
            stdout.write("\x1b[0m")
        stdout.write("\r\x1b[2K" if inline else "\x1b[?1049l")
        stdout.write("\x1b[?25h")
        stdout.flush()
        keyboard.close()


class TerminalStyle:
    """Use the requested palette only on color-capable output streams."""

    def __init__(self, stream):
        self.enabled = bool(getattr(stream, "isatty", lambda: False)()) and "NO_COLOR" not in os.environ and os.environ.get("TERM") != "dumb"
        self.truecolor = os.environ.get("COLORTERM", "").lower() in ("truecolor", "24bit") or "direct" in os.environ.get("TERM", "").lower()

    def paint(self, text, role, *, bold=False):
        if not self.enabled or not text:
            return text
        if role in BASIC_STYLES:
            style = BASIC_STYLES[role]
        else:
            color, index, weight = PALETTE[role]
            if self.truecolor:
                red, green, blue = (int(color[offset:offset + 2], 16) for offset in (0, 2, 4))
                style = f"38;2;{red};{green};{blue}"
            else:
                style = f"38;5;{index}"
            if weight:
                style = weight + ";" + style
        if bold and not style.startswith("1;"):
            style = "1;" + style
        return f"\x1b[{style}m{text}\x1b[0m"


class LocalChanges:
    """Remember summaries, not live objects or copies of large containers."""

    def __init__(self):
        self._baselines = {}

    def capture(self, frame, values):
        current = {
            name: _local_preview(name, value)
            for name, value in values.items()
            if type(name) is str and not name.startswith("__")
        }
        previous = self._baselines.get(frame)
        self._baselines[frame] = current
        if previous is None:
            return []

        # Compare only built-in fingerprints; target equality is never invoked.
        rows = []
        for name in sorted(current.keys() | previous.keys()):
            if name not in previous:
                rows.append(f"Added: {name} = {_short_preview(current[name][1])}")
            elif name not in current:
                rows.append(f"Deleted: {name} (was {_short_preview(previous[name][1])})")
            elif current[name] != previous[name]:
                rows.append(f"Changed: {name} = {_short_preview(current[name][1])} (was {_short_preview(previous[name][1])})")
        if len(rows) > 6:
            return rows[:6] + [f"... {len(rows) - 6} more variable changes"]
        return rows

    def forget(self, frame):
        self._baselines.pop(frame, None)

    def clear(self):
        self._baselines.clear()


class TerminalText:
    """Remove terminal controls even when an escape sequence spans chunks."""

    def __init__(self):
        self._state = "text"

    def feed(self, text):
        output = []
        for char in text:
            if self._state == "text":
                if char == "\x1b":
                    self._state = "escape"
                elif char == "\x9b":
                    self._state = "csi"
                elif char in ("\x90", "\x9d", "\x9e", "\x9f"):
                    self._state = "string"
                elif char in "\n\t" or (ord(char) >= 32 and not 127 <= ord(char) <= 159):
                    output.append(char)
            elif self._state == "escape":
                if char == "[":
                    self._state = "csi"
                elif char in "]P^_":
                    self._state = "string"
                elif not " " <= char <= "/":
                    self._state = "text"
            elif self._state == "csi":
                if "@" <= char <= "~":
                    self._state = "text"
            elif self._state == "string":
                if char in ("\x07", "\x9c"):
                    self._state = "text"
                elif char == "\x1b":
                    self._state = "string-escape"
            elif self._state == "string-escape":
                if char == "\\":
                    self._state = "text"
                elif char != "\x1b":
                    self._state = "string"
        return "".join(output)


def _local_preview(name, value):
    summary = _named_summary(name, value)
    kind = type(value)
    primitive = value is None or any(kind is candidate for candidate in (bool, int, float, complex, str, bytes))
    truncated = ((kind is str or kind is bytes) and len(value) > 180) or (kind is int and value.bit_length() >= 256)
    identity = None if primitive and not truncated and summary != "<redacted by variable name>" else id(value)
    return (id(kind), summary, identity)


def _short_preview(summary):
    return summary if len(summary) <= 120 else summary[:117] + "..."
