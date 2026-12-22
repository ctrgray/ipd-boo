"""One Markdown checklist per debugger invocation, created on the first note."""

from dataclasses import dataclass, replace
from datetime import datetime, timezone
import linecache
from pathlib import Path
import subprocess
import sys
import tempfile
from uuid import uuid4


SCRATCH = Path(__file__).resolve().parents[1] / ".scratch"


def managed_folder(folder):
    folder = Path(folder).absolute()
    marker = folder / ".walkthrough"
    if (SCRATCH.is_symlink() or folder.is_symlink() or folder.resolve().parent != SCRATCH.resolve()
            or marker.is_symlink() or not marker.is_file()):
        raise ValueError("Expected a managed ipd-boo walkthrough in .scratch.")
    return folder.resolve()


@dataclass(frozen=True)
class Todo:
    number: int
    request: str
    filename: str
    function: str
    line: int
    statement: str
    timestamp: str
    description: str = ""

    @property
    def location(self):
        return f"{self.filename}:{self.line} in {self.function}"

    def markdown(self):
        rows = [f"- [ ] **#{self.number}** · {self.timestamp}",
                f"  - Request: {self.request}",
                f"  - Location: {self.location}",
                f"  - Statement: {self.statement}"]
        if self.description:
            rows.append(f"  - Agent summary: {self.description}")
        return "\n".join(rows)


class RunTodos:
    def __init__(self, folder, script, project):
        self.folder = folder
        self.script = script
        self.project = project
        self.items = {}
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
        self.filename = f"{stamp}-{uuid4().hex[:8]}.md"

    @property
    def path(self):
        return self.folder / "todos" / self.filename

    def add(self, request, frame, line):
        if self.folder is None:
            # Bare debugger invocations have no launcher. Allocate only on first use.
            helper = SCRATCH.parent / "scripts" / "walkthroughs.py"
            result = subprocess.run([sys.executable, "-B", str(helper), "new", "direct"],
                                    capture_output=True, text=True)
            if result.returncode:
                raise OSError(result.stderr.strip() or "Cannot allocate walkthrough")
            self.folder = managed_folder(result.stdout.strip())
        filename = frame.f_code.co_filename
        statement = linecache.getline(filename, line).strip()
        item = Todo(len(self.items) + 1, request, filename, frame.f_code.co_name, line,
                    statement, datetime.now(timezone.utc).isoformat(timespec="seconds"))
        self._save({**self.items, item.number: item})
        return item

    def describe(self, item, description):
        self._save({**self.items, item.number: replace(item, description=description)})

    def remove(self, number):
        if number not in self.items:
            raise ValueError(f"No todo #{number} in this run.")
        remaining = (item for key, item in self.items.items() if key != number)
        self._save({i: replace(item, number=i) for i, item in enumerate(remaining, start=1)})

    def clear(self):
        self._save({})

    def _save(self, items):
        # Never recreate an expired walkthrough or follow a redirected todos folder.
        managed_folder(self.folder)
        directory = self.path.parent
        directory.mkdir(mode=0o700, exist_ok=True)
        if directory.is_symlink():
            raise ValueError("The todos directory must not be a symlink.")
        header = f"# Walkthrough todos\n\nProject: {self.project}\n\nEntry script: {self.script}\n\n"
        text = header + "\n\n".join(item.markdown() for item in items.values()) + "\n"
        with tempfile.NamedTemporaryFile(dir=directory, mode="w", encoding="utf-8", delete=False) as out:
            temporary = Path(out.name)
            try:
                out.write(text)
                out.close()
                temporary.replace(self.path)
            finally:
                temporary.unlink(missing_ok=True)
        self.items = items
