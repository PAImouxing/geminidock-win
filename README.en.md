<div align="center">

# geminidock-win

**Turn the official Windows Gemini Desktop app (Task mode) into a zero-focus-steal, zero-credential background CLI & MCP subagent**

Async task offloading for **Antigravity · Claude Code · Codex · Cursor**

[![Release](https://img.shields.io/github/v/release/PAImouxing/geminidock-win?style=flat-square&color=blue)](https://github.com/PAImouxing/geminidock-win/releases)
[![Windows CI](https://img.shields.io/github/actions/workflow/status/PAImouxing/geminidock-win/ci.yml?style=flat-square&label=Windows%20CI)](https://github.com/PAImouxing/geminidock-win/actions/workflows/ci.yml)
[![Platform](https://img.shields.io/badge/Platform-Windows%2010%2F11%20x64-0078D6?style=flat-square)](https://github.com/PAImouxing/geminidock-win)
[![Python](https://img.shields.io/badge/Python-3.9%2B%20%28Zero%20Deps%29-3776AB?style=flat-square)](https://www.python.org/)
[![MCP](https://img.shields.io/badge/MCP-Stdio%20JSON--RPC-orange?style=flat-square)](https://modelcontextprotocol.io)
[![License: MIT](https://img.shields.io/badge/License-MIT-green?style=flat-square)](LICENSE)

[简体中文](README.md) · **English** · [AI Auto-Setup Guide](docs/AGENT_SETUP.md) · [Releases](https://github.com/PAImouxing/geminidock-win/releases)

</div>

---

Offload well-scoped coding, unit tests, documentation, and `git diff` reviews to your signed-in `Gemini.exe` parked on Virtual Desktop 2 while your primary agent keeps working. Results land in `.gemini-task/` with an automatic post-run `git diff` audit so your primary agent simply reviews the diff and closes out. **No cookie scraping, no private API proxy, no focus stealing, no desktop switching, and no clipboard clobbering.**

> [!IMPORTANT]
> **Platform scope**: Built specifically for **Windows 10 / 11 (x64)** and the official [Gemini Desktop app for Windows](https://gemini.google/desktop) (signed in with Task mode enabled). For macOS, see the original [hejingzhouai/geminidock](https://github.com/hejingzhouai/geminidock).

## Key Capabilities

- **True Zero-Focus-Steal Automation**: Uses native `CUIAutomation8` (`IUIAutomation2.AutoSetFocus = 0`) so typing, mode toggling, and button clicks stay silent on Virtual Desktop 2—including 20s cold-reload hydration wait and automatic Chat → Task mode switching.
- **Async Watcher + Concurrency Isolation**: `no_wait: true` spawns a detached background watcher tracking `result.md`. Same-directory writes are mutually excluded by default while cross-project tasks and read-only reviews run concurrently; supports mid-run `followup(interrupt=true)` steering and ownership-checked timeout Stop.
- **Risk-Tiered Confirmation Gate**: Pauses cleanly on permission cards (exit code `19`). Low-risk cards allow host-agent approval (`approved_by="agent"`), while high-risk actions (destructive deletes, `git push`, credentials, billing) are hard-blocked at the CLI layer unless confirmed with `approved_by="human"`.
- **Post-Run `git diff` Audit + Static Guardrail CI**: Captures a git baseline before dispatch and checks `allowed_files` violations, unauthorized commits, and `[REDACTED]` leaks on completion (ignoring cache artifacts like `__pycache__` / `.vitest`) with read-only `quality_warnings`. No prebuilt binaries committed—compiled locally with built-in `csc.exe` and verified on `windows-latest` CI.

## 30-Second Setup: Let Your AI Agent Install It

Paste this prompt into Antigravity, Claude Code, Codex, or Cursor:

```text
Read https://raw.githubusercontent.com/PAImouxing/geminidock-win/main/docs/AGENT_SETUP.md and automatically install, build, and configure GeminiDock-Win on my Windows PC. Pause and give me clear step-by-step instructions whenever a manual UI action is required.
```

It automates environment checks, cloning, local compilation, unit tests, MCP registration, and optional GemBridge setup, pausing only for manual UI actions (parking Gemini on Virtual Desktop 2 or pairing).

## Architecture

```mermaid
flowchart LR
    Host["Desktop 1: Host Agent<br/>(Antigravity / Claude / Codex / Cursor)"]
    MCP["mcp_server.py<br/>(Stdio JSON-RPC 2.0)"]
    Core["geminidock_win.py<br/>(Kernel Mutex · Async Watcher · Risk Gate · Diff Audit)"]
    UIA["gemini-uia-helper.exe<br/>(Stateless CUIAutomation8 · AutoSetFocus=0)"]
    Gem["Desktop 2: Official Gemini.exe<br/>(Task Mode · Background Silent)"]
    Bridge["Optional: GemBridge Remote MCP<br/>(Local Repo Edit & Pre-Edit Snapshots)"]

    Host <-->|"MCP Tools"| MCP
    MCP <--> Core
    Core -->|"Atomic UIA Primitives"| UIA
    UIA -.->|"Silent Input / Poll / Click"| Gem
    Gem -.->|"Read/Write Code & result.md"| Bridge
```

- **Zero credential access**: Never intercepts traffic, reads browser cookies, extracts OAuth tokens, or routes requests through third-party relays.
- **Account safety**: Enforces a default `4s` minimum send interval and trips a protective cooldown (exit code `20`) on captchas, auth walls, or rate limits. Use within normal personal subscription limits.

## What to Offload vs. Keep in Your Primary Agent

Gemini Desktop Task mode does not expose reasoning-effort controls. Choosing the right split saves quota without rework:

| Good fit for `geminidock-win` | Keep in your primary agent (Antigravity / Claude / Codex) |
| :--- | :--- |
| Single-file or whitelisted multi-file features, wiring, clear bug fixes | Large cross-module refactors or greenfield architecture |
| Unit tests, type annotations, comments, documentation | Deep multi-layer race condition debugging |
| Read-only Code Review via `git_diff_cwd` (`mode="ui"`) | Host network/auth commands (`npm install`, `git push`, `ssh`) |
| Codebase reading, log triage, structural summaries | Tightly coupled mainline work needing continuous context |

## Live Output (`doctor.ps1 -DryRunTest`)

With `Gemini.exe` expanded on Virtual Desktop 2, run the zero-submit probe from Desktop 1:

```text
> powershell -ExecutionPolicy Bypass -File .\doctor.ps1 -DryRunTest

[1] Checking Gemini.exe window, Task mode & health (read-only)...
{
  "ok": true,
  "in_other_virtual_desktop": true,
  "editor_placeholder": "Describe a task",
  "is_task_mode": true,
  "busy": false,
  "gemini_memory_mb": 788.0,
  "safety": { "cooldown_active": false, "safety_state": "ok" },
  "helper_health": { "poll_median_ms": 110.0, "slow_warning": false },
  "available_skills": ["my-project-guard"]
}

[2] Running zero-submit --dry-run background dispatch test...
{
  "ok": true,
  "dry_run": true,
  "readback_len": 990,
  "send_button_ready": true,
  "foreground_unchanged": true,
  "cloaked_after": 2,
  "dispatch_ms": 389
}
Doctor Summary: PASS=10 WARN=0 FAIL=0
```

`foreground_unchanged: true` proves your active window stayed put; `cloaked_after: 2` confirms Gemini remained on Virtual Desktop 2. `--dry-run` fills the prompt, verifies the Send button activates, and clears the editor without sending.

## Quick Start (4 Manual Steps)

**Requirements**: Windows 10/11 (x64) · Signed-in [Gemini Desktop for Windows](https://gemini.google/desktop) · Python 3.9+ (stdlib only, zero `pip` deps) · Built-in `.NET Framework 4.x` `csc.exe` · (Optional) [GemBridge](https://github.com/mingzi206-gh/GemBridge)

### 1. Clone, build, and test

```powershell
git clone https://github.com/PAImouxing/geminidock-win.git "$env:USERPROFILE\.local\share\geminidock-win"
cd "$env:USERPROFILE\.local\share\geminidock-win"

powershell -ExecutionPolicy Bypass -File .\build.ps1
python .\test_geminidock_win.py
```

### 2. Register MCP in your host agent

Automatically resolves your absolute `python.exe`, writes a `.bak` backup, and with `-InstallSkill` installs the host skill under `~/.agents/skills/` (kept out of `~/.gemini/config/skills/` to prevent self-dispatch recursion):

```powershell
# Supports: antigravity / cursor / claude / codex / all / print
powershell -ExecutionPolicy Bypass -File .\setup-agent.ps1 -Agent antigravity -InstallSkill
powershell -ExecutionPolicy Bypass -File .\setup-agent.ps1 -Agent codex -InstallSkill
```

Fully restart your host client so `geminidock-win` loads.

### 3. Park Gemini on Virtual Desktop 2 and dry-run

1. Open `Gemini.exe` and keep it **expanded (do not minimize)**;
2. Press `Win + Tab`, drag Gemini to Desktop 2, and switch back to Desktop 1;
3. Run the zero-submit verification:

```powershell
powershell -ExecutionPolicy Bypass -File .\doctor.ps1 -DryRunTest
```

### 4. (Optional) Pair GemBridge for direct local repo edits

If your Windows Gemini Desktop build does not yet support native local folder mounts, pair it with [GemBridge](https://github.com/mingzi206-gh/GemBridge) (pre-edit snapshots + `.env`/`.ssh` isolation):
- Run in `--standard` mode (file edits + allowlisted test runners, no arbitrary shell);
- Pair with free Tailscale Funnel (`https://<device>.ts.net/mcp`) and `gembridge service install` for a permanent auto-starting endpoint;
- Do **not** enable `geminidock-win` inside GemBridge's MCP Hub to avoid recursive self-control.

Full walkthrough in [docs/AGENT_SETUP.md](docs/AGENT_SETUP.md).

## MCP Tools

Stdio JSON-RPC 2.0 (newline-delimited and `Content-Length` framing, plus `notifications/cancelled`). Read-only tools declare `readOnlyHint: true`:

| Tool | Read-only | Purpose | Key arguments |
| :--- | :---: | :--- | :--- |
| `check` | Yes | Inspect window, Virtual Desktop, Task mode, memory, cooldown, `helper_health`, and `available_skills` | none |
| `dispatch` | No | Submit a job (async watcher, context packer, write whitelist, skill profiles, optional 2x progress extension) | `dir`, `brief_text`, `mode`, `allowed_files`, `skill_profiles`, `context_files`, `context_dirs`, `git_diff_cwd`, `git_diff_base`, `git_diff_staged`, `gembridge_hint`, `extend_on_progress`, `no_wait`, `wait_seconds`, `dry_run` |
| `status` | Yes | List tasks or long-poll (0–25s) a `task_id` for progress, result, confirmation card, and `audit` | `task_id`, `wait_seconds`, `max_chars`, `all` |
| `approve` | No | Click an allowlisted button on `needs_approval` (`approved_by="agent"` for low-risk; `"human"` hard-required for high-risk) | `task_id`, `button`, `user_confirmed`, `approved_by`, `reason`, `no_wait`, `wait_seconds` |
| `followup` | No | Follow up or steer mid-run in the recorded thread (`interrupt: true` stops active run before sending) | `task_id`, `text`, `interrupt`, `no_wait`, `wait_seconds`, `force_current_chat`, `dry_run` |
| `cancel` | No | Terminate background watcher and click Gemini's Stop button | `task_id` |
| `list_chats` | Yes | List visible sidebar chat titles | none |
| `read_chat` | Yes | Read the latest reply and confirmation card state | `title`, `max_chars` |

> Context packing (`context_files`, `context_dirs`, `git_diff_cwd`) skips `.git`, `node_modules`, binaries, and symlinks, hard-blocks `.env*`, `.ssh`, `*.pem`/`*.key`, `id_rsa`, `cookies`, and `credentials.json`, and rejects leading-dash `git_diff_base` flag injection.

---

<details>
<summary><b>CLI Quick Reference</b></summary>

```powershell
python .\geminidock_win.py check
python .\geminidock_win.py list-chats
python .\geminidock_win.py read-chat
python .\geminidock_win.py dispatch --dir D:\repo\app --brief "Add unit tests" --allowed-file tests/*.py --no-wait
python .\geminidock_win.py dispatch --dir D:\repo\app --brief "Review diff" --mode ui --git-diff-cwd D:\repo\app --git-diff-base HEAD --no-wait
python .\geminidock_win.py status --task-id <id> --wait-seconds 20
python .\geminidock_win.py approve --task-id <id> --button "Allow once" --user-confirmed --approved-by human --no-wait
python .\geminidock_win.py followup --task-id <id> --text "Switch to vitest" --interrupt --no-wait
python .\geminidock_win.py cancel --task-id <id>
python .\geminidock_win.py reset-cooldown
```

</details>

<details>
<summary><b>Files on Disk</b></summary>

```text
<target-repo>/
└── .gemini-task/
    └── <task_id>/
        ├── prompt.txt       full task brief sent to Gemini
        ├── context.md       auto-offloaded when packed context > 24 KiB
        └── result.md        final summary written by Gemini ending with DONE

%LOCALAPPDATA%\geminidock-win\state\
├── tasks.json               task ledger, chat titles, approval trail, and post-run diff audits
├── safety.json              4s send pacing, cooldown state, active window task ID
├── helper_metrics.json      rolling 50-sample helper latency/timeout metrics (read-only warning)
└── logs\                    background watcher logs (kept out of your repo)
```

Drop private project rules into `gemini-skills/*.md` (gitignored); `check` lists `available_skills` and `dispatch` mounts them via `skill_profiles` at zero host token cost.

</details>

<details>
<summary><b>FAQ</b></summary>

1. **Why can't I minimize `Gemini.exe`?** Chromium pauses rendering when minimized and breaks UIA. Park it expanded on Virtual Desktop 2 (`Win + Tab`).
2. **What if Gemini reloads blank or resets to Chat mode after idle?** `v2.3.0+` waits up to 20s with zero-focus `WM_NULL` hydration pokes and automatically toggles Chat → Task mode in the background.
3. **Can I run multiple tasks concurrently?** Cross-project file tasks and read-only `mode="ui"` reviews run concurrently via `no_wait: true`. Same-directory file writes are mutually excluded by default—use separate `git worktree` checkouts for parallel writes in one repo.
4. **What happens if a permission card pops up?** The watcher pauses with exit code `19` (`needs_approval`) and classifies risk: low-risk cards can be decided by the host agent (`approved_by="agent"`), while high-risk actions require `approved_by="human"`.
5. **What if Gemini gets sluggish after long sessions?** `check` reports `gemini_memory_mb` (warns above 2048 MB) and `helper_health.poll_median_ms`; restart `Gemini.exe` when idle.

</details>

<details>
<summary><b>Troubleshooting & Exit Codes</b></summary>

| Exit code | Likely cause | Fix |
| :--- | :--- | :--- |
| **`11`** | `Gemini.exe` not running or minimized | Keep window expanded on Virtual Desktop 2 |
| **`12`** | Window not on a Task-capable input view | Return to Gemini main/new task view and re-run `doctor.ps1` |
| **`14`** | Editor missing, submit failed, or `followup` chat title not found | Run `python geminidock_win.py dump`; pass `force_current_chat: true` to override thread check |
| **`16`** | Generation stopped before `DONE` appeared in `result.md` | Inspect `result.md` / `ui_tail` and send a `followup` |
| **`18`** | Window busy or another file-mode task owns the same dir | Check `status`, wait, use a `git worktree`, or switch to `mode="ui"` |
| **`19`** | Waiting on confirmation card (`needs_approval`) | Low-risk: host decides with `approved_by="agent"`; high-risk: ask user then `approved_by="human"` |
| **`20`** | Captcha, auth wall, or rate-limit cooldown (`blocked_safety`) | Resolve manually in Gemini Desktop, then run `python geminidock_win.py reset-cooldown` |
| **`124`** | Timed out (Stop safely attempted when owning window) | Use `no_wait: true` + `status(wait_seconds=20)`, or enable `extend_on_progress: true` |

</details>

---

## Security & Privacy

- **Intended use & compliance notice**: Intended strictly as a **single-user, local, low-frequency accessibility/workflow assistant** with single-window locking, randomized human-like send jitter (default 4–9s), daily dispatch soft-limit hints, and captcha/rate-limit cooldowns. **Account pooling, credential harvesting, proxy reselling, or bypassing platform Terms of Service (ToS) is strictly out of scope**; for high-frequency or proprietary programmatic automation, use official **Gemini API / Vertex AI** endpoints.
- **Local-only, zero telemetry, zero credential access**: Replies and logs automatically redact common cookie/token patterns; unit tests and CI enforce static source invariants forbidding focus-stealing APIs and credential paths.
- **Risk-tiered approval guardrail**: The C# helper only clicks allowlisted button names; both MCP and CLI require `user_confirmed: true` and hard-block `approved_by="agent"` on high-risk confirmation cards.
- **Built-in repo guardrails & trajectory audit**: Default prompts forbid `git commit`, `git push`, `rm -rf`, and `[REDACTED]` placeholders, backed by post-run git diff auditing and optional local GemBridge trajectory sensitive-path scanning.

## Credits & License

- Credits to [hejingzhouai/geminidock](https://github.com/hejingzhouai/geminidock) (original macOS concept and `.gemini-task` layout) and [mingzi206-gh/GemBridge](https://github.com/mingzi206-gh/GemBridge) (local Remote MCP gateway & snapshot design).
- Licensed under the [MIT License](LICENSE).
