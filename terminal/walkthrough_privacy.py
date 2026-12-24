"""Best-effort screening of debugger data. Never consult the environment or retain matches."""

import json
import re

MASK = "<redacted>"
_NAMES = r"password|passwd|secret|token|credential|api.?key|authorization|private[_-]?key|access[_-]?key"
_PRIVATE = re.compile(_NAMES, re.I)
# Deliberately require a recognizable prefix or structure. No entropy heuristics.
_FORMAT = re.compile(
    r"(?:sk-|gh[pousr]_|github_pat_|AIza|xox[baprs]-)[A-Za-z0-9_-]{16,}"
    r"|(?:AKIA|ASIA)[A-Z0-9]{16}"
    r"|eyJ[\w-]{4,}\.[\w-]+\.[\w-]+"
    r"|(?i:\bBearer[ \t]+)[A-Za-z0-9._~+/=-]{6,}"
    r"|://[^/\s:@]*:[^/\s@]+@"
)
_PEM = re.compile(r"-----BEGIN [A-Z0-9 ]{0,40}PRIVATE KEY-----.*?(?:-----END [A-Z0-9 ]{0,40}PRIVATE KEY-----|\Z)", re.S)
# Preserve the label. Withhold the rest of the line even for compound expressions.
_ASSIGN = re.compile(
    rf"""(?i)(?<!\w)([\w.-]{{0,80}}(?:{_NAMES})[\w.-]{{0,80}}['"]?\]?[ \t]*(?:=(?!=)|:)[ \t]*)[^\r\n]+"""
)


def hidden(name):
    if type(name) is tuple:
        return any(hidden(part) for part in name)
    if type(name) is bytes:
        name = name.decode("ascii", "ignore")
    return type(name) is str and (name.startswith("__") or bool(_PRIVATE.search(name)))


def scrub(text):
    """Screen before clipping. Withhold oversized fields in full."""
    if len(text) > 1_000_000:
        return "<oversized text withheld>"
    text = _PEM.sub(lambda m: MASK + "\n" * m[0].count("\n"), text)
    text = _FORMAT.sub(MASK, text)
    return _ASSIGN.sub(lambda m: m[1] + MASK, text)


def screen(value):
    """Copy JSON data only. Never serialize or introspect a live Python object here."""
    if type(value) is str:
        return scrub(value)
    if type(value) is list:
        return [screen(item) for item in value]
    if type(value) is dict:
        result = {}
        for key, item in value.items():
            # Snapshots preserve a type and a masked summary for named locals.
            # Tool results can also contain plain mappings without that wrapper.
            if hidden(key):
                if type(item) is dict and set(item) == {"type", "summary"}:
                    item = {"type": item["type"], "summary": "<redacted by variable name>"}
                else:
                    item = MASK
            result[scrub(key)] = screen(item)
        return result
    if value is None or type(value) in (int, float, bool):
        return value
    raise ValueError("Unexpected debugger data type")


class ScreeningError(Exception):
    """No unscreened fallback is allowed."""


def prompt(question, context):
    try:
        snapshot = json.dumps(screen(json.loads(context)), indent=2)
        return "CURRENT DEBUGGER SNAPSHOT:\n" + snapshot + "\nQUESTION:\n" + scrub(question)
    except Exception:
        raise ScreeningError("Privacy check failed. Question withheld.") from None


def tool_response(result):
    try:
        return json.dumps(screen(result)), "error" in result
    except Exception:
        return '{"error":"Privacy check failed. Inspection withheld."}', True
