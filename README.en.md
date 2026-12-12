[简体中文](README.md) | **English**

# geminidock-win

Turn the official Windows Gemini Desktop app (Task mode) into a background CLI and Stdio MCP server for Antigravity, Claude Code, Codex, and Cursor.

Offload well-scoped coding, unit tests, docs, and `git diff` reviews to your signed-in Gemini Desktop window while your primary agent keeps working. Results land in `.gemini-task/`, and your main agent reviews the final `git diff`. No cookie scraping, no private API proxying, no focus stealing, and no clipboard clobbering.

> [!IMPORTANT]
> **Platform scope**: Built specifically for **Windows 10 / 11 (x64)** and the official [Gemini Desktop app for Windows](https://gemini.google/desktop) (signed in with Task mode enabled). For macOS, see the original [hejingzhouai/geminidock](https://github.com/hejingzhouai/geminidock).

## Let Your AI Agent Set It Up

If you prefer not to run the steps manually, paste this into Antigravity, Claude Code, Codex, or Cursor:

```text
Read https://raw.githubusercontent.com/PAImouxing/geminidock-win/main/docs/AGENT_SETUP.md and automatically install, build, and configure GeminiDock-Win on my Windows PC. Pause and give me clear step-by-step instructions whenever a manual UI action is required.
```

It handles environment checks, cloning, local compilation, unit tests, MCP registration, and optional GemBridge setup automatically, pausing only when a manual UI step (moving Gemini to Virtual Desktop 2 or pairing) is needed.

## How It Works & Risk Boundaries

- **Not a proxy, zero credential access**: Never intercepts traffic, reads browser cookies, extracts OAuth tokens, or routes requests through third-party relays.
- **Pure local UI Automation**: Uses Windows native `CUIAutomation8` (`IUIAutomation2.AutoSetFocus = 0`) to write prompts and click Send directly inside your local `Gemini.exe` window—no `SetForegroundWindow`, no cursor hijacking, no clipboard touch.
- **Reasonable use**:
  - Use at a normal personal pace within your subscription limits—do not rotate multiple accounts or run high-frequency unattended scraping;
  - Enforces a default `4s` minimum interval between real sends and trips a safety cooldown on captchas, auth walls, or rate limits;
  - Provided strictly as a local desktop helper; no guarantee is made regarding future third-party service policies or quota rules.

## What to Offload vs. Keep in Your Main Agent

Gemini Desktop Task mode does not expose reasoning-effort controls. Picking the right split saves quota without creating rework:

| Good fit for geminidock-win | Better kept in your primary agent |
| :--- | :--- |
| Single-file or whitelisted multi-file edits, feature wiring, clear bug fixes | Large cross-module refactors or greenfield architecture |
| Unit tests, type annotations, comments, documentation | Deep multi-layer race condition debugging |
| Read-only Code Review via `git_diff_cwd` | Host network/auth commands (`npm install`, `git push`, `ssh`) |
| Codebase reading, log triage, structural summaries | Tightly coupled mainline work needing continuous context |

## What It Looks Like

With `Gemini.exe` expanded on Virtual Desktop 2, run the dry-run probe from Desktop 1:

```text
> powershell -ExecutionPolicy Bypass -File .\doctor.ps1 -DryRunTest

[1] Checking Gemini.exe window & Task mode (read-only)...
{
  "ok": true,
  "in_other_virtual_desktop": true,
  "editor_placeholder": "Describe a task",
  "is_task_mode": true,
  "busy": false,
  "gemini_memory_mb": 732.5,
  "safety": { "cooldown_active": false, "safety_state": "ok" },
  "helper_health": { "poll_median_ms": 109.0, "slow_warning": false },
  "available_skills": ["coco-backend-guard", "coco-vitest-handoff"]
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

`foreground_unchanged: true` confirms your active window stayed put; `cloaked_after: 2` confirms Gemini stayed on Virtual Desktop 2. `--dry-run` fills the prompt, confirms the Send button lights up, and clears the editor without sending.

## Why It's Built This Way

1. **`CUIAutomation8` with `AutoSetFocus = 0`, no synthetic input.** Keeping `AutoSetFocus = 0` lets typing, mode toggling, and button clicks happen silently in the background so Desktop 1 stays uninterrupted.
2. **Fire-and-poll instead of blocking for 15 minutes.** `no_wait: true` spawns a detached background watcher tracking `result.md` while your host polls `status`. Same-directory file-mode writes are mutually excluded by default; cross-project tasks and read-only reviews run concurrently without watchers misreading another task's window; on timeout, the watcher safely clicks Stop only when it still owns the active window.
3. **Stop and ask a human on confirmation cards.** When Gemini pops up an action prompt (`Do you want to run` / `Allow once`), the watcher halts with exit code `19` instead of nudging it as stalled. Resuming requires `approve` with `user_confirmed: true` and an allowlisted button name.
4. **Verify the repo after `DONE`, not just the model's summary.** Each dispatch captures a git baseline (`HEAD` and dirty files). On completion, a post-run audit checks `newly_changed_files`, `diff_stat`, unauthorized commits (`head_changed`), `allowed_files` violations, accidental `[REDACTED` strings, and read-only `quality_warnings` (advisory only—never auto-deletes `DONE` or loops).
5. **No prebuilt binaries committed + static guardrail CI.** Pure Python 3.9+ stdlib plus one C# file compiled locally with built-in `.NET Framework 4.x` `csc.exe`, verified by `windows-latest` CI and static invariant tests forbidding focus-stealing APIs and credential path access.

## Requirements

| Requirement | Details |
| :--- | :--- |
| **OS** | Windows 10 / 11 (x64) |
| **Gemini Desktop** | Signed-in [Gemini Desktop for Windows](https://gemini.google/desktop) with Task mode enabled |
| **Python** | Python 3.9+ (stdlib only, zero `pip` deps) |
| **Compiler** | Built-in `C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe` |
| **Local repo bridge (optional)** | [GemBridge](https://github.com/mingzi206-gh/GemBridge) if you want Gemini Desktop to edit local files directly (not needed for read-only `mode="ui"` reviews) |

## Quick Start (4 Steps)

### Step 1: Clone, build, and test

```powershell
git clone https://github.com/PAImouxing/geminidock-win.git "$env:USERPROFILE\.local\share\geminidock-win"
cd "$env:USERPROFILE\.local\share\geminidock-win"

powershell -ExecutionPolicy Bypass -File .\build.ps1
python .\test_geminidock_win.py
```

### Step 2: Register MCP in your host agent

```powershell
# Supports: antigravity / cursor / claude / codex / all / print (creates .bak backup; add -InstallSkill for ~/.agents/skills/)
powershell -ExecutionPolicy Bypass -File .\setup-agent.ps1 -Agent antigravity -InstallSkill
powershell -ExecutionPolicy Bypass -File .\setup-agent.ps1 -Agent codex -InstallSkill
```

Fully restart your host client so `geminidock-win` loads. `-InstallSkill` intentionally installs outside `~/.gemini/config/skills/` so Gemini Desktop never reads a self-dispatch skill.

### Step 3: Park Gemini on Virtual Desktop 2 and dry-run

1. Open `Gemini.exe` and keep it **expanded (do not minimize)**;
2. Press `Win + Tab`, drag Gemini to Desktop 2, and return to Desktop 1;
3. Run the zero-submit probe:

```powershell
powershell -ExecutionPolicy Bypass -File .\doctor.ps1 -DryRunTest
```

### Step 4 (optional): Pair GemBridge for direct local repo edits

If your Windows Gemini Desktop build does not yet support native local folder mounts, pair it with [GemBridge](https://github.com/mingzi206-gh/GemBridge) (pre-edit snapshots + `.env`/`.ssh` isolation):

- Run in `--standard` mode (file edits + allowlisted test runners, no arbitrary shell).
- For a permanent URL and auto-start on login, pair GemBridge with Tailscale Funnel (`https://<device>.ts.net/mcp`) and `gembridge service install`.
- Do **not** enable `geminidock-win` inside GemBridge's MCP Hub to avoid recursive self-control.

See [docs/AGENT_SETUP.md](docs/AGENT_SETUP.md) for the full walkthrough.

## Daily Usage

### Via MCP (natural language in your host agent)

- *"Use `geminidock` to have Gemini add unit tests for `src/parser.py` in `D:\repo\my-app`, restricted to `tests/test_parser.py`."*
- *"Send the current `git diff` of `D:\repo\my-app` via `geminidock` in read-only UI mode for a second-opinion review."*
- *"Check the status and post-run `audit` of that task."*

### MCP Tools

Stdio JSON-RPC 2.0 (newline-delimited and `Content-Length` framing, plus `notifications/cancelled`). Read-only tools declare `readOnlyHint: true`.

| Tool | Read-only | Purpose | Key arguments |
| :--- | :---: | :--- | :--- |
| `check` | Yes | Window, Virtual Desktop, Task mode, memory, cooldown, `helper_health`, and `available_skills` | none |
| `dispatch` | No | Submit a job (async watcher, context packer, write whitelist, skill profiles, optional bounded extension) | `dir`, `brief_text`, `mode`, `allowed_files`, `skill_profiles`, `context_files`, `context_dirs`, `git_diff_cwd`, `git_diff_base`, `git_diff_staged`, `gembridge_hint`, `extend_on_progress`, `no_wait`, `wait_seconds`, `dry_run` |
| `status` | Yes | List tasks or long-poll a single `task_id` for state, result, and `audit` (incl. read-only `quality_warnings`) | `task_id`, `wait_seconds`, `max_chars`, `all` |
| `approve` | No | Click an allowlisted button on a `needs_approval` card (`user_confirmed: true` required) | `task_id`, `button`, `user_confirmed`, `no_wait`, `wait_seconds` |
| `followup` | No | Follow up or steer mid-run in the same thread (`interrupt: true` stops active run before sending) | `task_id`, `text`, `interrupt`, `no_wait`, `wait_seconds`, `force_current_chat`, `dry_run` |
| `cancel` | No | Stop the background watcher and click Gemini's Stop button | `task_id` |
| `list_chats` | Yes | List visible sidebar chat titles | none |
| `read_chat` | Yes | Read the latest reply and confirmation card state | `title`, `max_chars` |

Context packing (`context_files`, `context_dirs`, `git_diff_cwd`) skips `.git`, `node_modules`, binaries, and symlinks, blocks `.env*`, `.ssh`, `*.pem`/`*.key`, `id_rsa`, `cookies`, and `credentials.json`, and rejects leading-dash `git_diff_base` flag injection.

### CLI Quick Reference

```powershell
python .\geminidock_win.py check
python .\geminidock_win.py list-chats
python .\geminidock_win.py dispatch --dir D:\repo\app --brief "Add unit tests" --allowed-file tests/*.py --no-wait
python .\geminidock_win.py dispatch --dir D:\repo\app --brief "Review diff" --mode ui --git-diff-cwd D:\repo\app --git-diff-base HEAD --no-wait
python .\geminidock_win.py status --task-id <id> --wait-seconds 20
python .\geminidock_win.py approve --task-id <id> --button "Allow once" --user-confirmed --no-wait
python .\geminidock_win.py cancel --task-id <id>
python .\geminidock_win.py reset-cooldown
```

## Files on Disk

```text
<target-repo>/
└── .gemini-task/
    └── <task_id>/
        ├── prompt.txt       full task brief sent to Gemini
        ├── context.md       auto-offloaded when packed context > 24 KiB
        └── result.md        final summary written by Gemini ending with DONE

%LOCALAPPDATA%\geminidock-win\state\
├── tasks.json               task ledger, chat titles, and post-run diff audits
├── safety.json              4s send pacing, cooldown state, active window task ID
├── helper_metrics.json      rolling 50-sample helper latency/timeout metrics (read-only warning)
└── logs\                    background watcher logs (kept out of your repo)
```

Drop private project rules into `gemini-skills/*.md` (gitignored); `check` lists `available_skills` and `dispatch` mounts them via `skill_profiles`.

## FAQ

1. **Why can't I minimize `Gemini.exe`?** Chromium pauses rendering when iconic and breaks UIA. Keep it expanded on Virtual Desktop 2 (`Win + Tab`).
2. **Which model does it use?** Whatever model is currently selected in the Gemini Desktop window.
3. **Can I run multiple tasks concurrently?** Cross-project file tasks and read-only `mode="ui"` reviews can run concurrently via `no_wait: true`. Same-directory file writes are blocked by default to avoid conflicting edits—use separate `git worktree` checkouts if you want parallel writes in one repo.
4. **What happens if Gemini asks for permission mid-task?** The watcher pauses cleanly with exit code `19` (`needs_approval`) and returns the card text + available buttons. Nothing is clicked until a human approves and `approve(user_confirmed=True)` is called.
5. **What if Gemini gets sluggish after hours of use?** `check` reports `gemini_memory_mb` and raises `memory_warning: true` above 2048 MB. Restart `Gemini.exe` when idle.

## Troubleshooting

| Symptom / Exit code | Likely cause | Fix |
| :--- | :--- | :--- |
| **Exit `11`** | `Gemini.exe` not running or minimized | Restore window (keep expanded on Virtual Desktop 2) |
| **Exit `12`** | Window not on a Task-capable input page | Return to Gemini main/new task view and re-run `doctor.ps1` |
| **Exit `14`** | Editor missing, submit failed, or `followup` chat title not found | Run `python geminidock_win.py dump`; pass `force_current_chat: true` to override thread check |
| **Exit `16`** | Generation stopped before `DONE` appeared in `result.md` | Inspect `result.md` / `ui_tail` and send a `followup` |
| **Exit `18`** | Window busy or another file-mode task already owns the same dir | Check `status`, wait for completion, use a `git worktree`, or switch to read-only `mode="ui"` |
| **Exit `19`** | Waiting on confirmation card (`needs_approval`) | Review `approval.excerpt`, confirm with user, then call `approve(user_confirmed=True)` |
| **Exit `20`** | Captcha, auth wall, or rate-limit cooldown (`blocked_safety`) | Resolve manually in Gemini Desktop, then run `python geminidock_win.py reset-cooldown` |
| **Exit `124`** | Exceeded `--timeout` | Use `no_wait: true` and poll with `status(task_id, wait_seconds=20)` |

## Security & Privacy

- **Local-only**: No telemetry, no credential extraction; error logs and replies redact common cookie/token patterns.
- **Explicit human confirmation**: `approve` enforces `user_confirmed: true` at both MCP and CLI layers, and the C# helper only clicks allowlisted confirmation button names.
- **Built-in repo guardrails**: Default prompts forbid `git commit`, `git push`, `rm -rf`, and `[REDACTED]` placeholders, backed by the post-run git diff audit.

## Credits

- [hejingzhouai/geminidock](https://github.com/hejingzhouai/geminidock): original macOS concept and `.gemini-task` handoff layout.
- [mingzi206-gh/GemBridge](https://github.com/mingzi206-gh/GemBridge): local repo Remote MCP gateway, pre-edit snapshots, and atomic patching.

## License

[MIT](LICENSE)
