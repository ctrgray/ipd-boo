# ipd-boo

A local IPython debugger with explicit `ask` and `todo` commands. All its source, tests,
and examples are contained in this skill folder. It uses the IPython debugger
engine behind ipdb and either the installed `codex` executable (your existing
Codex login) or the Claude Agent SDK (your existing Claude login). It does not
install ChatDBG, copy credentials, or require an API key.

See [installation and first run](../README.md#quick-start) for dependencies and skill registration.

## Launch

Invoke the skill alongside your scenario, for example:

> Use $ipd-boo to test how this function handles two overlapping groups.

Choose the walkthrough you want:

- `$ipd-boo give me a demo` prepares the bundled tutorial below, with a briefing the agent writes.
- `$ipd-boo walk through path/to/job.py from the start`
- `$ipd-boo run path/to/job.py and stop before build_associations(...)`
- `$ipd-boo demo this function with two overlapping groups`

Existing files run directly, without copying or editing them. For a specific
point, the assistant resolves your description to an executable line number.
Generated demos use a small scratch `.py` driver with synthetic inputs.
Existing-file walkthroughs and generated demos get a short `project_context.md` briefing and executable `run.sh` in a
local scratch directory inside the skill. The assistant returns clickable links to the
target, briefing, and launcher, plus a single command to launch `run.sh`.
You can inspect or edit the files first. For example, from the project root:

```bash
./.claude/skills/ipd-boo/.scratch/brand-lift-abc/run.sh
```

Use the provided absolute path to `run.sh` from another working directory. The
script changes to the required project directory and invokes your active `python`
with the debugger options and file paths already filled in.
Generated drivers and briefings are located relative to `run.sh`; existing
targets keep their original absolute paths. The debugger path is also relative,
so moving the entire skill folder preserves its internal paths. The original
project directory and target files must still exist.

### Bundled tutorial

Ask the agent for a tutorial (`/ipd-boo give me a tutorial`). It treats `terminal/demo.py` like any existing file: it writes a project briefing, prepares a launcher in `.scratch/`, and gives you a `run.sh` to paste into a terminal with IPython 8 or newer. The debugger pauses before the synthetic demo adds two values and doubles their subtotal.

1. Type `records` to inspect the inputs.
2. Type `s` to step into `summarize`, or `n` to run the call and then type `result`. The subtotal is 5 and the scaled total is 10.
3. Type `show-briefing` to read the briefing the agent wrote, the same kind of `project_context.md` a real walkthrough gets.
4. Optionally try `ask How is the total calculated?` to share the demo source and briefing with the agent.
5. Type `q` to quit.

To skip the agent, `python terminal/debugger.py --demo --start-at DEBUG_START` runs the same example with no briefing.

### Retained walkthroughs

Everything ipd-boo generates lives under `ipd-boo/.scratch/`, alongside
`scripts/` and `terminal/`. The skill's own `.gitignore` excludes runtime files,
including project-specific code and briefings. Include the skill's `.gitignore` when copying it into another repository.
Exclude `.scratch/` itself from the copy, since Git ignore rules only affect Git.

Retention keeps **three complete walkthrough directories**, each containing its
launcher, briefing, optional driver and any per-run checklists. Counting individual files
would split those working sets. Each new or prepared walkthrough automatically
**deletes** older managed directories; there is no hidden archive and no pin
exception. Even unfinished directories allocated by the helper count toward the
limit. Preparation and edits to drivers or briefings count as recent work, and
the walkthrough being prepared is always kept.

This bounds the number of walkthroughs, not their byte size. Keep demo inputs
small and in memory; avoid writing large datasets or unbounded logs to scratch.
Save anything worth keeping outside managed scratch before creating more
walkthroughs. Finish using older sessions before they are evicted, since their
source, briefing and todo files may disappear. Original project source is never
deleted by retention. Programs being debugged still run in their expected project
directory and can perform their normal reads and writes. Installed Python,
IPython, and Codex retain their own environments, configuration, and account state.

Allocate a unique local folder before writing a driver or briefing:

```bash
python .claude/skills/ipd-boo/scripts/walkthroughs.py new brand-lift
```

Use the printed path for the working files. The helper recreates scratch if it
was removed and marks managed directories with `.walkthrough`. Cleanup ignores
unmarked folders and symlinks. The assistant then uses the same
[preparation helper](../scripts/walkthroughs.py) to write `run.sh` without executing
the target. Existing-file mode can allocate its own folder when `--output-dir`
is omitted. To apply retention manually:

```bash
python .claude/skills/ipd-boo/scripts/walkthroughs.py prune
```

### Manual debugger launch

Default to `python` from your active environment, with IPython 8 or newer installed.
Generated launch commands use the literal `python` unless you explicitly request
another executable.
Replace `/path/to/` with this folder's location.
Run from the working directory expected by the target script.

```bash
python -B /path/to/ipd-boo/terminal/debugger.py --demo
python -B /path/to/ipd-boo/terminal/debugger.py --start-at DEBUG_START /path/to/temporary/example.py
python -B /path/to/ipd-boo/terminal/debugger.py --start-at DEBUG_START --project-context /path/to/temporary/project_context.md /path/to/temporary/example.py
python -B /path/to/ipd-boo/terminal/debugger.py your_script.py argument --flag
python -B /path/to/ipd-boo/terminal/debugger.py --break-at 120 your_script.py argument --flag
python -B /path/to/ipd-boo/terminal/debugger.py --model MODEL your_script.py
python -B /path/to/ipd-boo/terminal/debugger.py --check-debugger-skip your_script.py
```

Debugger skip checks are **off by default** for faster imports. Use
`--check-debugger-skip` to honor helpers and decorator wrappers marked with
`__debuggerskip__`, or `--no-check-debugger-skip` to explicitly select the default.
With checks off, `s` may enter those wrappers; normal stepping, breakpoints, and
hidden-frame settings still work. The intro shows the selected mode. Programmatic callers can use `WalkthroughPdb(check_debugger_skip=True)`.
At a pause, `skip_predicates debuggerskip true` or `false` changes this setting.

Newly prepared launchers accept debugger options too:

```bash
./.claude/skills/ipd-boo/.scratch/brand-lift-abc/run.sh --check-debugger-skip
```

Re-prepare an older launcher to enable argument forwarding, or add the flag before
the target path in its debugger command.

For the bundled exception example, use the bundled `demo.py` as the script and
pass `--fail`. Options for the debugger precede the script path; everything after
the path belongs to the script. `--timeout 120` limits each question, including
backend startup. `--codex-command 'codex app-server --listen stdio://'` can select
an installed wrapper; it is split into arguments without invoking a shell.

## Choose the starting point

For an **existing file**, omit starting-point options to pause at the first
executable line before imports. Use `--break-at LINE` to run normally up to a
specific executable line, then pause before it executes. The breakpoint is held
in debugger memory; the source is untouched. Lines inside functions are supported.
Blank, comment-only, and out-of-range lines are rejected before execution.
The line must actually be reached, and earlier code runs with its normal effects.
If you edit the file, check that the stored line number still selects your intended
statement. `--break-at` and `--start-at` cannot be combined.

To prepare a scratch launcher for an original file:

```bash
python .claude/skills/ipd-boo/scripts/walkthroughs.py prepare /absolute/project/job.py --project-dir /absolute/project --existing --output-dir /absolute/path/to/ipd-boo/.scratch/job-UNIQUE --break-at 120 --script-arg=--dry-run
```

Omit `--break-at 120` for entry. Repeat `--script-arg=VALUE` for each target
argument. Place an optional `project_context.md` in the output folder first;
preparation writes the launcher and applies scratch retention without running
or changing the target.

For a **generated demo**, put a standalone `# DEBUG_START` comment before the statement where
you want the first interactive pause:

```python
def main():
    inputs = [2, 3]
    # DEBUG_START
    result = sum(inputs)
    print(result)
```

Launch with `--start-at DEBUG_START` before the script path. Preparation runs
normally, then the debugger pauses **before** `result = sum(inputs)`, with
`inputs` already available. `s` steps into Python functions called by that line.
The marker is resolved each launch and uses a one-time breakpoint, so line-number
changes above it are fine. An unhandled setup error enters post-mortem inspection.
The marker must occur exactly once and precede an executable statement; missing
or duplicate markers are rejected before running the script. Markers inside
strings are ignored. A branch containing the marker must actually be reached.

Generated examples use this mode by default. Without `--start-at`, existing
scripts still stop at entry. Try `--demo --start-at DEBUG_START` to pause with
synthetic records prepared immediately before the demonstration call.

For an existing function call from a Python driver, add this tool's `terminal/`
directory to the driver's import path, then use:

```python
from debugger import WalkthroughPdb

with WalkthroughPdb(project_context="Project purpose and relevant design choices.") as debugger:
    result = debugger.runcall(your_function, synthetic_input)
```

`project_context` accepts Markdown text or a captured briefing returned by
`walkthrough_context.project_briefing(filename, text)`. It is optional; existing
launch commands and programmatic calls continue to work without it.

## Save a change for later

Type `todo handle empty inputs here` at any stop. The debugger saves your words,
the selected file, function, line, statement and time before requesting a brief
description from the same read-only agent used by `ask`. Ctrl-C during the
summary leaves the request saved and the program paused. The checklist stores
the request and source line alongside the summary. Keep secrets out of notes.

Type `todo list` to review this run. The aliases `todos` and `show-todos` still work. When you remove a change, the next item takes its number. After clearing the list,
numbering starts at 1. On exit the debugger prints the checklist path.
In the original chat, say **“Apply the walkthrough todos”**, **“Apply items 1
and 3”**, or **“Let's discuss item 2.”** The chat agent can edit the project,
test the changes and check off completed items. The debugger never applies edits.

Each invocation of `run.sh` gets its own timestamped Markdown file under
`.scratch/<walkthrough>/todos/` on the first request. A bare debugger launch
without a managed folder allocates a walkthrough on the first todo, which
triggers normal retention. Only the three most recent walkthrough folders
are kept. Their checklists expire with them, including pending changes.

## At a stop

Type `h` to open the command cheat sheet. The debugger stays paused while you browse.
Use Up and Down to scroll, Page Up and Page Down to move by screen, and Home and End
to jump to either end. Press `q` or Escape to return to the debugger. At the debugger
prompt, `q` quits the walkthrough. Redirected streams, non-POSIX platforms and
`TERM=dumb` get a plain inline listing.

| Command | Action |
| --- | --- |
| `n`, `s`, `c`, `r` | Next statement, step into, continue, run to return |
| Enter | Repeat the last command; `ask`, `todo`, `todos` and `chat-clear` do not repeat |
| `expression` (for example, `items[0]`) | Inspect current objects |
| `l .`, `ll` | Show the current location, or the whole current function, without stepping |
| `b filename:line`, `w`, `u`, `d` | Breakpoint, stack, older/newer frame |
| `b LINE`, `unt LINE` | Break in the current file; run until that line or later, or the function returns |
| `h` | Open the command cheat sheet |
| `help` | Show the full ipdb command index |
| `h COMMAND` | Explain a command, for example `h b` |
| `!items.append(4)` | Explicitly change a live object |
| `show-context [SECTION]` | Outline the snapshot shared with questions, or read one section (`location`, `source`, `stack`, `locals`, `script`, `briefing`); `show-context all` prints the full JSON |
| `show-briefing` | Show only the saved project briefing shared with questions |
| `ask Why is subtotal 5?` | Ask about current source and state |
| `todo replace this loop with a vectorized calculation` | Save a change and request an agent summary |
| `todo list` | List this run's requests and summaries locally |
| `todo remove 2` | Delete item 2 and renumber later items to close the gap |
| `todo clear` | Clear this run after confirming with `todo clear yes` at the next prompt |
| `chat-clear` | Discard question history; keep the target paused |
| `q` | Quit without automatically rerunning the script |

Tab completion and command-history arrows are provided by IPython. A command
reminder appears above the source at each stop. At a normal line stop, the marked
statement has not executed. When stepping into a function, its entry line also
uses bold amber and the `▶` marker; the function body has not started executing.
At a return event, inspect `__return__`. Unhandled
exceptions enter post-mortem inspection; their unwound computation cannot resume.

Type Python expressions directly to inspect values. If a variable name conflicts
with a debugger command, use `p expression`; `pp expression` pretty-prints values.

The welcome screen appears immediately. The dots after “Press any key to begin”
cycle from one to three every 400 milliseconds. Press any key to start the
walkthrough. The prompt disappears and the welcome screen stays in scrollback. Ctrl-C cancels launch. Redirected
streams, non-POSIX systems and TERM=dumb print the intro without waiting.

After the intro, a small live panel shows violet `Loading...` text, the top-level
script's filename in green, and three nearby source lines in dim gray. A gray `>`
marks the sampled location in the script's module body or `main()`. During imports
and helper calls, the preview stays on the script's call site. Sampling runs four
times a second in a background thread; source redraws only when that location
changes. The panel clears before the first debugger prompt or script output.
It adds no execution tracing or intentional startup delays, and does not show
every executed line or a completion percentage. Plain output shows one static
`Loading...` line.

The launcher opens between violet slash dividers, with a bold violet ghost, a
bold amber **IPD-BOO** title, and a short violet description. Its command guide
uses blue key labels, brief explanations, and blank lines between groups,
followed by a teal variable-change note and dim gray model details.

Stop locations use a green absolute `path/to/file.py:49`, suitable for terminal
file navigation.
Function names are available through `w` and `show-context`. Blue command reminders
appear at each stop and when listing source with `l`, `l .`, or `ll`.
Stops show nine source lines by default (four before and four after the current
statement when available); no function-key bindings are installed.

| Element | Truecolor | ANSI 256 | Style |
| --- | --- | --- | --- |
| Source above the current line, plus the previous stopped statement | `#6B7280` | 244 | Dim slate gray |
| Pending statement or function entry, with `▶` | `#FBBF24` | 214 | Bold amber |
| Agent status and replies | `#A78BFA` | 141 | Violet |
| Todo confirmations, summaries, lists and exit reminder | `#7DD3FC` | 117 | Sky blue, bold item numbers |
| Variable changes | `#5EEAD4` | 80 | Soft teal |
| Debugger errors and uncaught tracebacks | `#F87171` | 203 | Coral red |

Other code lines keep ordinary syntax highlighting. Gray covers entire preceding
source rows, including comments and line numbers, and the previous stopped
statement. It describes visual source context, not proof that every preceding
branch executed. Return and exception locations are not marked as pending.
Truecolor is used for `COLORTERM=truecolor`,
`COLORTERM=24bit`, or a `TERM` containing `direct`; other terminals use ANSI 256.
Styling is disabled for redirected output, `NO_COLOR`, and `TERM=dumb`; ASCII
output uses `>` instead of `▶`. The target program's own output is preserved.

Teal summaries beneath the source show added, changed, and deleted locals since
the previous execution stop in that frame, for example
`Changed: total = 5 (was 4)`. The first stop establishes a baseline silently.
Inspection, agent questions, and frame navigation do not advance that baseline.
At most six variables are shown per stop, with an overflow count and value
previews limited to 120 characters each. Secret-like variable names retain the
same redaction used by `show-context`.

Change detection uses bounded value summaries and object identities. It does not
copy entire arrays or dataframes, invoke custom equality/representation methods,
or promise to detect mutations outside the preview. Use `p`/`pp` or explicit
inspection when you need more detail.

Ordinary debugger operations are local and need no model. The first `ask` or `todo CHANGE` starts
the selected backend. Both share its ephemeral conversation.
Questions default to a fast model at low effort, streamed output, and short,
conversational answers: **`gpt-6-luna`** on Codex or **`claude-haiku-5-5`** on
Claude. These defaults are independent of your general model settings. Use
`--model MODEL` before the script path to override one; programmatic callers can
use `WalkthroughPdb(backend=...)`.

### Choosing the agent (`--backend`)

`--backend codex|claude|auto` picks who answers questions and summarizes todos. A launcher made by
`scripts/walkthroughs.py prepare` bakes in the agent that prepared it (Claude
Code gives `claude`, Codex gives `codex`); pass `--backend` to `run.sh` to
override for one session. `IPD_BOO_BACKEND` sets a default for any launch. With
`auto` (the default when you launch the debugger directly), Codex is used when its CLI is
installed, otherwise Claude when the Agent SDK is installed.

The Claude backend is optional: `python -m pip install -r requirements-claude.txt` (or just
`pip install claude-agent-sdk`) in the Python environment you launch from. The package bundles the Claude Code runtime and uses
your existing Claude login (or `ANTHROPIC_API_KEY`). It runs the same two bounded,
read-only inspection tools in-process, with every built-in Claude Code tool off
(`tools=[]`, a deny list, `dontAsk` permissions, no settings files, an empty
working directory), and blocks any other tool request. Each `ask` still sends
only the snapshot, your question, and the briefing.
Answers stream into the terminal. Ctrl-C cancels the question and closes that
backend; the target stays paused. The next question reconnects lazily. A backend
failure does not prevent ordinary stepping or object inspection.

## Ask about live objects

`ask` can inspect the actual objects at the current stop without advancing the
debugger. No extra command is needed:

```text
ask What values are in these arrays?
ask Are train and test MECE over all the row indices in data['y']?
ask Do the held-out arrays in splits cover every row exactly once?
ask What is in self.controls?
```

The agent has two local, read-only tools: one pages through arrays, containers,
stored fields, and ordinary DataFrame/Series values; the other checks complete
arrays for overlap, missing IDs, unexpected IDs, and within-array duplicates.
It can also inspect caller frames. Each question uses the current live objects,
including changes you made with debugger commands.

MECE means mutually exclusive and collectively exhaustive. Exhaustiveness needs
an expected universe: another array of IDs, a known range of row indices, or the
positions in equal-length boolean masks. Without one, the agent should ask you
what should be covered. It must not infer a full-array property from a preview.
Partition checks cover at most 200,000 elements total, including the universe;
larger or unsupported inputs produce an explicit limitation. Membership IDs can
be finite numbers or strings. Object arrays and custom equality operations are
unsupported. The check uses set membership; repeated IDs within a part are
reported separately, along with whether each ID occurs exactly once overall.

General inspection pages are bounded, and nested objects may still be summarized.
DataFrame pages include at most 20 rows and 12 columns; extension-array values
are omitted. The agent may request up to 12 inspections per question. The tools
resolve object paths rather than evaluating arbitrary Python, and do not call
properties, run model-written code, mutate objects, or resume execution.

Object paths may use stored fields, literal indexes, and indexes held in frame
names (`rows[i]`, `table[key]`; the name must hold a plain string or integer).
A fixed set of read-only views also works, only on built-in types, NumPy arrays
and exact pandas DataFrame/Series (not subclasses): `len(x)`; `.shape`, `.dtype`,
`.ndim`, `.size`; DataFrame `.columns`; dict `.keys()` and `.values()`; and for
pandas `df['col']`, `df[['a', 'b']]`, `.iloc[...]` with integers or slices (Series
indexing is positional), `.head(n)` and `.tail(n)`. Credential-like names are
still refused, and every other call, operator, or `.loc` lookup is disabled.

## Context and access

Each question or todo summary includes the entry script by default, plus nearby source, stack
locations, and bounded summaries of the selected frame's locals. This lets the
agent see the example's setup and function call after you step into another
module. The entry script is captured from the source read at debugger launch;
later edits are not reflected. Small examples are screened before sharing. Larger files
are shared as a prefix marked `truncated`, within an 8,000-character serialized
budget (at most half the snapshot budget). This attachment stays available in
post-mortem inspection and after `chat-clear`. Use `show-context` to preview it.

With `--project-context PATH`, the launcher also reads a UTF-8 Markdown briefing
once, before executing the target. Missing or unreadable files and invalid UTF-8
are reported as launch errors. The briefing explains project purpose, relevant
functions, and design choices; it supplements current source and live values,
which take precedence. It is reference material rather than instructions and
may become outdated. Regenerate it when preparing a new walkthrough.

The briefing is included in every question and in `show-context`, including inside
imported code, after `chat-clear`, and in post-mortem inspection. File edits after
launch are not reflected until you restart. It has a separate 4,000-character
serialized budget (including metadata and JSON escaping), with `truncated` and
`total_characters` fields; it does not reduce the existing 16,000-character live
snapshot budget. No model request or additional file read is made while stepping.
Questions and todo requests send the briefing to the selected agent. Leave credentials and runtime data out even with screening enabled.
Use `show-briefing` to display just that captured briefing as readable text, including
its source path and any truncation notice. It does not step or contact Codex.

Debugger commands that contain a hyphen (`show-context`, `show-briefing`,
`chat-clear`) cannot collide with a variable in your program. Plain names can: a
line that starts with a pdb command name runs that command, so use `p NAME` or
`!NAME` to read a variable that shares a name with one. As a convenience, a
variable named `ask` or `context` is shown when you type it alone, and `ask
QUESTION` still asks.

The initial snapshot uses small array/dataframe previews and type names for
unknown objects. During questions and todo summaries, the agent can request additional live reads using
the inspection tools above. `show-context` previews the initial snapshot, not these
subsequent tool results. Large outputs and collections are truncated and marked;
omitted values are not known to the model. Use `p`/`pp` yourself for unsupported
inspection or any evaluation you want to control directly.

### What redaction covers

Use `show-context all` to check the initial snapshot. It excludes your question or todo request and
any later tool reads. Only `ask QUESTION` and `todo CHANGE` start model turns. For local debugging,
stick to stepping, source display and `p` or `pp`. Those commands can show unmasked values to anyone watching.

The [local filter](walkthrough_privacy.py) checks names such as password, token, secret, API key and
authorization before showing values. It checks mapping entries and table columns and refuses positional
reads that would discard protected labels. It also looks for common credential assignments, recognizable
provider keys, GitHub tokens, AWS access key IDs, bearer tokens, JWT-shaped text, private key blocks
and passwords in connection URLs. It screens source, briefings, summaries, requests and follow-up results
before transmission. It does not look up or verify credentials.

This is best effort. Unusual formats, indirect assignments, aliases and fragments can escape detection.
Ordinary customer names, business metrics, filenames and proprietary code can be shared. A match can
also hide harmless data. Large fields over one million characters are withheld. Local todo files retain
the original request and source statement plus any summary under `.scratch/<walkthrough>/todos/`.
The three-walkthrough retention rule applies. Keep secrets out of notes and review files before sharing.

Dictionary views and column names are paged. Inspect the reported total, omissions and next offset.
A page can stop early if an item exceeds the response budget. Narrow the selection in that case.

Questions can reference earlier answers, but each new snapshot supersedes old
state. `chat-clear` discards this tool's conversation, not service-side records.

The backend disables shell execution and integrations, requests a read-only
sandbox, and permits only the two registered local inspection tools. Approval
requests and other tool actions are refused. Model output is printed as text;
it is never evaluated or passed to pdb. If the installed Codex version cannot
enforce the requested restrictions, question answering fails closed. Local code
and imports still run with the target process's ordinary permissions.

The launcher does not write chat transcripts or update briefing files. The
launching assistant saves the driver and briefing for you to review. IPython and Codex may
maintain their own normal runtime state outside this folder; installed programs
and account storage are not bundled. No separate service tab is needed.

## Validate

Run with the same interpreter used for debugging:

```bash
python -B -m unittest discover -s /path/to/ipd-boo/terminal/tests -v
```

Tests use synthetic values, a simulated app-server and a simulated Agent SDK. A real
question requires an existing Codex or Claude login and consumes normal account usage. The protocol is
documented in the [Codex app-server guide](https://developers.openai.com/codex/app-server).
