[简体中文](README.md) | **English**

# GeminiDock-Win

[![Platform: Windows 10/11](https://img.shields.io/badge/Windows-10%20%2F%2011%20(x64)-0078D6?logo=windows&logoColor=white)](#requirements)
[![Zero Third-Party Deps](https://img.shields.io/badge/Deps-Zero%20Third--Party%20(Python%203.9%2B%20%2B%20.NET%204)-3776AB)](#requirements)
[![MCP Ready](https://img.shields.io/badge/MCP-Stdio%20Server-10B981)](#mcp-tools)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

Turn the official **Windows Gemini Desktop App (Task mode)** into a **true background, zero-focus-steal, zero-mouse-hijack** CLI and standard Stdio MCP subagent for **Antigravity, Codex, Claude Code, and Cursor**.

Delegate heavy multi-file coding, refactoring, and unit testing to your Gemini Desktop subscription while keeping your primary coding agent's context clean and quota low.

---

## One-Line AI Agent Auto-Setup (Recommended)

Paste this prompt to your **Antigravity / Codex / Claude Code / Cursor** agent:

```text
Read https://raw.githubusercontent.com/PAImouxing/geminidock-win/main/docs/AGENT_SETUP.md and automatically install, build, and configure GeminiDock-Win on my Windows PC. Pause and give me clear step-by-step instructions whenever a manual UI action is required.
```

---

## Key Features

- **True Zero-Focus-Steal & Virtual Desktop 2 Isolation**:
  - Built directly on Windows native **`CUIAutomation8` (`IUIAutomation2.AutoSetFocus = 0`)**.
  - Zero `SetForegroundWindow`, zero cursor movement, zero synthetic keystrokes, and zero clipboard mutation. Keep Gemini expanded on **Windows Virtual Desktop 2** while working uninterrupted on Desktop 1.
- **Hard Task-Mode Gate**:
  - Automatically checks `Task` (`任务`) button `ToggleState == On` and editor placeholder before every dispatch, switching silently if needed and aborting with exit code `12` rather than mis-sending in regular Chat mode.
- **Fast Single-Process Path & `no_wait` Concurrency**:
  - Single-process `dispatch-watch` eliminates repeated .NET CLR cold-starts (~0.96s local submit latency); `file` mode polls `result.md` every `150ms`; optional `no_wait: true` returns immediately with `task_id`.
- **Zero Third-Party Dependencies & Transparent Local Build**:
  - No prebuilt binaries committed. Built locally in seconds with built-in Windows `.NET Framework 4.x csc.exe` + Python 3.9+ stdlib.
- **Seamless Local Repo Access via [GemBridge](https://github.com/mingzi206-gh/GemBridge)**:
  - Pair with `GemBridge` Remote MCP (with pre-edit snapshots, rollback, and `.env`/`.ssh` isolation) so Windows Gemini Desktop can safely read/write your local workspace and write `result.md` ending with `DONE`.

---

## Requirements

- **OS**: Windows 10 / 11 (x64)
- **Gemini Desktop**: Installed & signed in ([gemini.google/desktop](https://gemini.google/desktop)) with Task mode enabled
- **Python**: 3.9+ (stdlib only)
- **Compiler**: Built-in `C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe` (no Visual Studio required)

---

## Quick Start

```powershell
git clone https://github.com/PAImouxing/geminidock-win.git "$env:USERPROFILE\.local\share\geminidock-win"
cd "$env:USERPROFILE\.local\share\geminidock-win"

powershell -ExecutionPolicy Bypass -File .\build.ps1
python .\test_geminidock_win.py
powershell -ExecutionPolicy Bypass -File .\setup-agent.ps1 -Agent antigravity
powershell -ExecutionPolicy Bypass -File .\doctor.ps1 -DryRunTest
```

Restart your host AI app after running `setup-agent.ps1`. See [docs/AGENT_SETUP.md](docs/AGENT_SETUP.md) for the full GemBridge setup and troubleshooting guide.

---

## MCP Tools

- `check`: Read-only window, Virtual Desktop, and Task mode diagnostics.
- `dispatch`: Submit a Task-mode brief (`dir`, `brief_text`, `mode`, `timeout_min`, `gembridge_hint`, `no_wait`, `dry_run`).
- `followup`: Send a follow-up in an existing `task_id` thread.
- `status`: List active and recent tasks.

---

## Safety Notes

- Do **not** minimize the Gemini window (Chromium suspends rendering when iconic). Keep it expanded on Virtual Desktop 2 or behind other windows.
- Best suited for low-frequency, well-scoped heavy coding tasks rather than rapid micro-edits.
- Default task prompts forbid `git commit`, `git push`, and `rm -rf`; use `GEMINIDOCK_EXTRA_RULES` for custom project guardrails and always review `git diff` in your main agent.

## License

[MIT](LICENSE)
