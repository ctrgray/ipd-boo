# ipd-boo 👻

**A small, read-only Python debugger that lets your coding agent answer questions about the live program, using the login you already have. No API key.**

You drive the debugger. When you're stuck, type `ask why is total 10?`. Your agent
(Codex or Claude) looks at the paused program through a short list of bounded,
read-only tools and answers. It never gets a shell, never runs code it wrote, and
never touches your credentials.

![ipd-boo paused before a function call](docs/screenshot-start.png)

## Why this exists

Debugging with an AI assistant today usually means one of three things, and each has a catch:

| What you do | The catch |
|---|---|
| Paste variables into a chat | Slow, and you leave out the one value that mattered |
| Use a debugger plugin that calls a model API | You need an API key, and your code and values go to a second account |
| Let an agent drive the debugger over MCP | The agent can run arbitrary Python in your process, with your files and credentials |

ipd-boo is built around three constraints:

1. **Simple.** One folder: a debugger, two backends, and a bounded inspector. IPython is the only hard dependency (`claude-agent-sdk` is needed only for the Claude backend). You can read it in an afternoon.
2. **Read-only.** The agent sends *path strings* such as `records[0]["value"]` or `df.iloc[2]`. Our code parses them and performs an allow-list of reads. No model-written Python is evaluated, there are no calls or operators, and dunder and credential-like names are hidden.
3. **No API key.** `ask` goes through the Codex or Claude login you already use, via the installed `codex app-server` or the Claude Agent SDK. ipd-boo doesn't copy, store or read credentials.

You stay in control: stepping, breakpoints and inspection run locally in your terminal. A model is contacted when you type `ask QUESTION` or `todo CHANGE`.

## What it does

![Stepping, then seeing what the agent can see](docs/screenshot-inspect.png)

- **A normal debugger.** IPython's debugger engine: `n`, `s`, `r`, `c`, breakpoints, stack, syntax-highlighted source, and Tab completion. Teal lines summarize what changed since the last stop.
- **`h`.** Browse the color-coded command cheat sheet. Scroll with arrows or Page Up and Page Down. Press `q` or Escape to return to the same stop. Use `h COMMAND` for details and `help` for the complete ipdb index.
- **`todo CHANGE`.** Record a change at the selected frame. The agent adds a short description in sky blue. Type `todo list` to review this run, then tell the original chat “Apply the walkthrough todos.” The checklist expires with the walkthrough.
- **`ask QUESTION`.** The agent gets your current location, source, stack, locals, the script and a project briefing, and can make more read-only reads while it answers.
- **`show-context [SECTION]`.** Outlines exactly what the agent sees. Open one section (`locals`, `stack`, `source`, `script`, `briefing`) or `all` for the full JSON. Nothing is hidden from you.
- **`show-briefing`.** Shows the project briefing, a short note about what the code is for. The agent writes it when it prepares a walkthrough.
- **Read-only inspection.** Names, attributes, `[i]`, `[a:b]` and `.keys()`/`.values()`, `len`, `head`/`tail`, and safe views of NumPy arrays and pandas objects (`shape`, `dtype`, `columns`, `iloc`, column and row reads, filters), within size limits and a per-question cap on inspections. It also runs exact partition and MECE checks on arrays, against an expected universe you supply.
- **Existing files, untouched.** Point it at a real script and a line (`--break-at 120`). It runs the original file, with no copies, markers or edits.
- **Two backends.** `--backend codex` (default model `gpt-6-luna`, low effort) or `--backend claude` (default `claude-haiku-5-5`, low effort). `--model` picks another.

## Quick start

Requires Python 3 and IPython 8 or newer. For the Claude backend:

```bash
pip install -r requirements.txt
```

Try the bundled tutorial without an agent:

```bash
python -B terminal/debugger.py --demo --start-at DEBUG_START
```

Or use it as a skill (Claude Code or Codex): `/ipd-boo give me a demo`. The agent reads the example, writes a briefing, and hands you one `run.sh` to paste. Then try `records`, `s`, `show-context`, and `ask How is the total calculated?`.

Full command reference, launch options and walkthrough modes: [terminal/README.md](terminal/README.md). Agent instructions: [SKILL.md](SKILL.md).

## Auditing it

Small enough to check, with a short trust surface.

| Question | Read |
|---|---|
| What can the agent read, and what is refused? | [terminal/live_inspection.py](terminal/live_inspection.py) |
| What is sent with a question? | `show-context all` in a session |
| How do the backends talk to the agent? | [terminal/codex_backend.py](terminal/codex_backend.py), [terminal/claude_backend.py](terminal/claude_backend.py) |
| Is it tested? | `python -m unittest discover -s terminal/tests` from this folder (NumPy and pandas tests skip when those aren't installed) |

What it does *not* promise: a questioned agent can still read any value you can reach through allowed paths, and that goes to your Codex or Claude account when you type `ask QUESTION` or `todo CHANGE`. Don't ask about secrets that sit in your locals.

## How it compares

Checked in December 2026 by reading each project's README, `pyproject.toml` and, where noted, source. Stars and sizes drift, so treat them as a snapshot. "Arbitrary code" means the agent (or model) can get Python run in the debugged process.

| Project | Needs its own API key | Uses your Claude/Codex login | Agent can run arbitrary code | Footprint | License · stars |
|---|---|---|---|---|---|
| **ipd-boo** | **No** | **Yes** (Codex app-server or Claude Agent SDK) | **No**: allow-listed reads only | 9 Python files, IPython, plus `claude-agent-sdk` for Claude | MIT |
| [ChatDBG](https://github.com/plasma-umass/ChatDBG) | **Yes**: `OPENAI_API_KEY` (via litellm; default `gpt-4o`) | No: none documented | **Partly**: `debug` sends pdb commands and `info` runs `eval` on model text; v0.7.0 notes say "safe by default", with `--unsafe` to lift it (sandbox not read) | 12 runtime dependencies including a pinned `litellm`; Python 3.11+; pdb, lldb and gdb | Apache-2.0 · 1.1k |
| [llm-debug](https://github.com/arthursw/llm-debug) | **Yes** by default (OpenAI, Anthropic, others); local Ollama needs none | No: none documented | **Yes**: runs model code blocks with `exec` after a y/n prompt | 1 module, about 480 lines; one dependency (`openai`) | MIT · 2 |
| [mcp-pdb](https://github.com/samefarrar/mcp-pdb) | No (the MCP client supplies the model) | Yes, through your agent | **Yes**: `send_pdb_command`, `examine_variable`; no allow-list. The README says "trusted environments only" | 3 files, about 1,400 lines; `mcp`, `remote-pdb` | MIT · 55 |
| [pdb-mcp](https://github.com/zc277584121/pdb-mcp) | No | Yes, through your agent | **Yes**: `execute_pdb_command` writes straight to pdb, including `!` statements; no warning in the README | 3 files, about 600 lines; `mcp`, `pytest`; launches with `shell=True` | License unclear (Apache-2.0 on GitHub, MIT in the README) · 0 |
| [python-debug-skill](https://github.com/maspectra/python-debug-skill) | No | Yes (a Claude Code skill) | **Yes**: "send any pdb command" and `p <expr>` | `SKILL.md` plus 3 shell scripts; needs tmux | MIT · 5 |
| [mcp-debugger](https://github.com/debugmcp/mcp-debugger) | No | Yes, through your agent | **Yes**: `evaluate_expression` (output redaction is on by default but is masking, not a restriction) | Large (about 1,400 commits, 29 tools); Node 22+ plus a toolchain per language | MIT · 199 |
| [AIDB](https://github.com/ai-debugger-inc/aidb) | No | Yes, through your agent | **Yes**: documents live code patching of running functions | `aiofiles`, `mcp`, `psutil`; downloads debug-adapter binaries on first run | Apache-2.0 · 22 |
| [DebugMCP](https://github.com/microsoft/DebugMCP) | No | Yes, through your agent | **Yes**: `evaluate_expression`; redaction limits output, not evaluation | VS Code extension (a standalone CLI is in preview) | MIT · 599 |
| [Wing IDE Pro](https://wingware.com/doc/aiagents/setup) | Not itself, but you bring a subscription or API key for the agent | Yes, for agents you are signed into (the Claude Code ACP adapter needs an API key instead) | **Yes**: its debug MCP can "evaluate expressions"; no read-only mode documented | Full commercial IDE, US$179 a year | Proprietary |

**Not checked:** polybugger-mcp (its package page did not load). No tool I checked combined your own login, read-only inspection and a footprint small enough to read in an afternoon, but I only looked at the projects above and did not run a broad search for others.

**Pick another tool if** you want the agent to drive the debugger on its own and accept that it can run code (mcp-pdb is the simplest; the debugpy and DAP tools cover other languages), or you want a full IDE (Wing). **Pick ipd-boo if** you want to stay at the keyboard, ask questions, and be able to say exactly what the agent could read.

## Notes

- Questions include your code and current values and are sent through your existing Codex or Claude account, on `ask` and `todo CHANGE`.
- Provider terms for using a signed-in subscription from other tools vary and change. This uses each provider's own CLI or official SDK on your machine; read the terms before sharing it widely.
- Everything the tool generates lives in the git-ignored `.scratch/` folder, where the three most recent walkthroughs are kept. Shipped files stay free of project-specific content.
