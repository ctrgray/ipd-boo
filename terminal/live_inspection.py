"""Read paused objects and check partitions without evaluating model-written code."""

import ast
import inspect
import itertools
import json
import math
import sys

from walkthrough_context import _type_name, summarize
from walkthrough_privacy import MASK, hidden as _hidden, screen, scrub


MAX_ITEMS = 200000
FRAME = {"type": "integer", "minimum": 0, "maximum": 7, "description": "0 is the selected frame, 1 its caller, and so on."}
TOOLS = [
    {
        "type": "function",
        "name": "debugger_inspect",
        "description": "Read live paused objects. Empty path lists local names. Paths allow stored fields and indexing by literals or by names in the frame, e.g. self.controls, splits[0][1] or rows[i]. A few fixed read-only views also work: len(x); .shape, .dtype, .ndim, .size, .columns; dict .keys()/.values(); and for pandas df['col'], df[['a','b']], df.iloc[0:5], .head(n)/.tail(n). Nothing else is called, and there are no operators or expressions. Pages contain actual values, not just previews. Use debugger_partition to verify MECE across entire arrays.",
        "inputSchema": {
            "type": "object", "additionalProperties": False,
            "properties": {
                "path": {"type": "string", "description": "Object path, or empty to list locals."},
                "frame": FRAME,
                "offset": {"type": "integer", "minimum": 0},
                "limit": {"type": "integer", "minimum": 1, "maximum": 200},
            },
        },
    },
    {
        "type": "function",
        "name": "debugger_partition",
        "description": "Check ALL elements of 1D arrays/lists/sets for mutual exclusivity and collective exhaustiveness (MECE), up to 200000 elements total. Supply universe as a path to all expected IDs, OR universe_size=N for index IDs 0..N-1. Without a universe, exhaustiveness is unknown. Boolean masks are interpreted as selected positions and imply a universe of their length. Reports overlap, missing IDs, extras, and within-part duplicates. Never infer MECE from samples.",
        "inputSchema": {
            "type": "object", "additionalProperties": False,
            "properties": {
                "parts": {"type": "array", "minItems": 2, "maxItems": 32, "items": {"type": "string"}},
                "universe": {"type": "string"},
                "universe_size": {"type": "integer", "minimum": 0, "maximum": MAX_ITEMS},
                "frame": FRAME,
            },
            "required": ["parts"],
        },
    },
]


class LiveInspector:
    """Resolve each request in the same paused frame, without advancing execution."""

    def __init__(self, frame):
        self.frame = frame

    def __call__(self, tool, arguments):
        try:
            if type(arguments) is not dict:
                raise InspectionError("Arguments must be an object.")
            frame = self.frame
            for _ in range(_integer(arguments.get("frame", 0), 0, 7)):
                frame = frame.f_back
                if frame is None:
                    raise InspectionError("Caller frame is unavailable.")
            if tool == "debugger_inspect":
                if set(arguments) - {"path", "frame", "offset", "limit"}:
                    raise InspectionError("Unknown inspection argument.")
                return screen(_inspect(frame, arguments))
            if tool == "debugger_partition":
                if set(arguments) - {"parts", "universe", "universe_size", "frame"}:
                    raise InspectionError("Unknown partition argument.")
                return screen(_partition(frame, arguments))
            raise InspectionError("Unknown inspection tool.")
        except InspectionError as error:
            return {"error": str(error)}
        except (KeyError, IndexError, AttributeError):
            return {"error": "That name, field, or index is unavailable at this stop."}
        except Exception as error:
            return {"error": "Inspection unavailable (" + type(error).__name__ + ")."}


class InspectionError(ValueError):
    """The requested read is unsupported or outside the bounded inspection scope."""


class _View:
    """Retain keys for redaction until the requested page is read."""

    def __init__(self, source, kind):
        self.source, self.kind = source, kind

    def page(self, offset, limit):
        pairs = self.source.items() if self.kind == "values" else ((key, key) for key in self.source)
        for key, value in itertools.islice(pairs, offset, offset + limit):
            yield MASK if _hidden(key) else value


def _inspect(frame, arguments):
    path = arguments.get("path", "")
    offset = _integer(arguments.get("offset", 0), 0, MAX_ITEMS)
    limit = _integer(arguments.get("limit", 40), 1, 200)
    if path == "":
        names = [(name, value) for name, value in itertools.islice(frame.f_locals.items(), 128)
                 if type(name) is str and not _hidden(name)]
        return {"locals": [{"name": name, "type": _type_name(type(value))} for name, value in names],
                "omitted": len(frame.f_locals) - len(names)}
    value = _resolve(frame, path)
    if type(value) is _View:
        total = len(value.source)
        result = {"path": path, "type": value.kind, "size": total, "offset": offset,
                  "items": [{"key": i, "value": _preview(v)}
                            for i, v in enumerate(value.page(offset, limit), offset)]}
        if value.kind == "columns":
            result["column_count"] = total
        return _bounded_page(result)
    result = {"path": path, "type": _type_name(type(value))}
    numpy = sys.modules.get("numpy")
    pandas = sys.modules.get("pandas")
    if pandas is not None and type(value) in (pandas.DataFrame, pandas.Series):
        result["summary"] = f"{type(value).__name__}(shape={value.shape})"
        return _pandas_page(value, result, offset, limit)
    result["summary"] = summarize(value)[:900]
    if numpy is not None and type(value) is numpy.ndarray:
        result.update(shape=list(value.shape), dtype=str(value.dtype), size=value.size, order="C")
        if value.dtype.itemsize > 4096:
            result["note"] = "Array elements are too large to page. Metadata only."
            return result
        items = [(index, value.flat[index]) for index in range(offset, min(value.size, offset + limit))]
        total = value.size
        if value.size <= MAX_ITEMS and value.dtype.kind in "biuf" and value.size:
            finite = value[numpy.isfinite(value)]
            result["statistics"] = {
                "finite_count": finite.size, "nonfinite_count": value.size - finite.size,
                "finite_min": _preview(finite.min()) if finite.size else None,
                "finite_max": _preview(finite.max()) if finite.size else None,
                "finite_mean": _preview(finite.mean()) if finite.size else None,
            }
    elif type(value) in (list, tuple, dict, set, frozenset):
        total = len(value)
        iterator = value.items() if type(value) is dict else enumerate(value)
        items = list(itertools.islice(iterator, offset, offset + limit))
    else:
        result["value"] = _preview(value)
        return result

    result.update(size=total, offset=offset, items=[])
    for key, item in items:
        if _hidden(key):
            result["items"].append({"key": MASK, "value": MASK})
        else:
            result["items"].append({"key": _preview(key), "value": _preview(item)})
    return _bounded_page(result)


def _pandas_page(value, result, offset, limit):
    pandas, numpy = sys.modules["pandas"], sys.modules["numpy"]
    dataframe = type(value) is pandas.DataFrame
    columns = [value]
    if dataframe:
        columns = [None if _hidden(label) else value.iloc[:, position]
                   for position, label in enumerate(value.columns[:12])]
    # Avoid extension-array conversion hooks; ordinary object cells are summarized individually.
    arrays = []
    for column in columns:
        if column is None:
            arrays.append(None)
        elif isinstance(column.dtype, numpy.dtype):
            arrays.append(column.to_numpy(copy=False))
        else:
            # Pandas 3 infers its native string array for ordinary text columns.
            extension = column.array
            arrays.append(extension if type(extension) is pandas.arrays.StringArray else None)
    stop = min(len(value), offset + min(limit, 20) if dataframe else offset + limit)
    result.update(size=len(value), offset=offset, shape=list(value.shape), items=[])
    if dataframe:
        result["column_count"] = value.shape[1]
        result["columns"] = [MASK if _hidden(name) else _preview(name) for name in value.columns[:12]]
        result["omitted_columns"] = max(0, value.shape[1] - 12)
    result["omitted_values"] = any(array is None for array in arrays)
    for row in range(offset, stop):
        cells = ["<extension values omitted>" if array is None else _preview(array[row]) for array in arrays]
        if dataframe:
            cells = ["<redacted>" if _hidden(name) else cell for name, cell in zip(value.columns[:12], cells)]
        result["items"].append({"row_position": row, "values": cells if dataframe else cells[0]})
    result["note"] = "Rows are identified by position. Extension values and excess columns are omitted."
    return _bounded_page(result)


def _bounded_page(result):
    # Keep output bounded independently of model-selected paging and string lengths.
    items, result["items"] = result["items"], []
    remaining = 9800 - len(json.dumps(result))  # reserve space for paging fields
    for item in items:
        remaining -= len(json.dumps(item)) + 2
        if remaining < 0:
            break
        result["items"].append(item)
    result["returned"] = len(result["items"])
    offset, total = result["offset"], result["size"]
    if result.get("type") == "columns":
        result["omitted_columns"] = total - result["returned"]
    result["omitted_values"] = result.get("omitted_values", False) or _has_omissions(result["items"])
    result["complete"] = offset == 0 and result["returned"] == total and not result.get("omitted_columns") and not result.get("omitted_values")
    result["next_offset"] = offset + result["returned"] if offset + result["returned"] < total else None
    if result["next_offset"] is not None and (not result["returned"] or result["next_offset"] > MAX_ITEMS):
        result.update(next_offset=None, complete=False, note="Item too large or paging limit reached. Narrow the selection.")
    if len(json.dumps(result)) > 10000:
        return {"complete": False, "next_offset": None, "error": "Metadata exceeds page budget."}
    return result


def _has_omissions(value):
    if type(value) is dict:
        return value.get("complete") is False or any(_has_omissions(item) for item in value.values())
    if type(value) is list:
        return any(_has_omissions(item) for item in value)
    return type(value) is str and MASK in value


def _partition(frame, arguments):
    paths = arguments.get("parts")
    if type(paths) is not list or not 2 <= len(paths) <= 32:
        raise InspectionError("Provide between 2 and 32 part paths.")
    if len(set(paths)) != len(paths):
        raise InspectionError("Part paths must be distinct.")
    if "universe" in arguments and "universe_size" in arguments:
        raise InspectionError("Choose universe OR universe_size.")

    # Read complete supported collections; never answer a partition question from samples.
    parts, counts, duplicates, mask_lengths = [], [], [], []
    examined = 0
    for path in paths:
        values, mask_length, count = _members(_resolve(frame, path))
        examined += count
        if examined > MAX_ITEMS:
            raise InspectionError("Partition exceeds the 200000-element inspection limit; no full check was completed.")
        members = set(values)
        parts.append(members)
        counts.append(len(values))
        duplicates.append(len(values) - len(members))
        mask_lengths.append(mask_length)

    universe = None
    if "universe_size" in arguments:
        size = _integer(arguments["universe_size"], 0, MAX_ITEMS)
        universe = set(range(size))
        examined += size
    elif "universe" in arguments:
        values, mask_length, count = _members(_resolve(frame, arguments["universe"]))
        if mask_length is not None:
            raise InspectionError("An explicit universe must contain IDs, not a boolean mask; use universe_size for positions.")
        universe = set(values)
        examined += count
    if any(length is not None for length in mask_lengths):
        if any(length != mask_lengths[0] for length in mask_lengths):
            raise InspectionError("Boolean masks must all have equal lengths; do not mix masks and ID arrays.")
        if universe is None:
            universe = set(range(mask_lengths[0]))
            examined += mask_lengths[0]
    if examined > MAX_ITEMS:
        raise InspectionError("Parts and universe exceed the 200000-element inspection limit; no full check was completed.")

    # Count membership across parts; duplicates within a part are reported separately.
    seen, overlap = set(), set()
    for part in parts:
        overlap.update(seen & part)
        seen.update(part)
    missing = universe - seen if universe is not None else None
    extra = seen - universe if universe is not None else None
    exclusive = not overlap
    result = {
        "checked_all_elements": True, "parts": paths, "part_sizes": counts,
        "duplicates_within_parts": duplicates, "union_size": len(seen),
        "mutually_exclusive": exclusive, "overlap": _membership_report(overlap),
        "universe_size": len(universe) if universe is not None else None,
        "collectively_exhaustive": not missing if missing is not None else None,
        "within_universe": not extra if extra is not None else None,
        "missing": _membership_report(missing), "extra": _membership_report(extra),
        "mece": exclusive and not missing and not extra if universe is not None else None,
    }
    result["exactly_once"] = result["mece"] and not any(duplicates) if universe is not None else None
    if universe is None:
        result["note"] = "Exhaustiveness is unknown. Specify the intended universe or universe_size; do not infer it from observed IDs."
    return result


def _resolve(frame, path):
    if type(path) is not str or not path or len(path) > 500:
        raise InspectionError("Use an object path of at most 500 characters.")
    try:
        tree = ast.parse(path, mode="eval")
    except SyntaxError as error:
        raise InspectionError("Use a name with stored fields or literal indexes; Python evaluation is disabled.") from error
    if sum(1 for _ in ast.walk(tree)) > 50:
        raise InspectionError("Object path is too complex.")
    return _resolve_node(frame, tree.body)


_PLAIN_KEYS = (str, int, float, bool)
_NO_VIEW = object()


def _pandas_kind(value, *kinds):
    pandas = sys.modules.get("pandas")
    return pandas is not None and type(value) in tuple(getattr(pandas, kind) for kind in kinds)


def _is_array(value):
    numpy = sys.modules.get("numpy")
    return numpy is not None and type(value) is numpy.ndarray


def _resolve_node(frame, node):
    value = _read_node(frame, node)
    if _pandas_kind(value, "Series"):
        _check_name(value.name)
    return value


def _read_node(frame, node):
    if isinstance(node, ast.Name):
        _check_name(node.id)
        return frame.f_locals[node.id] if node.id in frame.f_locals else frame.f_globals[node.id]
    if isinstance(node, ast.Attribute):
        _check_name(node.attr)
        value = _resolve_node(frame, node.value)
        if type(value) is _View:
            raise InspectionError("View internals are unavailable.")
        view = _view(value, node.attr)
        if view is not _NO_VIEW:
            return view
        attribute = inspect.getattr_static(value, node.attr)
        if inspect.getattr_static(type(attribute), "__get__", None) is not None:
            raise InspectionError("Properties and descriptors are not evaluated. Inspect stored fields or array contents instead.")
        return attribute
    if isinstance(node, ast.Call):
        return _call(frame, node)
    if isinstance(node, ast.Subscript):
        if isinstance(node.value, ast.Attribute) and node.value.attr == "iloc":
            base = _resolve_node(frame, node.value.value)
            if not _pandas_kind(base, "DataFrame", "Series"):
                raise InspectionError("iloc is supported on pandas DataFrame and Series only.")
            position = _positional(_index(node.slice, frame))
            if _pandas_kind(base, "DataFrame"):
                # Row and scalar reads can discard column labels. Check before selecting.
                row, col = position, slice(None)
                if type(position) is tuple:
                    row = position[0]
                    if len(position) == 2:
                        col = position[1]
                if type(col) is int:
                    _check_name(base.columns[col])
                elif type(row) is int:
                    if len(base.columns[col]) > 1000:
                        raise InspectionError("Narrow the row to at most 1000 columns.")
                    for label in base.columns[col]:
                        _check_name(label)
            return base.iloc[position]
        value = _resolve_node(frame, node.value)
        key = _index(node.slice, frame)
        numpy = sys.modules.get("numpy")
        if type(value) is dict:
            if any(type(item) not in (str, int, float, bool, type(None)) for item in value):
                raise InspectionError("Dictionary lookup with custom keys is unsupported.")
            return value[key]
        if type(value) is _View and type(key) is slice:
            start, stop, step = key.indices(len(value.source))
            if step != 1 or start > MAX_ITEMS or stop - start > MAX_ITEMS:
                raise InspectionError("Use a bounded, forward slice on a dictionary or column view.")
            return list(value.page(start, max(0, stop - start)))
        if type(value) is _View and type(key) is int:
            pos = key if key >= 0 else len(value.source) + key
            if not 0 <= pos < min(len(value.source), MAX_ITEMS):
                raise IndexError
            return next(value.page(pos, 1))
        if type(value) in (list, tuple):
            if type(key) is slice and len(range(*key.indices(len(value)))) > MAX_ITEMS:
                raise InspectionError("Narrow the slice before inspecting.")
            return value[key]
        if numpy is not None and type(value) is numpy.ndarray:
            if value.dtype.itemsize > 4096:
                raise InspectionError("Array elements too large.")
            return value[_positional_array(key)]
        if _pandas_kind(value, "DataFrame"):
            return _select_columns(value, key)
        if _pandas_kind(value, "Series"):
            if type(key) in (int, slice):
                return value.iloc[_positional(key)]
            raise InspectionError("Series indexing is positional: use an integer or a slice.")
        raise InspectionError("Indexing is supported for built-in containers, NumPy arrays and pandas objects only.")
    raise InspectionError("Only names, stored attributes, literal or named indexes, and a few read-only views are allowed. Operators, assignments and other calls are disabled.")


def _positional_array(key):
    parts = key if type(key) is tuple else (key,)
    if not all(type(part) in (int, slice) for part in parts):
        raise InspectionError("Use integer or slice array indexes.")
    return key


def _view(value, name):
    """Fixed read-only views of exact NumPy and pandas types; never a user-defined attribute."""
    if _is_array(value) or _pandas_kind(value, "DataFrame", "Series"):
        if name in ("shape", "ndim", "size"):
            return getattr(value, name)
        if name == "dtype" and not _pandas_kind(value, "DataFrame"):
            return str(value.dtype)
        if name == "columns" and _pandas_kind(value, "DataFrame"):
            _plain_columns(value)
            return _View(value.columns, "columns")
    return _NO_VIEW


def _call(frame, node):
    if node.keywords or any(isinstance(arg, ast.Starred) for arg in node.args):
        raise InspectionError("Calls take positional literal arguments only.")
    func = node.func
    if isinstance(func, ast.Name) and func.id == "len" and len(node.args) == 1:
        value = _resolve_node(frame, node.args[0])
        if type(value) is _View:
            return len(value.source)
        if type(value) in (list, tuple, dict, set, frozenset, str) or (_is_array(value) and value.ndim >= 1) or _pandas_kind(value, "DataFrame", "Series"):
            return len(value)
        raise InspectionError("len() is supported for built-in containers, NumPy arrays and pandas objects only.")
    if isinstance(func, ast.Attribute) and func.attr in ("head", "tail") and len(node.args) <= 1:
        _check_name(func.attr)
        value = _resolve_node(frame, func.value)
        if not _pandas_kind(value, "DataFrame", "Series"):
            raise InspectionError("head() and tail() are supported on pandas objects only.")
        count = _index(node.args[0], frame) if node.args else 5
        if type(count) is not int or not 0 <= count <= 1000:
            raise InspectionError("head() and tail() take an integer from 0 to 1000.")
        return value.iloc[:count] if func.attr == "head" or not count else value.iloc[-count:]
    if isinstance(func, ast.Attribute) and func.attr in ("keys", "values") and not node.args:
        value = _resolve_node(frame, func.value)
        if type(value) is dict:
            return _View(value, func.attr)
        raise InspectionError("keys() and values() are supported on built-in dicts only.")
    raise InspectionError("Function calls are disabled except len(x), head(n), tail(n) and dict keys()/values().")


def _plain_columns(frame):
    if any(type(label) not in _PLAIN_KEYS for label in frame.columns):
        raise InspectionError("Column selection needs plain string or number column labels.")


def _select_columns(frame, key):
    _plain_columns(frame)
    if type(key) is slice:
        return frame.iloc[_positional(key)]
    names = key if type(key) is list else [key]
    if any(type(name) not in _PLAIN_KEYS for name in names):
        raise InspectionError("Select columns by plain string or number labels.")
    for name in names:
        _check_name(name)
    if any(name not in frame.columns for name in names):
        raise KeyError(key)
    return frame[key]


def _positional(key):
    def check(part):
        if type(part) is int:
            return part
        if type(part) is slice and all(item is None or type(item) is int for item in (part.start, part.stop, part.step)):
            return part
        raise InspectionError("Positional indexes must be integers or integer slices.")
    if type(key) is tuple and 1 <= len(key) <= 2:
        return tuple(check(part) for part in key)
    return check(key)


def _index(node, frame):
    if isinstance(node, ast.Constant) and type(node.value) in (str, int):
        if type(node.value) is str:
            _check_name(node.value)
        return node.value
    if isinstance(node, ast.Name):
        # A name from the paused frame, used only if it is a plain string or integer.
        value = _resolve_node(frame, node)
        numpy = sys.modules.get("numpy")
        if numpy is not None and type(value) in (numpy.int8, numpy.int16, numpy.int32, numpy.int64, numpy.uint8, numpy.uint16, numpy.uint32, numpy.uint64):
            value = int(value)
        if type(value) is str:
            _check_name(value)
            return value
        if type(value) is int:
            return value
        raise InspectionError("An index name must hold a plain string or integer.")
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub) and isinstance(node.operand, ast.Constant) and type(node.operand.value) is int:
        return -node.operand.value
    if isinstance(node, ast.Slice):
        return slice(*(_index(part, frame) if part is not None else None for part in (node.lower, node.upper, node.step)))
    if isinstance(node, ast.Tuple):
        return tuple(_index(part, frame) for part in node.elts)
    if isinstance(node, ast.List) and len(node.elts) <= 50:
        return [_index(part, frame) for part in node.elts]
    raise InspectionError("Indexes must be literal strings, integers or slices, or names holding them.")


def _members(value):
    numpy = sys.modules.get("numpy")
    if numpy is not None and type(value) is numpy.ndarray:
        if value.ndim != 1 or value.dtype.kind not in "biufU" or value.dtype.itemsize > 1024:
            raise InspectionError("Use one-dimensional numeric/string arrays or boolean masks; object arrays are unsupported.")
        count = value.size
        if count > MAX_ITEMS:
            raise InspectionError("Array exceeds the 200000-element inspection limit.")
        values = value.tolist()
    elif type(value) is _View:
        count = len(value.source)
        if count > MAX_ITEMS or any(_hidden(k) for k in value.source):
            raise InspectionError("Oversized or protected view. No full check was completed.")
        values = list(value.page(0, count))
    elif type(value) in (list, tuple, set, frozenset):
        count = len(value)
        if count > MAX_ITEMS:
            raise InspectionError("Collection exceeds the 200000-element inspection limit.")
        values = list(value)
    else:
        raise InspectionError("Parts must be arrays, lists, tuples, or sets.")
    # A sequence of booleans denotes positions, not the two IDs True and False.
    if values and all(type(item) is bool for item in values):
        if type(value) in (set, frozenset):
            raise InspectionError("Boolean masks require an ordered sequence.")
        return [index for index, selected in enumerate(values) if selected], count, count
    if numpy is not None and type(value) is numpy.ndarray and value.dtype.kind == "b":
        return [], count, count
    for item in values:
        if type(item) is str and item == MASK:
            raise InspectionError("Masked values cannot establish membership.")
        if type(item) not in (str, int, float):
            raise InspectionError("Membership IDs must be built-in strings, integers, or finite floats.")
        if (type(item) is float and not math.isfinite(item)) or (type(item) is str and len(item) > 256) or (type(item) is int and item.bit_length() > 256):
            raise InspectionError("Membership IDs must be finite and reasonably sized; no full check was completed.")
    return values, None, count


def _preview(value):
    numpy = sys.modules.get("numpy")
    if numpy is not None and type(value) in (numpy.bool_, numpy.int8, numpy.int16, numpy.int32, numpy.int64, numpy.uint8, numpy.uint16, numpy.uint32, numpy.uint64, numpy.float16, numpy.float32, numpy.float64, numpy.str_):
        value = value.item()
    if value is None or type(value) is bool:
        return value
    if type(value) is int and value.bit_length() < 256:
        return value
    if type(value) is float and math.isfinite(value):
        return value
    if type(value) is str and len(value) <= 256:
        return scrub(value)
    return {"type": _type_name(type(value)), "summary": summarize(value)[:500], "complete": False}


def _membership_report(values):
    return None if values is None else {"count": len(values), "sample": list(itertools.islice(values, 8))}


def _check_name(name):
    if _hidden(name):
        raise InspectionError("Private internals and credential-like names are not shared.")


def _integer(value, minimum, maximum):
    if type(value) is not int or not minimum <= value <= maximum:
        raise InspectionError(f"Expected an integer between {minimum} and {maximum}.")
    return value
