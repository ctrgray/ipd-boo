"""Keep walkthrough working files inside this skill, retaining only the newest three."""

import argparse
import os
from pathlib import Path
import shlex
import shutil
import tempfile


SCRATCH_ROOT = Path(__file__).resolve().parents[1] / ".scratch"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    new = commands.add_parser("new", help="Create a local walkthrough folder and delete older walkthroughs beyond three.")
    new.add_argument("name", nargs="?", default="walkthrough", help="Prefix for the unique folder name.")
    prepare = commands.add_parser("prepare", help="Write run.sh and retain the three most recent local walkthroughs.")
    prepare.add_argument("driver", type=Path)
    prepare.add_argument("--project-dir", type=Path, required=True)
    prepare.add_argument("--python", default="python", help="Override only when the user requests another executable.")
    prepare.add_argument(
        "--existing", action="store_true", help="Run the original file without copying or editing it; stop at entry by default."
    )
    prepare.add_argument("--output-dir", type=Path, help="Local walkthrough folder; with --existing, created automatically if omitted.")
    prepare.add_argument("--break-at", type=int, metavar="LINE", help="With --existing, stop at this line instead of entry.")
    prepare.add_argument(
        "--script-arg", action="append", default=[], help="Argument for the target; repeat as needed, using --script-arg=--flag for flags."
    )
    prepare.add_argument(
        "--backend", choices=("auto", "codex", "claude", "detect"), default="detect",
        help="Agent that answers ask. detect (default) uses the agent running this command, found from its environment; "
             "pass your own name explicitly when you know it. auto leaves the choice to the debugger.",
    )
    prepare.add_argument("--debugger-args", nargs=argparse.REMAINDER, default=[])
    commands.add_parser("prune", help="Delete older local walkthroughs, keeping the three most recent.")
    options = parser.parse_args(argv)
    try:
        if options.command == "new":
            print(new_walkthrough(options.name))
        elif options.command == "prepare":
            print(
                write_launcher(
                    options.driver,
                    options.project_dir,
                    options.python,
                    options.debugger_args,
                    output_dir=options.output_dir,
                    existing=options.existing,
                    break_at=options.break_at,
                    script_args=options.script_arg,
                    backend=detect_caller() if options.backend == "detect" else options.backend,
                )
            )
        else:
            for folder in prune_walkthroughs():
                print(f"Deleted {folder}")
    except (OSError, ValueError) as error:
        parser.error(str(error))


def detect_caller(environ=None):
    """Name the coding agent running this command ("claude" or "codex"), or "auto" when it cannot be told.

    Claude Code sets CLAUDECODE=1 in its shell tool. Codex's markers are looked up by name and are less certain,
    so agents should pass --backend explicitly when they know which they are.
    """
    environ = os.environ if environ is None else environ
    if environ.get("CLAUDECODE") == "1":
        return "claude"
    if any(name in environ for name in ("CODEX_SANDBOX", "CODEX_SANDBOX_NETWORK_DISABLED", "CODEX_THREAD_ID", "CODEX_SESSION_ID")):
        return "codex"
    return "auto"


def new_walkthrough(name="walkthrough"):
    """Allocate a managed folder before writing a driver or briefing."""
    if not name or name.startswith(".") or Path(name).name != name:
        raise ValueError("Use a simple, non-hidden walkthrough name, without directory separators.")
    folder = Path(tempfile.mkdtemp(prefix=f"{name}-", dir=_scratch_root()))
    (folder / ".walkthrough").touch()
    prune_walkthroughs(current=folder)
    return folder


def write_launcher(
    driver, project_dir, python="python", debugger_args=(), *, output_dir=None, existing=False, break_at=None, script_args=(),
    backend="auto",
):
    """Write a local launcher without copying or executing an existing target."""
    driver = Path(driver).resolve()
    project_dir = Path(project_dir).resolve()
    if not driver.is_file() or not project_dir.is_dir():
        raise ValueError("The driver must exist and the project directory must be a directory.")
    if output_dir is not None and not existing:
        raise ValueError("Use --output-dir only with --existing.")
    if break_at is not None and (not existing or break_at < 1):
        raise ValueError("A line breakpoint requires an existing file and a positive line number.")

    # Confine working files and automatic cleanup to the skill's local scratch.
    root = _scratch_root()
    if existing and root in driver.parents:
        raise ValueError("Existing targets must live outside managed scratch; use generated-demo mode for scratch drivers.")
    folder = Path(output_dir).absolute() if output_dir is not None else (new_walkthrough(driver.stem) if existing else driver.parent)
    if folder.is_symlink() or folder.resolve().parent != root:
        raise ValueError("Store walkthroughs in a direct child of this skill's scratch folder; use the new command first.")
    folder = folder.resolve()
    if existing and (folder == driver.parent or folder in driver.parents):
        raise ValueError("Keep the original target outside its walkthrough folder.")
    folder.mkdir(parents=True, exist_ok=True)

    # Resolve tool and generated artifacts relative to the launcher so the skill can move.
    command = [shlex.quote(str(python)), "-B", '"$WALKTHROUGH_DIR"/../../terminal/debugger.py']
    command.extend(shlex.quote(str(arg)) for arg in debugger_args)
    if backend not in ("auto", "codex", "claude"):
        raise ValueError("Backend must be auto, codex or claude.")
    if backend != "auto":
        command.extend(["--backend", backend])
    if not existing:
        command.extend(["--start-at", "DEBUG_START"])
    elif break_at is not None:
        command.extend(["--break-at", str(break_at)])
    command.extend(["--walkthrough-dir", '"$WALKTHROUGH_DIR"'])
    if (folder / "project_context.md").is_file():
        command.extend(["--project-context", '"$WALKTHROUGH_DIR"/project_context.md'])
    # Forward launch-time debugger options before the target and its stored arguments.
    command.append('"$@"')
    command.append(shlex.quote(str(driver)) if existing else '"$WALKTHROUGH_DIR"/' + shlex.quote(driver.name))
    command.extend(shlex.quote(str(arg)) for arg in script_args)
    text = (
        "#!/usr/bin/env bash\nset -e\n"
        'WALKTHROUGH_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"\n'
        f"cd -- {shlex.quote(str(project_dir))}\n"
        f"exec {' '.join(command)}\n"
    )
    launcher = folder / "run.sh"
    launcher.write_text(text, encoding="utf-8")
    launcher.chmod(launcher.stat().st_mode | 0o111)
    (folder / ".walkthrough").touch()
    prune_walkthroughs(current=folder)
    return launcher


def prune_walkthroughs(*, current=None):
    """Delete older managed folders; never traverse symlinks or clean arbitrary project paths."""
    root = _scratch_root()
    examples = [entry for entry in root.iterdir() if not entry.is_symlink() and entry.is_dir() and (entry / ".walkthrough").is_file()]
    # Keep the walkthrough being prepared even when an older folder has a future timestamp.
    examples.sort(key=lambda entry: (entry == current, _last_updated(entry), entry.name), reverse=True)
    deleted = examples[3:]
    for folder in deleted:
        shutil.rmtree(folder)
    return deleted


def _scratch_root():
    if SCRATCH_ROOT.is_symlink():
        raise ValueError("The skill's scratch folder must not be a symlink.")
    SCRATCH_ROOT.mkdir(parents=True, exist_ok=True)
    return SCRATCH_ROOT.resolve()


def _last_updated(folder):
    files = [folder / ".walkthrough", folder / "run.sh", folder / "project_context.md", *folder.glob("*.py")]
    return max(path.stat().st_mtime_ns for path in files if path.is_file())


if __name__ == "__main__":
    main()
