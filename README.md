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

You stay in control: stepping, breakpoints and inspection run locally in your terminal. A model is contacted only when you type `ask`.

## What it does

![Stepping, then seeing what the agent can see](docs/screenshot-inspect.png)

- **A normal debugger.** IPython's debugger engine: `n`, `s`, `r`, `c`, breakpoints, stack, syntax-highlighted source, and Tab completion. Teal lines summarize what changed since the last stop.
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

What it does *not* promise: a questioned agent can still read any value you can reach through allowed paths, and that goes to your Codex or Claude account only when you type `ask`. Don't ask about secrets that sit in your locals.

## How it compares

Based on a web search in December 2026 of descriptions and READMEs. I haven't read the other projects' source, so check star counts, maintenance and licenses yourself.

| Project | No API key | Small, standalone | Agent can run code | Pros | Cons |
|---|---|---|---|---|---|
| **ipd-boo** | Yes: Codex or Claude login | Yes: one folder | No: allow-listed reads only | You drive; read-only; shows what the agent sees | New, single author, Python only |
| [ChatDBG](https://pypi.org/project/ChatDBG/) | Probably not (model API by default) | Larger: pdb, lldb, gdb | Issues debugger commands | Peer-reviewed ([paper](https://arxiv.org/html/2403.16354v2)); `why` command | Key or proxy; wider surface to audit |
| [llm-debug](https://github.com/arthursw/llm-debug) | No: OpenAI or OpenRouter | Likely | N/A: prompt only | Works in pdb, ipdb, Jupyter | Needs a key; README warns against use |
| [mcp-pdb](https://github.com/samefarrar/mcp-pdb) | Yes: your agent supplies the model | Likely | Yes: arbitrary pdb and Python | MIT; pytest mode; active | Agent drives and executes code; its docs say trusted environments only |
| [pdb-mcp](https://pypi.org/project/pdb-mcp/) | Yes (MCP) | Likely | Yes | Persistent session; `uvx` run | Same execution risk |
| [python-debug-skill](https://github.com/maspectra/python-debug-skill) | Yes: Claude Code skill | A folder, via tmux | Yes | Skill packaging like this one | Agent types into a live pdb; needs tmux |
| debugpy MCPs ([mcp-debugger](https://github.com/debugmcp/mcp-debugger), [polybugger-mcp](https://pypi.org/project/polybugger-mcp/1.7.0/), [AIDB](https://socket.dev/pypi/package/ai-debugger-inc)) | Yes (MCP) | No: DAP stack, often multi-language | Yes | Real breakpoints; many languages | Heavy to audit; arbitrary evaluation |
| [Wing IDE Pro](https://en.wikipedia.org/wiki/Wing_IDE) | Yes: ACP agents | No: full commercial IDE | Unknown | Polished | Paid; not a folder |

**Pick another tool if** you want the agent to drive the debugger on its own (use mcp-pdb or a debugpy MCP, and accept that it can run code), need other languages, or want a full IDE. **Pick ipd-boo if** you want to stay at the keyboard, ask questions, and be able to say exactly what the agent could read.

## Notes

- Questions include your code and current values and are sent through your existing Codex or Claude account, only on `ask`.
- Provider terms for using a signed-in subscription from other tools vary and change. This uses each provider's own CLI or official SDK on your machine; read the terms before sharing it widely.
- Everything the tool generates lives in the git-ignored `scratch/` folder, where the three most recent walkthroughs are kept. Shipped files stay free of project-specific content.
